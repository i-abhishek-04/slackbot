"""KPI calculations for the home page and the monthly client report.

All numbers here are computed with SQL/Pandas, never by the LLM.

KPI definitions (the same everywhere in the app and in the Excel file):
    CTR  = clicks / impressions          CPC  = spend / clicks
    CPL  = spend / leads                 ROAS = revenue / spend
    Conversion rate = conversions / clicks
    AOV (average order value) = revenue / orders
"""

from __future__ import annotations

import calendar
import datetime as dt
from dataclasses import dataclass, field

import pandas as pd
from sqlalchemy import Engine, func, select

from magnus_pulse.data.models import AdMetricDaily, Campaign, Client, SeoKeyword, WebsiteTrafficDaily

RAW_METRICS = ["impressions", "clicks", "spend", "leads", "conversions", "revenue"]


# ---------------------------------------------------------------------------
# Home page overview
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class DataOverview:
    clients: int
    active_campaigns: int
    first_date: dt.date
    last_date: dt.date
    spend_last_30_days: float
    leads_last_30_days: int


def data_overview(engine: Engine) -> DataOverview:
    """Headline numbers for the home page."""
    with engine.connect() as conn:
        first, last = conn.execute(select(func.min(AdMetricDaily.date), func.max(AdMetricDaily.date))).one()
        clients = conn.execute(select(func.count()).select_from(Client)).scalar_one()
        active = conn.execute(
            select(func.count()).select_from(Campaign).where(Campaign.status == "active")
        ).scalar_one()
        since = last - dt.timedelta(days=29)
        spend, leads = conn.execute(
            select(func.coalesce(func.sum(AdMetricDaily.spend), 0), func.coalesce(func.sum(AdMetricDaily.leads), 0))
            .where(AdMetricDaily.date >= since)
        ).one()
    return DataOverview(clients, active, first, last, float(spend), int(leads))


# ---------------------------------------------------------------------------
# Report periods
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ReportPeriod:
    start: dt.date
    end: dt.date
    prev_start: dt.date
    prev_end: dt.date
    is_partial: bool  # True for the current month (data only up to the latest day)

    @property
    def label(self) -> str:
        if self.is_partial:
            return f"{self.start.day}–{self.end.day} {self.end:%b %Y} (month to date)"
        return f"{self.start:%B %Y}"

    @property
    def prev_label(self) -> str:
        if self.is_partial:
            return f"{self.prev_start.day}–{self.prev_end.day} {self.prev_end:%b %Y}"
        return f"{self.prev_start:%B %Y}"


def report_period(year: int, month: int, last_data_date: dt.date) -> ReportPeriod:
    """The month, and the previous month to compare with.

    For the current, unfinished month we compare like with like:
    1-13 Dec is compared with 1-13 Nov, not with the whole of November.
    """
    start = dt.date(year, month, 1)
    month_end = dt.date(year, month, calendar.monthrange(year, month)[1])
    end = min(month_end, last_data_date)
    is_partial = end < month_end

    prev_end_of_month = start - dt.timedelta(days=1)
    prev_start = prev_end_of_month.replace(day=1)
    prev_end = min(prev_start.replace(day=min(end.day, prev_end_of_month.day)), prev_end_of_month) \
        if is_partial else prev_end_of_month
    return ReportPeriod(start, end, prev_start, prev_end, is_partial)


def available_months(engine: Engine) -> list[tuple[int, int]]:
    """(year, month) pairs that have data, newest first."""
    with engine.connect() as conn:
        first, last = conn.execute(select(func.min(AdMetricDaily.date), func.max(AdMetricDaily.date))).one()
    months, cursor = [], dt.date(last.year, last.month, 1)
    while cursor >= dt.date(first.year, first.month, 1):
        months.append((cursor.year, cursor.month))
        cursor = (cursor - dt.timedelta(days=1)).replace(day=1)
    return months


def client_names(engine: Engine) -> list[str]:
    with engine.connect() as conn:
        return list(conn.execute(select(Client.name).order_by(Client.name)).scalars())


