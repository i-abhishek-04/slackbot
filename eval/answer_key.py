"""The answer key: the correct answer to every eval question, computed directly with Pandas.

This deliberately does NOT use SQL or the app's own code paths. It works on
the generator's DataFrames, so it is an independent check: if the AI writes
wrong SQL, its result won't match what is computed here.

Dates follow the app's rules ("today" = 13 Dec 2026, a Sunday):
    this week = 7-13 Dec · last week = 30 Nov-6 Dec · last month = November
    this month = 1-13 Dec · last 3 months = September-November
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable

import pandas as pd

from magnus_pulse.data.seed_synthetic import generate_synthetic_data

D = dt.date.fromisoformat
THIS_WEEK = (D("2026-12-07"), D("2026-12-13"))
LAST_WEEK = (D("2026-11-30"), D("2026-12-06"))
THIS_MONTH = (D("2026-12-01"), D("2026-12-13"))
LAST_MONTH = (D("2026-11-01"), D("2026-11-30"))
OCTOBER = (D("2026-10-01"), D("2026-10-31"))
LAST_3_MONTHS = (D("2026-09-01"), D("2026-11-30"))


class Frames:
    """The synthetic data, joined into convenient tables."""

    def __init__(self, data: dict[str, pd.DataFrame] | None = None):
        d = data or generate_synthetic_data()
        clients = d["clients"].rename(columns={"id": "client_id", "name": "client"})
        campaigns = d["campaigns"].rename(columns={"id": "campaign_id", "name": "campaign"})
        self.clients = clients
        self.campaigns = campaigns.merge(clients[["client_id", "client"]], on="client_id")
        self.ads = d["ad_metrics_daily"].merge(
            self.campaigns[["campaign_id", "campaign", "platform", "objective", "status", "client_id", "client"]],
            on="campaign_id",
        ).merge(clients[["client_id", "account_manager"]], on="client_id")
        self.traffic = d["website_traffic_daily"].merge(clients[["client_id", "client"]], on="client_id")
        self.seo = d["seo_keywords"].merge(clients[["client_id", "client"]], on="client_id")


def between(df: pd.DataFrame, period: tuple[dt.date, dt.date]) -> pd.DataFrame:
    return df[(df["date"] >= period[0]) & (df["date"] <= period[1])]


ANSWER_KEY: dict[str, Callable[[Frames], dict]] = {}


def answer(qid: str):
    def register(func):
        ANSWER_KEY[qid] = func
        return func
    return register


def top(series: pd.Series, largest: bool = True) -> str:
    return str(series.idxmax() if largest else series.idxmin())


# --- Basic totals -------------------------------------------------------------------------
@answer("q01")
def _(f):  # How many leads did we generate last week?
    return {"number": int(between(f.ads, LAST_WEEK)["leads"].sum())}


@answer("q02")
def _(f):  # Total ad spend last month
    return {"number": round(float(between(f.ads, LAST_MONTH)["spend"].sum()), 2)}


@answer("q08")
def _(f):  # Active campaigns
    return {"number": int((f.campaigns["status"] == "active").sum())}


@answer("q09")
def _(f):  # Number of clients
    return {"number": len(f.clients)}


@answer("q14")
def _(f):  # WoodNest revenue in October
    rows = between(f.ads, OCTOBER)
    return {"number": round(float(rows[rows["client"] == "WoodNest Furniture"]["revenue"].sum()), 2)}


@answer("q17")
def _(f):  # Tadka orders from Meta this month
    rows = between(f.ads, THIS_MONTH)
    rows = rows[(rows["client"] == "Tadka Express Kitchens") & (rows["platform"] == "meta_ads")]
    return {"number": int(rows["conversions"].sum())}


@answer("q20")
def _(f):  # Skyline monthly budget
    return {"number": float(f.clients.set_index("client").loc["Skyline Habitat Developers", "monthly_budget"])}


# --- Rankings: "which ... best/worst/most" ------------------------------------------------------
@answer("q03")
def _(f):  # Worst Meta CPL last month
    rows = between(f.ads, LAST_MONTH)
    g = rows[rows["platform"] == "meta_ads"].groupby("client")[["spend", "leads"]].sum()
    cpl = (g["spend"] / g["leads"].where(g["leads"] > 0)).dropna()
    return {"names": [top(cpl)], "number": round(float(cpl.max()), 2)}


@answer("q04")
def _(f):  # Best ROAS last month
    g = between(f.ads, LAST_MONTH).groupby("client")[["revenue", "spend"]].sum()
    roas = g["revenue"] / g["spend"]
    return {"names": [top(roas)], "number": round(float(roas.max()), 2)}


@answer("q06")
def _(f):  # Clients with a drop in organic traffic this week vs last week
    organic = f.traffic[f.traffic["source"] == "organic"]
    now = between(organic, THIS_WEEK).groupby("client")["sessions"].sum()
    before = between(organic, LAST_WEEK).groupby("client")["sessions"].sum()
    change = (now - before) / before
    return {"names": [top(change, largest=False)], "set": sorted(change[change < 0].index)}


@answer("q07")
def _(f):  # Biggest Meta CPL increase this week vs last week
    meta = f.ads[f.ads["platform"] == "meta_ads"]

    def cpl(period):
        g = between(meta, period).groupby("client")[["spend", "leads"]].sum()
        return g["spend"] / g["leads"].where(g["leads"] > 0)

    change = ((cpl(THIS_WEEK) - cpl(LAST_WEEK)) / cpl(LAST_WEEK)).dropna()
    return {"names": [top(change)]}


@answer("q11")
def _(f):  # Keyword with the highest search volume
    return {"names": [top(f.seo.groupby("keyword")["search_volume"].max())]}


@answer("q12")
def _(f):  # Client with the most 'near me' keywords
    near = f.seo[f.seo["is_near_me"]].groupby("client")["keyword"].nunique()
    return {"names": [top(near)], "number": int(near.max())}


@answer("q15")
def _(f):  # Campaign with the most leads last month
    g = between(f.ads, LAST_MONTH).groupby("campaign")["leads"].sum()
    return {"names": [top(g)], "number": int(g.max())}


@answer("q18")
def _(f):  # Account manager with the most ad spend last month
    g = between(f.ads, LAST_MONTH).groupby("account_manager")["spend"].sum()
    return {"names": [top(g)]}


@answer("q19")
def _(f):  # Month with the highest total ad revenue
    revenue = f.ads.groupby(pd.to_datetime(f.ads["date"]).dt.strftime("%Y-%m"))["revenue"].sum()
    best = top(revenue)
    return {"names": [best, pd.Timestamp(best + "-01").strftime("%B")]}  # "2026-11" or "November"


@answer("q22")
def _(f):  # Paused or ended campaigns
    return {"set": sorted(f.campaigns[f.campaigns["status"].isin(["paused", "ended"])]["campaign"])}


# --- Comparisons, ratios and changes ------------------------------------------------------------
@answer("q05")
def _(f):  # Google vs Meta spend for Aranya, last 3 months
    rows = between(f.ads, LAST_3_MONTHS)
    rows = rows[rows["client"] == "Aranya Skin Co."]
    monthly = rows.groupby([pd.to_datetime(rows["date"]).dt.strftime("%Y-%m"), "platform"])["spend"].sum()
    totals = rows.groupby("platform")["spend"].sum()
    return {"number_sets": [[round(float(v), 2) for v in monthly], [round(float(v), 2) for v in totals]]}


@answer("q10")
def _(f):  # SmileCraft's current position for 'dentist near me'
    rows = f.seo[(f.seo["client"] == "SmileCraft Dental") & (f.seo["keyword"] == "dentist near me")]
    return {"number": int(rows.loc[rows["date"].idxmax(), "position"])}


@answer("q13")
def _(f):  # CTR of Aranya's brand search campaign last month
    rows = between(f.ads, LAST_MONTH)
    rows = rows[rows["campaign"] == "Aranya | Search | Brand"]
    return {"number": round(float(rows["clicks"].sum() / rows["impressions"].sum()), 4)}


@answer("q16")
def _(f):  # LedgerLoop's average daily ad spend in November
    rows = between(f.ads, LAST_MONTH)
    daily = rows[rows["client"] == "LedgerLoop"].groupby("date")["spend"].sum()
    return {"number": round(float(daily.mean()), 2)}


@answer("q21")
def _(f):  # IronCore organic sessions change this week vs last week (%)
    organic = f.traffic[(f.traffic["source"] == "organic") & (f.traffic["client"] == "IronCore Fitness Studio")]
    now, before = between(organic, THIS_WEEK)["sessions"].sum(), between(organic, LAST_WEEK)["sessions"].sum()
    return {"number": round(float((now - before) / before * 100), 1)}


@answer("q23")
def _(f):  # SmileCraft organic conversion rate last month
    rows = between(f.traffic, LAST_MONTH)
    rows = rows[(rows["client"] == "SmileCraft Dental") & (rows["source"] == "organic")]
    return {"number": round(float(rows["conversions"].sum() / rows["sessions"].sum()), 4)}


@answer("q28")
def _(f):  # Follow-up to q03: total leads for that client last month
    rows = between(f.ads, LAST_MONTH)
    return {"number": int(rows[rows["client"] == ANSWER_KEY["q03"](f)["names"][0]]["leads"].sum())}


# --- Questions with no numeric answer -------------------------------------------------------------
for _qid in ("q24", "q25", "q26", "q27"):
    ANSWER_KEY[_qid] = lambda f: {}


def compute_all(frames: Frames | None = None) -> dict[str, dict]:
    frames = frames or Frames()
    return {qid: func(frames) for qid, func in sorted(ANSWER_KEY.items())}
