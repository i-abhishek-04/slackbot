"""Import campaign exports (CSV or Excel) from Google Ads or Meta Ads.

Three steps, so the user can preview and fix problems before anything is saved:

    raw = read_upload("export.csv", file_bytes)              # 1. read the file
    plan = prepare_import(raw, engine, "SmileCraft Dental")  # 2. validate + check the database
    if plan.ok:
        result = run_import(plan, engine)                    # 3. save, all or nothing
        print(result.message)  # "Imported 31 rows for SmileCraft Dental, Oct 2026 (1 new campaign)"

Validation never stops at the first problem: it collects every problem
it can find, with spreadsheet row numbers, so the user can fix the file in
one go. Re-importing a corrected file replaces the old rows for the same
campaign and day (no double counting).
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from sqlalchemy import Engine, delete, func, insert, select

from magnus_pulse.data.models import PLATFORMS, AdMetricDaily, Campaign, Client

MAX_ROWS = 20_000
REQUIRED = ["date", "campaign", "impressions", "clicks", "spend"]
OPTIONAL = ["platform", "leads", "conversions", "revenue"]
WHOLE_NUMBERS = ["impressions", "clicks", "leads", "conversions"]
NUMBERS = WHOLE_NUMBERS + ["spend", "revenue"]

# Column names used by Google Ads, Meta Ads Manager and our own template.
ALIASES = {
    "date": ["date", "day", "reporting starts", "reporting date"],
    "campaign": ["campaign", "campaign name"],
    "platform": ["platform", "ad platform", "channel"],
    "impressions": ["impressions", "impr", "impr."],
    "clicks": ["clicks", "link clicks", "clicks (all)"],
    "spend": ["spend", "cost", "amount spent", "amount spent (inr)", "cost (inr)", "spend (inr)"],
    "leads": ["leads", "on-facebook leads", "website leads", "leads (form)"],
    "conversions": ["conversions", "conv.", "purchases", "orders", "qualified leads"],
    "revenue": ["revenue", "conv. value", "conversion value", "purchases conversion value",
                "purchase conversion value", "revenue (inr)"],
}
_PLATFORM_WORDS = {
    "googleads": "google_ads", "google": "google_ads", "adwords": "google_ads",
    "meta": "meta_ads", "metaads": "meta_ads", "facebook": "meta_ads", "facebookads": "meta_ads",
    "instagram": "meta_ads", "fb": "meta_ads",
}


class ImportFileError(Exception):
    """The file itself could not be read (wrong type, empty, corrupt)."""


@dataclass
class ImportPlan:
    client: str
    data: pd.DataFrame | None = None  # cleaned rows, standard column names
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    column_mapping: dict[str, str] = field(default_factory=dict)  # file column -> our column
    new_campaigns: list[str] = field(default_factory=list)
    rows_to_replace: int = 0

    @property
    def ok(self) -> bool:
        return not self.errors and self.data is not None and not self.data.empty


@dataclass
class ImportResult:
    rows: int
    replaced: int
    new_campaigns: list[str]
    message: str


# ---------------------------------------------------------------------------
# 1. Reading
# ---------------------------------------------------------------------------
def read_upload(file_name: str, content: bytes) -> pd.DataFrame:
    """Read a .csv or .xlsx upload into a DataFrame."""
    if not content:
        raise ImportFileError("The file is empty.")
    name = file_name.lower()
    try:
        if name.endswith(".xlsx"):
            df = pd.read_excel(io.BytesIO(content), dtype=object)
        elif name.endswith(".csv"):
            df = _read_csv(content)
        else:
            raise ImportFileError("Please upload a .csv or .xlsx file (old .xls files: re-save as .xlsx).")
    except ImportFileError:
        raise
    except Exception as e:
        raise ImportFileError(f"Could not read the file: {e}") from e

    df = df.dropna(how="all")  # ignore completely blank rows
    if df.empty:
        raise ImportFileError("The file has a header row but no data rows.")
    return df


def _read_csv(content: bytes) -> pd.DataFrame:
    for encoding in ("utf-8-sig", "latin-1"):  # utf-8-sig also handles Excel's "CSV UTF-8"
        try:
            return pd.read_csv(io.BytesIO(content), dtype=str, encoding=encoding, skipinitialspace=True)
        except UnicodeDecodeError:
            continue
    raise ImportFileError("Could not read the file's text encoding. Save it as CSV UTF-8.")


# ---------------------------------------------------------------------------
# 2. Validation (pure: no database) + database checks
# ---------------------------------------------------------------------------
def _clean_header(name: str) -> str:
    return re.sub(r"\s+", " ", str(name).replace("₹", "").strip().lower())


def map_columns(columns: list[str]) -> tuple[dict[str, str], list[str]]:
    """Return ({file column: our column}, [missing required columns])."""
    lookup = {_clean_header(a): std for std, aliases in ALIASES.items() for a in aliases}
    mapping: dict[str, str] = {}
    for col in columns:
        std = lookup.get(_clean_header(col))
        if std and std not in mapping.values():
            mapping[col] = std
    missing = [c for c in REQUIRED if c not in mapping.values()]
    return mapping, missing


def _rows(mask: pd.Series) -> str:
    """Spreadsheet row numbers for the True positions (header is row 1)."""
    numbers = [str(i + 2) for i in np.flatnonzero(mask.to_numpy())]
    shown = ", ".join(numbers[:5])
    return f"row {shown}" if len(numbers) == 1 else f"rows {shown}" + (f" and {len(numbers) - 5} more" if len(numbers) > 5 else "")


def _text(values: pd.Series) -> pd.Series:
    """Cells as clean text, with empty cells as "" (not NaN, which astype(str) keeps in pandas 3)."""
    return values.astype(object).where(values.notna(), "").astype(str).str.strip()


def parse_dates(values: pd.Series) -> pd.Series:
    """Parse dates written as 2026-10-05, 2026/10/05, 05/10/2026 or 5 Oct 2026. Bad ones -> NaT."""
    text = _text(values)
    year_first = text.str.match(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}")
    parsed = pd.Series(pd.NaT, index=text.index, dtype="datetime64[ns]")
    if year_first.any():
        parsed[year_first] = pd.to_datetime(text[year_first], yearfirst=True, dayfirst=False,
                                            format="mixed", errors="coerce")
    if (~year_first).any():
        parsed[~year_first] = pd.to_datetime(text[~year_first], dayfirst=True, format="mixed", errors="coerce")
    return parsed


def validate_export(raw: pd.DataFrame, default_platform: str | None = None) -> ImportPlan:
    """Check and clean an export without touching the database."""
    plan = ImportPlan(client="")
    if len(raw) > MAX_ROWS:
        plan.errors.append(f"The file has {len(raw):,} rows; the limit is {MAX_ROWS:,}. Split it into smaller files.")
        return plan

    mapping, missing = map_columns(list(raw.columns))
    plan.column_mapping = mapping
    if missing:
        found = ", ".join(str(c) for c in raw.columns)
        plan.errors.append(f"Missing required column(s): {', '.join(missing)}. Columns found: {found}.")
        return plan

    df = raw[list(mapping)].rename(columns=mapping).reset_index(drop=True)

    # Dates. Indian exports often use day-first dates (31/10/2026), but year-first
    # dates (2026-10-05) must NOT be read day-first, or 5 Oct would become 10 May.
    dates = parse_dates(df["date"])
    bad = dates.isna()
    if bad.any():
        plan.errors.append(f"Dates not understood in {_rows(bad)} (use e.g. 2026-10-31 or 31/10/2026).")
    df["date"] = dates.dt.date

    # Campaign names
    df["campaign"] = _text(df["campaign"])
    blank = df["campaign"] == ""
    if blank.any():
        plan.errors.append(f"Campaign name is empty in {_rows(blank)}.")

    # Platform: from a column, or chosen by the user for the whole file
    if "platform" in df.columns:
        key = _text(df["platform"]).str.lower().str.replace(r"[\s_\-]", "", regex=True)
        df["platform"] = key.map(lambda k: k if k in PLATFORMS else _PLATFORM_WORDS.get(k))
        unknown = df["platform"].isna()
        if unknown.any():
            plan.errors.append(f"Unknown platform in {_rows(unknown)} (use Google Ads or Meta).")
    elif default_platform in PLATFORMS:
        df["platform"] = default_platform
    else:
        plan.errors.append("The file has no platform column. Choose the platform (Google Ads or Meta) above.")

    # Numbers: accept "₹1,234.50", blanks mean 0
    for col in NUMBERS:
        if col not in df.columns:
            df[col] = 0
            continue
        text = _text(df[col]).str.replace(r"[₹,\s]", "", regex=True).replace({"": "0", "--": "0", "-": "0"})
        values = pd.to_numeric(text, errors="coerce")
        if values.isna().any():
            plan.errors.append(f"'{col}' is not a number in {_rows(values.isna())}.")
        if (values < 0).any():
            plan.errors.append(f"'{col}' is negative in {_rows(values < 0)}.")
        if col in WHOLE_NUMBERS and (values.dropna() % 1 != 0).any():
            plan.errors.append(f"'{col}' must be a whole number in {_rows(values.fillna(0) % 1 != 0)}.")
        df[col] = values

    if not plan.errors:
        too_many = df["clicks"] > df["impressions"]
        if too_many.any():
            plan.errors.append(f"Clicks are higher than impressions in {_rows(too_many)}.")
        dupes = df.duplicated(["campaign", "platform", "date"], keep=False)
        if dupes.any():
            plan.errors.append(f"The same campaign and day appear more than once in {_rows(dupes)}.")

    if plan.errors:
        return plan

    for col in WHOLE_NUMBERS:
        df[col] = df[col].astype(int)
    df["spend"] = df["spend"].astype(float).round(2)
    df["revenue"] = df["revenue"].astype(float).round(2)
    if "leads" not in mapping.values() and "conversions" not in mapping.values():
        plan.warnings.append("No leads or conversions column was found, so they will be saved as 0.")
    plan.data = df[["date", "campaign", "platform", *NUMBERS]]
    return plan


def prepare_import(raw: pd.DataFrame, engine: Engine, client_name: str,
                   default_platform: str | None = None) -> ImportPlan:
    """Validate the file, then check it against the database (nothing is saved yet)."""
    plan = validate_export(raw, default_platform)
    plan.client = client_name
    if plan.errors:
        return plan

    df = plan.data
    with engine.connect() as conn:
        client_id = conn.execute(select(Client.id).where(Client.name == client_name)).scalar()
        if client_id is None:
            plan.errors.append(f"Unknown client: {client_name}.")
            return plan
        campaigns = pd.DataFrame(conn.execute(
            select(Campaign.id, Campaign.name, Campaign.platform, Campaign.client_id)
        ).fetchall(), columns=["id", "name", "platform", "client_id"])
        last_date = conn.execute(select(func.max(AdMetricDaily.date))).scalar()

        for (name, platform), _ in df.groupby(["campaign", "platform"]):
            same_name = campaigns[(campaigns["name"] == name) & (campaigns["platform"] == platform)]
            if same_name.empty:
                plan.new_campaigns.append(name)
            elif (same_name["client_id"] != client_id).all():
                plan.errors.append(f"Campaign '{name}' belongs to a different client.")

        existing = campaigns[campaigns["client_id"] == client_id]
        keys = df.merge(existing, left_on=["campaign", "platform"], right_on=["name", "platform"])
        if not keys.empty:
            plan.rows_to_replace = conn.execute(
                select(func.count()).select_from(AdMetricDaily).where(
                    AdMetricDaily.campaign_id.in_(keys["id"].unique().tolist()),
                    AdMetricDaily.date.in_(sorted(df["date"].unique())),
                )
            ).scalar_one()

    if plan.new_campaigns:
        plan.warnings.append(f"{len(plan.new_campaigns)} new campaign(s) will be created: "
                             + ", ".join(plan.new_campaigns) + ".")
    if plan.rows_to_replace:
        plan.warnings.append(f"{plan.rows_to_replace} existing daily row(s) for these campaigns and dates "
                             "will be replaced by the file's numbers.")
    if last_date and df["date"].max() > last_date:
        plan.warnings.append(f"The file has dates after {last_date:%d %b %Y}, the latest date in the app. "
                             "“Today” on the Ask and Weekly Pulse pages will move forward.")
    return plan


# ---------------------------------------------------------------------------
# 3. Saving
# ---------------------------------------------------------------------------
def run_import(plan: ImportPlan, engine: Engine) -> ImportResult:
    """Save the plan in one transaction: either every row is imported, or none."""
    if not plan.ok:
        raise ValueError("This import has errors; fix them before importing.")
    df = plan.data
    replaced = 0
    created: list[str] = []

    with engine.begin() as conn:
        client = conn.execute(select(Client.id, Client.business_goal).where(Client.name == plan.client)).one()
        for (name, platform), rows in df.groupby(["campaign", "platform"]):
            campaign_id = conn.execute(select(Campaign.id).where(
                Campaign.client_id == client.id, Campaign.name == name, Campaign.platform == platform)).scalar()
            if campaign_id is None:
                campaign_id = conn.execute(insert(Campaign).values(
                    client_id=client.id, name=name, platform=platform, objective=client.business_goal,
                    status="active", start_date=rows["date"].min(),
                    daily_budget=float(round(rows["spend"].mean(), 2)),
                )).inserted_primary_key[0]
                created.append(name)

            replaced += conn.execute(delete(AdMetricDaily).where(
                AdMetricDaily.campaign_id == campaign_id, AdMetricDaily.date.in_(rows["date"].tolist())
            )).rowcount
            records = rows.drop(columns=["campaign", "platform"]).assign(campaign_id=campaign_id)
            conn.execute(insert(AdMetricDaily), records.astype(object).to_dict("records"))

    message = f"Imported {len(df):,} rows for {plan.client}, {_month_span(df['date'])}"
    extras = []
    if created:
        extras.append(f"{len(created)} new campaign{'s' if len(created) > 1 else ''}")
    if replaced:
        extras.append(f"{replaced} earlier row{'s' if replaced > 1 else ''} replaced")
    if extras:
        message += f" ({', '.join(extras)})"
    return ImportResult(rows=len(df), replaced=replaced, new_campaigns=created, message=message + ".")


def _month_span(dates: pd.Series) -> str:
    first, last = min(dates), max(dates)
    if (first.year, first.month) == (last.year, last.month):
        return f"{first:%b %Y}"
    return f"{first:%b %Y} – {last:%b %Y}"


# ---------------------------------------------------------------------------
# Helper files for the Data page
# ---------------------------------------------------------------------------
def template_csv() -> bytes:
    """An empty template with one example row showing the expected format."""
    example = pd.DataFrame([{
        "date": "2026-10-01", "campaign": "Brand | Search | Example", "platform": "Google Ads",
        "impressions": 12000, "clicks": 480, "spend": 5200.50, "leads": 24, "conversions": 8, "revenue": 0,
    }])
    return example.to_csv(index=False).encode("utf-8")


def sample_meta_export() -> bytes:
    """A realistic Meta Ads Manager export (Meta's own column names, no platform column).

    One October 2026 campaign for SmileCraft Dental, for demoing the import.
    """
    rng = np.random.default_rng(7)
    days = pd.date_range("2026-10-01", "2026-10-31")
    spend = np.round(2200 * rng.normal(1, 0.06, len(days)), 2)
    clicks = np.round(spend / (7.5 * rng.lognormal(0, 0.07, len(days)))).astype(int)
    df = pd.DataFrame({
        "Reporting starts": days.strftime("%d/%m/%Y"),
        "Campaign name": "SmileCraft | Meta | Diwali Smile Offer",
        "Impressions": np.round(clicks / (0.012 * rng.lognormal(0, 0.08, len(days)))).astype(int),
        "Link clicks": clicks,
        "Amount spent (INR)": spend,
        "Leads": np.round(clicks * 0.04 * rng.lognormal(0, 0.12, len(days))).astype(int),
    })
    return df.to_csv(index=False).encode("utf-8")