# ---------------------------------------------------------------------------
# The monthly client report
# ---------------------------------------------------------------------------
@dataclass
class ClientReport:
    client: dict  # name, industry, city, business_goal, account_manager, monthly_budget
    period: ReportPeriod
    totals: dict[str, float]  # raw metrics for this period
    prev_totals: dict[str, float]  # raw metrics for the previous period
    kpis: pd.DataFrame  # metric, this_period, previous_period, change_pct
    campaigns: pd.DataFrame
    daily: pd.DataFrame
    seo: pd.DataFrame
    traffic: pd.DataFrame
    highlights: list[str] = field(default_factory=list)

    @property
    def is_leads_client(self) -> bool:
        return self.client["business_goal"] == "leads"


def kpi_rows(goal: str) -> list[str]:
    """Which KPIs a client's report shows, in order."""
    common = ["Impressions", "Clicks", "CTR", "Ad spend", "CPC"]
    if goal == "leads":
        return common + ["Leads", "Cost per lead (CPL)", "Qualified leads", "Lead-to-qualified rate"]
    return common + ["Orders", "Revenue", "ROAS", "Average order value", "Conversion rate"]


def kpi_value(name: str, t: dict[str, float]) -> float | None:
    """Compute one named KPI from raw totals. None when it can't be computed (e.g. 0 leads)."""
    def ratio(a: float, b: float) -> float | None:
        return a / b if b else None

    return {
        "Impressions": t["impressions"],
        "Clicks": t["clicks"],
        "CTR": ratio(t["clicks"], t["impressions"]),
        "Ad spend": t["spend"],
        "CPC": ratio(t["spend"], t["clicks"]),
        "Leads": t["leads"],
        "Cost per lead (CPL)": ratio(t["spend"], t["leads"]),
        "Qualified leads": t["conversions"],
        "Lead-to-qualified rate": ratio(t["conversions"], t["leads"]),
        "Orders": t["conversions"],
        "Revenue": t["revenue"],
        "ROAS": ratio(t["revenue"], t["spend"]),
        "Average order value": ratio(t["revenue"], t["conversions"]),
        "Conversion rate": ratio(t["conversions"], t["clicks"]),
    }[name]


def client_month_report(engine: Engine, client_name: str, year: int, month: int) -> ClientReport:
    with engine.connect() as conn:
        client = conn.execute(
            select(Client.id, Client.name, Client.industry, Client.city, Client.business_goal,
                   Client.account_manager, Client.monthly_budget).where(Client.name == client_name)
        ).mappings().one_or_none()
        if client is None:
            raise ValueError(f"Unknown client: {client_name}")
        last_date = conn.execute(select(func.max(AdMetricDaily.date))).scalar_one()
        period = report_period(year, month, last_date)

        ads = _frame(conn, select(
            Campaign.name.label("campaign"), Campaign.platform, Campaign.objective, Campaign.status,
            AdMetricDaily.date, *[getattr(AdMetricDaily, m) for m in RAW_METRICS],
        ).join(Campaign, Campaign.id == AdMetricDaily.campaign_id)
         .where(Campaign.client_id == client["id"],
                AdMetricDaily.date.between(period.prev_start, period.end)))

        traffic = _frame(conn, select(WebsiteTrafficDaily.date, WebsiteTrafficDaily.source,
                                      WebsiteTrafficDaily.sessions, WebsiteTrafficDaily.conversions)
                         .where(WebsiteTrafficDaily.client_id == client["id"],
                                WebsiteTrafficDaily.date.between(period.prev_start, period.end)))

        seo = _frame(conn, select(SeoKeyword.keyword, SeoKeyword.is_near_me, SeoKeyword.search_volume,
                                  SeoKeyword.date, SeoKeyword.position)
                     .where(SeoKeyword.client_id == client["id"],
                            SeoKeyword.date.between(period.start - dt.timedelta(days=6), period.end)))

    this = ads[ads["date"] >= period.start] if not ads.empty else ads
    prev = ads[ads["date"] <= period.prev_end] if not ads.empty else ads
    totals = _sum_raw(this)
    prev_totals = _sum_raw(prev)

    names = kpi_rows(client["business_goal"])
    kpis = pd.DataFrame({
        "metric": names,
        "this_period": [kpi_value(n, totals) for n in names],
        "previous_period": [kpi_value(n, prev_totals) if prev_totals["spend"] else None for n in names],
    })
    kpis["change_pct"] = [
        (a - b) / b * 100 if a is not None and b not in (None, 0) else None
        for a, b in zip(kpis["this_period"], kpis["previous_period"])
    ]

    report = ClientReport(
        client=dict(client),
        period=period,
        totals=totals,
        prev_totals=prev_totals,
        kpis=kpis,
        campaigns=_campaign_table(this),
        daily=_daily_table(this, client["business_goal"]),
        seo=_seo_table(seo),
        traffic=_traffic_table(traffic, period),
    )
    report.highlights = build_highlights(report)
    return report


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------
def _sum_raw(df: pd.DataFrame) -> dict[str, float]:
    return {m: float(df[m].sum()) if not df.empty else 0.0 for m in RAW_METRICS}


