"""Weekly Pulse: compare this week with last week for every client and flag what changed.

Everything here is plain Pandas with simple, explainable rules: no AI.
The AI only gets these finished numbers afterwards to write a summary
(see core/pulse.py), so it can never miscalculate them.

The rules (thresholds live in `Thresholds` and are easy to tune):

    Cost per lead (per client and platform) up/down by 25%+   -> warning / good
    Leads (per client) down by 25%+                            -> warning
    ROAS (sales clients) down/up by 25%+                       -> warning / good
    Organic website sessions down 15%+ / up 20%+               -> warning / good
    Ad spend changed by 30%+                                   -> info (budget pacing)
    Average SEO position worse/better by 3+ places in 6 weeks  -> warning / good
    Highest ROAS of the week                                   -> good (top performer)

A change of twice the threshold is "critical". Rules need a minimum volume
(e.g. 20 leads) so tiny numbers don't cause false alarms: 2 leads -> 1 lead
is "-50%" but means nothing.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Literal

import pandas as pd
from sqlalchemy import Engine, func, select

from magnus_pulse.analytics.kpis import format_inr
from magnus_pulse.data.models import AdMetricDaily, Campaign, Client, SeoKeyword, WebsiteTrafficDaily

Severity = Literal["critical", "warning", "good", "info"]
SEVERITY_ORDER = {"critical": 0, "warning": 1, "good": 2, "info": 3}
PLATFORM_NAMES = {"google_ads": "Google Ads", "meta_ads": "Meta"}


@dataclass(frozen=True)
class Thresholds:
    cpl_change: float = 0.25
    leads_change: float = 0.25
    roas_change: float = 0.25
    organic_drop: float = 0.15
    organic_rise: float = 0.20
    spend_change: float = 0.30
    seo_positions: float = 3.0
    seo_weeks: int = 6  # SEO moves slowly, so compare with 6 weeks ago
    min_leads: int = 20  # both weeks need at least this many leads for lead rules
    min_orders: int = 10  # ...and orders for ROAS rules
    min_sessions: int = 200  # ...and organic sessions for traffic rules


@dataclass(frozen=True)
class Alert:
    client: str
    severity: Severity
    metric: str  # e.g. "cpl", "organic_sessions"
    icon: str
    title: str  # one line, e.g. "VidyaPath Learning: Meta cost per lead up 44%"
    detail: str  # the numbers behind it
    change_pct: float | None = None


@dataclass
class PulseReport:
    week_start: dt.date
    week_end: dt.date
    prev_start: dt.date
    prev_end: dt.date
    alerts: list[Alert]
    scorecard: pd.DataFrame  # one row per client
    totals: dict[str, float] = field(default_factory=dict)

    @property
    def attention(self) -> list[Alert]:
        return [a for a in self.alerts if a.severity in ("critical", "warning")]

    @property
    def good_news(self) -> list[Alert]:
        return [a for a in self.alerts if a.severity == "good"]

    @property
    def info(self) -> list[Alert]:
        return [a for a in self.alerts if a.severity == "info"]


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------
def available_weeks(engine: Engine) -> list[dt.date]:
    """Week-end dates (newest first) that have a full week AND a full previous week of data."""
    with engine.connect() as conn:
        first, last = conn.execute(select(func.min(AdMetricDaily.date), func.max(AdMetricDaily.date))).one()
    weeks, end = [], last
    while end - dt.timedelta(days=13) >= first:
        weeks.append(end)
        end -= dt.timedelta(days=7)
    return weeks


def weekly_pulse(engine: Engine, week_end: dt.date | None = None,
                 thresholds: Thresholds = Thresholds()) -> PulseReport:
    """Load two weeks of data, build the scorecard and run every rule."""
    week_end = week_end or available_weeks(engine)[0]
    week_start = week_end - dt.timedelta(days=6)
    prev_end = week_start - dt.timedelta(days=1)
    prev_start = prev_end - dt.timedelta(days=6)

    ads, traffic, seo = _load(engine, prev_start, week_end, thresholds.seo_weeks)
    ads["period"] = (ads["date"] >= week_start).map({True: "this", False: "last"})
    traffic["period"] = (traffic["date"] >= week_start).map({True: "this", False: "last"})

    alerts = run_rules(ads, traffic, seo, thresholds)
    return PulseReport(
        week_start=week_start,
        week_end=week_end,
        prev_start=prev_start,
        prev_end=prev_end,
        alerts=alerts,
        scorecard=build_scorecard(ads, traffic, seo),
        totals=_totals(ads),
    )


# ---------------------------------------------------------------------------
# Rules (pure functions on DataFrames, so they are easy to test)
# ---------------------------------------------------------------------------
def run_rules(ads: pd.DataFrame, traffic: pd.DataFrame, seo: pd.DataFrame,
              t: Thresholds = Thresholds()) -> list[Alert]:
    alerts: list[Alert] = []
    alerts += _cpl_rules(ads, t)
    alerts += _leads_rules(ads, t)
    alerts += _roas_rules(ads, t)
    alerts += _spend_rules(ads, t)
    alerts += _organic_rules(traffic, t)
    alerts += _seo_rules(seo, t)
    return sorted(alerts, key=lambda a: (SEVERITY_ORDER[a.severity], -abs(a.change_pct or 0)))


def _two_weeks(df: pd.DataFrame, keys: list[str], cols: list[str]) -> pd.DataFrame:
    """Sum `cols` per key for 'this' and 'last' week -> columns like leads_this, leads_last."""
    wide = df.groupby(keys + ["period"])[cols].sum().unstack("period", fill_value=0)
    wide.columns = [f"{col}_{period}" for col, period in wide.columns]
    for col in cols:  # a week with no rows at all still needs its columns
        for period in ("this", "last"):
            wide[f"{col}_{period}"] = wide.get(f"{col}_{period}", 0)
    return wide.reset_index()


def _pct(new: float, old: float) -> float:
    return (new - old) / old * 100 if old else float("nan")


def _severity(change: float, threshold: float, bad: bool) -> Severity:
    if not bad:
        return "good"
    return "critical" if abs(change) >= 2 * threshold * 100 else "warning"


def _cpl_rules(ads: pd.DataFrame, t: Thresholds) -> list[Alert]:
    leads_ads = ads[ads["objective"] == "leads"]
    if leads_ads.empty:
        return []
    w = _two_weeks(leads_ads, ["client", "platform"], ["spend", "leads"])
    alerts = []
    for r in w.itertuples():
        if min(r.leads_this, r.leads_last) < t.min_leads:
            continue
        cpl_now, cpl_before = r.spend_this / r.leads_this, r.spend_last / r.leads_last
        change = _pct(cpl_now, cpl_before)
        if abs(change) < t.cpl_change * 100:
            continue
        worse = change > 0
        platform = PLATFORM_NAMES.get(r.platform, r.platform)
        alerts.append(Alert(
            client=r.client,
            severity=_severity(change, t.cpl_change, bad=worse),
            metric="cpl",
            icon="⚠️" if worse else "✅",
            title=f"{r.client}: {platform} cost per lead {'up' if worse else 'down'} {abs(change):.0f}%",
            detail=(f"{format_inr(cpl_before)} → {format_inr(cpl_now)} per lead week-over-week "
                    f"({r.leads_last:,} → {r.leads_this:,} leads)."),
            change_pct=round(change, 1),
        ))
    return alerts


def _leads_rules(ads: pd.DataFrame, t: Thresholds) -> list[Alert]:
    w = _two_weeks(ads[ads["objective"] == "leads"], ["client"], ["leads"])
    alerts = []
    for r in w.itertuples():
        if r.leads_last < t.min_leads:
            continue
        change = _pct(r.leads_this, r.leads_last)
        if change <= -t.leads_change * 100:
            alerts.append(Alert(r.client, _severity(change, t.leads_change, True), "leads", "📉",
                                f"{r.client}: leads down {abs(change):.0f}%",
                                f"{r.leads_last:,} → {r.leads_this:,} leads week-over-week.",
                                round(change, 1)))
    return alerts


def _roas_rules(ads: pd.DataFrame, t: Thresholds) -> list[Alert]:
    sales = ads[ads["objective"] == "sales"]
    if sales.empty:
        return []
    w = _two_weeks(sales, ["client"], ["spend", "revenue", "conversions"])
    w = w[(w["spend_this"] > 0) & (w["spend_last"] > 0)]
    w["roas_this"] = w["revenue_this"] / w["spend_this"]
    w["roas_last"] = w["revenue_last"] / w["spend_last"]

    alerts = []
    if not w.empty:  # the week's top performer
        best = w.loc[w["roas_this"].idxmax()]
        alerts.append(Alert(best["client"], "good", "roas_best", "🏆",
                            f"{best['client']}: best ROAS this week ({best['roas_this']:.2f}x)",
                            f"{format_inr(best['revenue_this'])} revenue from "
                            f"{format_inr(best['spend_this'])} ad spend."))
    for r in w.itertuples():
        if min(r.conversions_this, r.conversions_last) < t.min_orders:
            continue
        change = _pct(r.roas_this, r.roas_last)
        if abs(change) >= t.roas_change * 100:
            worse = change < 0
            alerts.append(Alert(r.client, _severity(change, t.roas_change, worse), "roas",
                                "⚠️" if worse else "📈",
                                f"{r.client}: ROAS {'down' if worse else 'up'} {abs(change):.0f}%",
                                f"{r.roas_last:.2f}x → {r.roas_this:.2f}x week-over-week.",
                                round(change, 1)))
    return alerts


def _spend_rules(ads: pd.DataFrame, t: Thresholds) -> list[Alert]:
    w = _two_weeks(ads, ["client"], ["spend"])
    alerts = []
    for r in w.itertuples():
        change = _pct(r.spend_this, r.spend_last)
        if r.spend_last > 0 and abs(change) >= t.spend_change * 100:
            alerts.append(Alert(r.client, "info", "spend", "💸",
                                f"{r.client}: ad spend {'up' if change > 0 else 'down'} {abs(change):.0f}%",
                                f"{format_inr(r.spend_last)} → {format_inr(r.spend_this)}. "
                                "Check this matches the plan.", round(change, 1)))
    return alerts


def _organic_rules(traffic: pd.DataFrame, t: Thresholds) -> list[Alert]:
    organic = traffic[traffic["source"] == "organic"]
    w = _two_weeks(organic, ["client"], ["sessions"])
    alerts = []
    for r in w.itertuples():
        if r.sessions_last < t.min_sessions:
            continue
        change = _pct(r.sessions_this, r.sessions_last)
        if change <= -t.organic_drop * 100:
            alerts.append(Alert(r.client, _severity(change, t.organic_drop, True), "organic_sessions", "📉",
                                f"{r.client}: organic traffic down {abs(change):.0f}%",
                                f"{r.sessions_last:,} → {r.sessions_this:,} organic sessions week-over-week.",
                                round(change, 1)))
        elif change >= t.organic_rise * 100:
            alerts.append(Alert(r.client, "good", "organic_sessions", "📈",
                                f"{r.client}: organic traffic up {change:.0f}%",
                                f"{r.sessions_last:,} → {r.sessions_this:,} organic sessions week-over-week.",
                                round(change, 1)))
    return alerts


def _seo_rules(seo: pd.DataFrame, t: Thresholds) -> list[Alert]:
    if seo.empty or seo["date"].nunique() < 2:
        return []
    latest, earlier = seo["date"].max(), seo["date"].min()
    avg = seo.groupby(["client", "date"])["position"].mean().unstack("date")
    alerts = []
    for client, row in avg.iterrows():
        before, now = row.get(earlier), row.get(latest)
        if pd.isna(before) or pd.isna(now):
            continue
        moved = now - before  # positive = worse (further down the page)
        if abs(moved) < t.seo_positions:
            continue
        worse = moved > 0
        alerts.append(Alert(client, "warning" if worse else "good", "seo_position", "🔻" if worse else "🔎",
                            f"{client}: SEO rankings {'slipped' if worse else 'improved'} "
                            f"{abs(moved):.1f} places in {t.seo_weeks} weeks",
                            f"Average keyword position {before:.1f} → {now:.1f} "
                            f"({earlier:%d %b} → {latest:%d %b}; lower is better)."))
    return alerts


# ---------------------------------------------------------------------------
# Scorecard and totals
# ---------------------------------------------------------------------------
def build_scorecard(ads: pd.DataFrame, traffic: pd.DataFrame, seo: pd.DataFrame) -> pd.DataFrame:
    """One row per client: this week's key numbers and the change vs last week (%)."""
    w = _two_weeks(ads, ["client", "business_goal"], ["spend", "leads", "revenue"]).set_index("client")
    organic = _two_weeks(traffic[traffic["source"] == "organic"], ["client"], ["sessions"]).set_index("client")

    card = pd.DataFrame(index=w.index)
    card["goal"] = w["business_goal"]
    card["spend"] = w["spend_this"].round(0)
    card["spend_change_pct"] = _pct_series(w["spend_this"], w["spend_last"])
    card["leads"] = w["leads_this"]
    card["leads_change_pct"] = _pct_series(w["leads_this"], w["leads_last"])
    cpl_now = w["spend_this"] / w["leads_this"].where(w["leads_this"] > 0)
    cpl_before = w["spend_last"] / w["leads_last"].where(w["leads_last"] > 0)
    card["cpl"] = cpl_now.round(2)
    card["cpl_change_pct"] = _pct_series(cpl_now, cpl_before)
    roas_now = w["revenue_this"] / w["spend_this"]
    roas_before = w["revenue_last"] / w["spend_last"]
    sales = card["goal"] == "sales"
    card["roas"] = roas_now.where(sales).round(2)
    card["roas_change_pct"] = _pct_series(roas_now, roas_before).where(sales)
    card["organic_sessions"] = organic["sessions_this"].reindex(card.index)
    card["organic_change_pct"] = _pct_series(organic["sessions_this"], organic["sessions_last"]).reindex(card.index)
    if not seo.empty:
        latest = seo[seo["date"] == seo["date"].max()].groupby("client")["position"].mean()
        card["avg_seo_position"] = latest.reindex(card.index).round(1)
    lead_cols = ["leads", "leads_change_pct", "cpl", "cpl_change_pct"]
    card[lead_cols] = card[lead_cols].astype(float).where(card["goal"] == "leads")  # blank for sales clients
    return card.reset_index().sort_values("client", ignore_index=True)