def _campaign_table(df: pd.DataFrame) -> pd.DataFrame:
    cols = ["campaign", "platform", "objective", "status"]
    if df.empty:
        return pd.DataFrame(columns=cols + RAW_METRICS + ["ctr", "cpc", "cpl", "roas"])
    t = df.groupby(cols, as_index=False)[RAW_METRICS].sum()
    t["ctr"] = t["clicks"] / t["impressions"].where(t["impressions"] > 0)
    t["cpc"] = t["spend"] / t["clicks"].where(t["clicks"] > 0)
    t["cpl"] = t["spend"] / t["leads"].where(t["leads"] > 0)
    t["roas"] = t["revenue"] / t["spend"].where(t["spend"] > 0)
    return t.sort_values("spend", ascending=False, ignore_index=True)


def _daily_table(df: pd.DataFrame, goal: str) -> pd.DataFrame:
    result_col = "leads" if goal == "leads" else "revenue"
    if df.empty:
        return pd.DataFrame(columns=["date", "spend", result_col])
    daily = df.groupby("date", as_index=False)[["spend", result_col]].sum()
    return daily.round(2)


def _seo_table(seo: pd.DataFrame) -> pd.DataFrame:
    cols = ["keyword", "near_me", "search_volume", "start_position", "end_position", "change"]
    if seo.empty:
        return pd.DataFrame(columns=cols)
    first, last = seo["date"].min(), seo["date"].max()
    start = seo[seo["date"] == first].set_index("keyword")["position"]
    end = seo[seo["date"] == last].set_index("keyword")
    t = pd.DataFrame({
        "keyword": end.index,
        "near_me": end["is_near_me"].astype(bool).to_numpy(),
        "search_volume": end["search_volume"].to_numpy(),
        "start_position": start.reindex(end.index).to_numpy(),
        "end_position": end["position"].to_numpy(),
    })
    t["change"] = t["start_position"] - t["end_position"]  # positive = moved up (better)
    return t.sort_values("search_volume", ascending=False, ignore_index=True)


def _traffic_table(traffic: pd.DataFrame, period: ReportPeriod) -> pd.DataFrame:
    cols = ["source", "sessions", "conversions", "previous_sessions", "change_pct"]
    if traffic.empty:
        return pd.DataFrame(columns=cols)
    this = traffic[traffic["date"] >= period.start].groupby("source")[["sessions", "conversions"]].sum()
    prev = traffic[traffic["date"] <= period.prev_end].groupby("source")["sessions"].sum()
    t = this.copy()
    t["previous_sessions"] = prev.reindex(t.index).fillna(0).astype(int)
    t["change_pct"] = ((t["sessions"] - t["previous_sessions"]) /
                       t["previous_sessions"].where(t["previous_sessions"] > 0) * 100).round(1)
    return t.reset_index().sort_values("sessions", ascending=False, ignore_index=True)