def _pct_series(new: pd.Series, old: pd.Series) -> pd.Series:
    return ((new - old) / old.where(old != 0) * 100).round(1)


def _totals(ads: pd.DataFrame) -> dict[str, float]:
    sums = ads.groupby("period")[["spend", "leads", "revenue"]].sum()
    get = lambda col, p: float(sums[col].get(p, 0.0))  # noqa: E731
    return {f"{col}_{p}": get(col, p) for col in ("spend", "leads", "revenue") for p in ("this", "last")}


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------
def _load(engine: Engine, start: dt.date, end: dt.date, seo_weeks: int):
    ads_q = (
        select(Client.name.label("client"), Client.business_goal, Campaign.platform, Campaign.objective,
               AdMetricDaily.date, AdMetricDaily.spend, AdMetricDaily.leads,
               AdMetricDaily.conversions, AdMetricDaily.revenue)
        .join(Campaign, Campaign.id == AdMetricDaily.campaign_id)
        .join(Client, Client.id == Campaign.client_id)
        .where(AdMetricDaily.date.between(start, end))
    )
    traffic_q = (
        select(Client.name.label("client"), WebsiteTrafficDaily.date, WebsiteTrafficDaily.source,
               WebsiteTrafficDaily.sessions)
        .join(Client, Client.id == WebsiteTrafficDaily.client_id)
        .where(WebsiteTrafficDaily.date.between(start, end))
    )
    with engine.connect() as conn:
        ads = _frame(conn, ads_q)
        traffic = _frame(conn, traffic_q)
        latest = conn.execute(select(func.max(SeoKeyword.date)).where(SeoKeyword.date <= end)).scalar()
        seo = pd.DataFrame(columns=["client", "date", "position"])
        if latest is not None:
            earlier = latest - dt.timedelta(weeks=seo_weeks)
            seo = _frame(conn, select(Client.name.label("client"), SeoKeyword.date, SeoKeyword.position)
                         .join(Client, Client.id == SeoKeyword.client_id)
                         .where(SeoKeyword.date.in_([earlier, latest])))
    return ads, traffic, seo


def _frame(conn, query) -> pd.DataFrame:
    result = conn.execute(query)
    return pd.DataFrame(result.fetchall(), columns=list(result.keys()))