# ---------------------------------------------------------------------------
# Highlights: short sentences built from the numbers by fixed rules (no AI)
# ---------------------------------------------------------------------------
def build_highlights(r: ClientReport) -> list[str]:
    out: list[str] = []
    k = r.kpis.set_index("metric")

    def change(metric: str) -> float | None:
        value = k.loc[metric, "change_pct"] if metric in k.index else None
        return None if value is None or pd.isna(value) else float(value)

    def describe(metric: str, label: str, money: bool = False, decimals: int = 0) -> str | None:
        now = k.loc[metric, "this_period"]
        if now is None or pd.isna(now):
            return None
        shown = format_inr(now, decimals) if money else (f"{now:.2f}x" if metric == "ROAS" else f"{now:,.0f}")
        c = change(metric)
        trend = f", {'up' if c > 0 else 'down'} {abs(c):.1f}% vs {r.period.prev_label}" if c is not None else ""
        return f"{label}: **{shown}**{trend}."

    out.append(describe("Ad spend", "Ad spend", money=True))
    if r.is_leads_client:
        out.append(describe("Leads", "Leads"))
        out.append(describe("Cost per lead (CPL)", "Cost per lead", money=True, decimals=2))
    else:
        out.append(describe("Revenue", "Revenue from ads", money=True))
        out.append(describe("ROAS", "ROAS"))

    # Best campaign (with enough volume to be meaningful)
    camp = r.campaigns
    if r.is_leads_client:
        eligible = camp[camp["leads"] >= 20]
        if len(eligible) > 1:
            best = eligible.loc[eligible["cpl"].idxmin()]
            out.append(f"Most efficient campaign: **{best['campaign']}** at {format_inr(best['cpl'], 2)} per lead.")
    else:
        eligible = camp[camp["conversions"] >= 10]
        if len(eligible) > 1:
            best = eligible.loc[eligible["roas"].idxmax()]
            out.append(f"Best-returning campaign: **{best['campaign']}** with {best['roas']:.2f}x ROAS.")

    # Budget pacing (pro-rated for a partial month)
    budget = r.client["monthly_budget"]
    if budget:
        days = (r.period.end - r.period.start).days + 1
        month_days = calendar.monthrange(r.period.start.year, r.period.start.month)[1]
        planned = budget * days / month_days
        pace = r.totals["spend"] / planned * 100
        out.append(f"Budget pacing: spent {pace:.0f}% of the planned {format_inr(planned)} for this period.")

    # Organic traffic and SEO
    organic = r.traffic.set_index("source")["change_pct"].get("organic") if not r.traffic.empty else None
    if organic is not None and not pd.isna(organic):
        out.append(f"Organic website sessions {'up' if organic > 0 else 'down'} {abs(organic):.1f}% "
                   f"vs {r.period.prev_label}.")
    if not r.seo.empty and r.seo["change"].notna().any():
        mover = r.seo.loc[r.seo["change"].abs().idxmax()]
        if abs(mover["change"]) >= 3:
            direction = "climbed" if mover["change"] > 0 else "dropped"
            out.append(f"SEO: “{mover['keyword']}” {direction} from position {mover['start_position']:.0f} "
                       f"to {mover['end_position']:.0f}.")
    return [h for h in out if h]


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------
def format_inr(amount: float, decimals: int = 0) -> str:
    """Indian digit grouping: 6328100.5 -> '₹63,28,101' (lakh/crore style commas)."""
    sign = "-" if amount < 0 else ""
    amount = abs(round(amount, decimals))
    whole, _, fraction = f"{amount:.{decimals}f}".partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return f"{sign}₹{whole}" + (f".{fraction}" if fraction else "")


def _frame(conn, query) -> pd.DataFrame:
    result = conn.execute(query)
    return pd.DataFrame(result.fetchall(), columns=list(result.keys()))
