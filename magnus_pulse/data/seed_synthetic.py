"""Synthetic (fake but realistic) marketing data for 8 Indian clients.

Run it from the repo root:

    python -m magnus_pulse.data.seed_synthetic

It wipes the database, fills it with 26 weeks of daily data and prints a
short summary. The same seed always produces exactly the same numbers,
which our tests and the eval script (Step 7) depend on.

How the numbers are made (the "funnel"):

    daily budget -> spend -> clicks (spend / cost-per-click)
                 -> impressions (clicks / click-through-rate)
                 -> leads or orders (clicks x conversion rate, with randomness)
                 -> revenue (orders x average order value)

Small random noise, weekday patterns and a Diwali bump make it look real.
On top of that we plant four stories the app should discover by itself:

    STORY 1  VidyaPath Learning: Meta cost-per-lead jumps ~40% in the latest week
    STORY 2  SmileCraft Dental: Google rankings improve steadily, organic traffic grows
    STORY 3  IronCore Fitness: organic traffic slides for weeks, then drops ~25% in the latest week
    STORY 4  Aranya Skin Co.: the clear top performer (highest ROAS)

All business names are fictional.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import numpy as np
import pandas as pd
from sqlalchemy import Engine, func, inspect, select

from magnus_pulse.data.db import get_engine, reset_db, table_row_counts
from magnus_pulse.data.models import (
    AdMetricDaily,
    Campaign,
    Client,
    SeoKeyword,
    WebsiteTrafficDaily,
)

# ---------------------------------------------------------------------------
# Fixed settings: change these and every number changes.
# ---------------------------------------------------------------------------
SEED = 42
END_DATE = dt.date(2026, 12, 13)  # a Sunday, so the data ends on a full week
N_DAYS = 182  # 26 full weeks: Mon 15 Jun 2026 -> Sun 13 Dec 2026
START_DATE = END_DATE - dt.timedelta(days=N_DAYS - 1)
DIWALI = dt.date(2026, 11, 8)

# Weekday multipliers on conversion rates (Mon ... Sun).
WEEKDAY_PATTERNS = {
    "b2c": [1.00, 1.00, 1.00, 1.00, 0.95, 0.90, 0.95],  # consumers: flat-ish
    "b2b": [1.10, 1.15, 1.10, 1.05, 1.00, 0.60, 0.55],  # businesses: quiet weekends
    "food": [0.85, 0.85, 0.90, 0.95, 1.15, 1.30, 1.25],  # food delivery: busy weekends
}


# ---------------------------------------------------------------------------
# The "world": clients, campaigns and keywords.
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ClientSpec:
    name: str
    industry: str
    city: str
    goal: str  # "leads" or "sales"
    account_manager: str
    onboarded_on: dt.date
    weekday_pattern: str
    # Average daily website sessions by non-paid source, and site conversion rate.
    organic: int
    social: int
    direct: int
    referral: int
    site_cvr: float


@dataclass(frozen=True)
class CampaignSpec:
    client: str
    name: str
    platform: str  # "google_ads" or "meta_ads"
    objective: str  # "leads" or "sales"
    daily_budget: float  # INR
    cpc: float  # average cost per click, INR
    ctr: float  # click-through rate (clicks / impressions)
    cvr: float  # conversion rate (clicks -> leads, or clicks -> orders)
    aov: float = 0.0  # average order value, INR (sales campaigns)
    qualified_rate: float = 0.0  # share of leads that become qualified (lead campaigns)
    start: dt.date = START_DATE
    last_day: dt.date | None = None  # last day with data; None = still running
    status: str = "active"


@dataclass(frozen=True)
class KeywordSpec:
    client: str
    keyword: str
    search_volume: int
    start_pos: int
    end_pos: int
    near_me: bool = False
    trend_from_week: int = 0  # ranking stays flat until this week, then moves


CLIENTS = [
    ClientSpec("Aranya Skin Co.", "D2C Skincare", "Mumbai", "sales", "Priya Sharma",
               dt.date(2025, 3, 10), "b2c", 1400, 450, 600, 80, 0.025),
    ClientSpec("SmileCraft Dental", "Dental Clinics", "Pune", "leads", "Rahul Verma",
               dt.date(2026, 5, 4), "b2c", 140, 40, 90, 25, 0.06),
    ClientSpec("VidyaPath Learning", "Ed-tech", "Bengaluru", "leads", "Ananya Iyer",
               dt.date(2025, 8, 18), "b2c", 1100, 300, 350, 60, 0.035),
    ClientSpec("Tadka Express Kitchens", "Cloud Kitchen", "Hyderabad", "sales", "Karan Mehta",
               dt.date(2025, 11, 3), "food", 260, 220, 300, 30, 0.08),
    ClientSpec("Skyline Habitat Developers", "Real Estate", "Gurugram", "leads", "Priya Sharma",
               dt.date(2024, 9, 16), "b2c", 220, 60, 110, 30, 0.02),
    ClientSpec("IronCore Fitness Studio", "Fitness Studio", "New Delhi", "leads", "Rahul Verma",
               dt.date(2024, 6, 3), "b2c", 280, 90, 80, 20, 0.05),
    ClientSpec("LedgerLoop", "B2B SaaS", "Bengaluru", "leads", "Ananya Iyer",
               dt.date(2026, 2, 9), "b2b", 750, 70, 260, 90, 0.03),
    ClientSpec("WoodNest Furniture", "Furniture E-commerce", "Jaipur", "sales", "Karan Mehta",
               dt.date(2025, 6, 23), "b2c", 600, 200, 180, 40, 0.006),
]

CAMPAIGNS = [
    # Aranya Skin Co. -- STORY 4: strong brand search + improving conversion rate
    CampaignSpec("Aranya Skin Co.", "Aranya | Search | Brand", "google_ads", "sales",
                 2500, 6, 0.12, 0.080, aov=950),
    CampaignSpec("Aranya Skin Co.", "Aranya | Shopping | Serums", "google_ads", "sales",
                 6000, 11, 0.015, 0.030, aov=1100),
    CampaignSpec("Aranya Skin Co.", "Aranya | Meta | Advantage+ Shopping", "meta_ads", "sales",
                 9000, 9, 0.012, 0.025, aov=1050),
    # SmileCraft Dental
    CampaignSpec("SmileCraft Dental", "SmileCraft | Search | Dentist Near Me", "google_ads", "leads",
                 3500, 28, 0.060, 0.110, qualified_rate=0.35),
    CampaignSpec("SmileCraft Dental", "SmileCraft | Search | Implants & Root Canal", "google_ads", "leads",
                 2000, 40, 0.050, 0.080, qualified_rate=0.30),
    CampaignSpec("SmileCraft Dental", "SmileCraft | Meta | Free Dental Checkup", "meta_ads", "leads",
                 2500, 8, 0.011, 0.035, qualified_rate=0.25),
    # VidyaPath Learning -- STORY 1 lives in its two Meta campaigns
    CampaignSpec("VidyaPath Learning", "VidyaPath | Search | JEE Online Coaching", "google_ads", "leads",
                 4000, 35, 0.050, 0.090, qualified_rate=0.20),
    CampaignSpec("VidyaPath Learning", "VidyaPath | Meta | Lead Form - JEE 2027", "meta_ads", "leads",
                 6000, 7, 0.013, 0.030, qualified_rate=0.15),
    CampaignSpec("VidyaPath Learning", "VidyaPath | Meta | Free Webinar Signups", "meta_ads", "leads",
                 3500, 6, 0.012, 0.040, qualified_rate=0.10),
    # Tadka Express Kitchens
    CampaignSpec("Tadka Express Kitchens", "Tadka | Search | Biryani Delivery", "google_ads", "sales",
                 2000, 9, 0.070, 0.070, aov=380),
    CampaignSpec("Tadka Express Kitchens", "Tadka | Meta | Weekend Combo Offers", "meta_ads", "sales",
                 3000, 5, 0.016, 0.040, aov=360),
    # Skyline Habitat Developers
    CampaignSpec("Skyline Habitat Developers", "Skyline | Search | 3BHK Sector 65", "google_ads", "leads",
                 9000, 65, 0.040, 0.050, qualified_rate=0.12),
    CampaignSpec("Skyline Habitat Developers", "Skyline | Display | Remarketing", "google_ads", "leads",
                 2500, 6, 0.006, 0.012, qualified_rate=0.10, start=dt.date(2026, 7, 1)),
    CampaignSpec("Skyline Habitat Developers", "Skyline | Meta | Site Visit Lead Form", "meta_ads", "leads",
                 8000, 12, 0.009, 0.020, qualified_rate=0.08),
    # IronCore Fitness Studio -- STORY 3 is in its website traffic and rankings
    CampaignSpec("IronCore Fitness Studio", "IronCore | Search | Gym Near Me", "google_ads", "leads",
                 1800, 14, 0.070, 0.080, qualified_rate=0.40),
    CampaignSpec("IronCore Fitness Studio", "IronCore | Meta | 7-Day Free Trial", "meta_ads", "leads",
                 2200, 6, 0.014, 0.035, qualified_rate=0.30),
    CampaignSpec("IronCore Fitness Studio", "IronCore | Meta | Summer Shred Challenge", "meta_ads", "leads",
                 2000, 5, 0.015, 0.040, qualified_rate=0.30,
                 last_day=dt.date(2026, 8, 31), status="ended"),
    # LedgerLoop (B2B SaaS)
    CampaignSpec("LedgerLoop", "LedgerLoop | Search | GST Invoicing Software", "google_ads", "leads",
                 7000, 85, 0.045, 0.090, qualified_rate=0.30),
    CampaignSpec("LedgerLoop", "LedgerLoop | Search | Competitor Terms", "google_ads", "leads",
                 3000, 110, 0.030, 0.050, qualified_rate=0.25,
                 last_day=dt.date(2026, 11, 22), status="paused"),
    CampaignSpec("LedgerLoop", "LedgerLoop | Meta | Free Trial - SMB Owners", "meta_ads", "leads",
                 4000, 18, 0.008, 0.045, qualified_rate=0.20, start=dt.date(2026, 8, 3)),
    # WoodNest Furniture
    CampaignSpec("WoodNest Furniture", "WoodNest | Shopping | Sheesham Beds", "google_ads", "sales",
                 5000, 15, 0.012, 0.0045, aov=9000),
    CampaignSpec("WoodNest Furniture", "WoodNest | Meta | Catalog Retargeting", "meta_ads", "sales",
                 4000, 7, 0.011, 0.0025, aov=8500, start=dt.date(2026, 9, 1)),
]

KEYWORDS = [
    # Aranya Skin Co. (national D2C brand: no "near me" terms)
    KeywordSpec("Aranya Skin Co.", "vitamin c serum for glowing skin", 49500, 12, 8),
    KeywordSpec("Aranya Skin Co.", "niacinamide serum for acne marks", 33100, 15, 11),
    KeywordSpec("Aranya Skin Co.", "best sunscreen for oily skin india", 40500, 19, 14),
    KeywordSpec("Aranya Skin Co.", "natural skincare brand india", 8100, 9, 6),
    # SmileCraft Dental -- STORY 2: big, steady ranking gains
    KeywordSpec("SmileCraft Dental", "dentist near me", 14800, 31, 4, near_me=True),
    KeywordSpec("SmileCraft Dental", "dental clinic near me", 9900, 27, 5, near_me=True),
    KeywordSpec("SmileCraft Dental", "best dentist in pune", 2400, 18, 3),
    KeywordSpec("SmileCraft Dental", "root canal treatment cost in pune", 1300, 22, 6),
    KeywordSpec("SmileCraft Dental", "teeth whitening pune", 880, 35, 9),
    KeywordSpec("SmileCraft Dental", "dental implants pune", 1000, 40, 12),
    # VidyaPath Learning
    KeywordSpec("VidyaPath Learning", "jee online coaching", 22200, 14, 12),
    KeywordSpec("VidyaPath Learning", "online coaching for jee 2027", 6600, 18, 15),
    KeywordSpec("VidyaPath Learning", "best online classes for class 11 physics", 4400, 21, 19),
    KeywordSpec("VidyaPath Learning", "neet online coaching", 27100, 24, 23),
    KeywordSpec("VidyaPath Learning", "coaching classes near me", 33100, 38, 35, near_me=True),
    # Tadka Express Kitchens
    KeywordSpec("Tadka Express Kitchens", "biryani delivery near me", 18100, 8, 6, near_me=True),
    KeywordSpec("Tadka Express Kitchens", "hyderabadi biryani online order", 4400, 6, 5),
    KeywordSpec("Tadka Express Kitchens", "healthy tiffin service hyderabad", 1600, 11, 9),
    KeywordSpec("Tadka Express Kitchens", "cloud kitchen near me", 2900, 13, 12, near_me=True),
    KeywordSpec("Tadka Express Kitchens", "late night food delivery hyderabad", 2400, 10, 8),
    # Skyline Habitat Developers
    KeywordSpec("Skyline Habitat Developers", "3 bhk flats in gurugram", 12100, 17, 15),
    KeywordSpec("Skyline Habitat Developers", "luxury apartments sector 65 gurugram", 1900, 9, 7),
    KeywordSpec("Skyline Habitat Developers", "new residential projects in gurugram", 8100, 22, 19),
    KeywordSpec("Skyline Habitat Developers", "property dealers near me", 40500, 45, 42, near_me=True),
    KeywordSpec("Skyline Habitat Developers", "ready to move flats gurugram", 5400, 14, 13),
    # IronCore Fitness Studio -- STORY 3: rankings slip from week 15 onwards
    KeywordSpec("IronCore Fitness Studio", "gym near me", 60500, 4, 13, near_me=True, trend_from_week=15),
    KeywordSpec("IronCore Fitness Studio", "gym near me with personal trainer", 2900, 6, 18,
                near_me=True, trend_from_week=15),
    KeywordSpec("IronCore Fitness Studio", "best gym in south delhi", 1900, 3, 9, trend_from_week=15),
    KeywordSpec("IronCore Fitness Studio", "crossfit near me", 3600, 7, 16, near_me=True, trend_from_week=15),
    KeywordSpec("IronCore Fitness Studio", "zumba classes near me", 5400, 9, 21, near_me=True, trend_from_week=15),
    # LedgerLoop
    KeywordSpec("LedgerLoop", "gst invoicing software", 9900, 11, 7),
    KeywordSpec("LedgerLoop", "free invoice generator india", 14800, 16, 13),
    KeywordSpec("LedgerLoop", "e-invoicing software for small business", 2900, 19, 14),
    KeywordSpec("LedgerLoop", "tally alternative", 4400, 13, 10),
    KeywordSpec("LedgerLoop", "accounting software for small business india", 6600, 23, 18),
    # WoodNest Furniture
    KeywordSpec("WoodNest Furniture", "sheesham wood bed online", 5400, 8, 6),
    KeywordSpec("WoodNest Furniture", "solid wood dining table 6 seater", 8100, 12, 10),
    KeywordSpec("WoodNest Furniture", "furniture shop near me", 9900, 26, 24, near_me=True),
    KeywordSpec("WoodNest Furniture", "wooden sofa set online india", 6600, 15, 12),
    KeywordSpec("WoodNest Furniture", "furniture store in jaipur", 2900, 7, 6),
]

FESTIVE_CLIENTS = {"Aranya Skin Co.", "WoodNest Furniture"}  # online shopping peaks at Diwali

# How likely a visitor from each source is to convert, relative to the site average.
SOURCE_CVR_FACTOR = {"organic": 1.0, "paid": 1.1, "social": 0.5, "direct": 1.4, "referral": 0.9}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _rng(*keys: int) -> np.random.Generator:
    """A random generator per (seed, entity), so changing one campaign doesn't reshuffle the rest."""
    return np.random.default_rng([SEED, *keys])


def _calendar() -> pd.DataFrame:
    """One row per day with the shared time-based multipliers."""
    dates = pd.date_range(START_DATE, END_DATE, freq="D")
    day = np.arange(N_DAYS)
    t = day / (N_DAYS - 1)  # 0.0 on the first day -> 1.0 on the last day
    days_from_diwali = (dates - pd.Timestamp(DIWALI)).days.to_numpy()
    return pd.DataFrame({
        "date": dates.date,
        "day": day,
        "t": t,
        "weekday": dates.day_of_week.to_numpy(),  # 0 = Monday
        "growth": 1 + 0.12 * t,  # the agency slowly scales budgets
        "festive": np.exp(-((days_from_diwali / 9.0) ** 2)),  # 0..1 bump around Diwali
    })


def _latest_week_mask(dates: pd.Series) -> np.ndarray:
    return (dates > END_DATE - dt.timedelta(days=7)).to_numpy()


# ---------------------------------------------------------------------------
# Generators: each returns a DataFrame shaped exactly like one table.
# ---------------------------------------------------------------------------
def _make_clients() -> pd.DataFrame:
    rows = []
    for i, c in enumerate(CLIENTS, start=1):
        # Current budget: today's active campaigns, after the ~12% growth over 6 months.
        daily = sum(k.daily_budget for k in CAMPAIGNS if k.client == c.name and k.status == "active")
        daily *= 1.12
        rows.append({
            "id": i,
            "name": c.name,
            "industry": c.industry,
            "city": c.city,
            "business_goal": c.goal,
            "monthly_budget": float(round(daily * 30.4, -4)),  # rounded to nearest 10,000
            "account_manager": c.account_manager,
            "onboarded_on": c.onboarded_on,
            "is_active": True,
        })
    return pd.DataFrame(rows)


def _make_campaigns(client_ids: dict[str, int]) -> pd.DataFrame:
    rows = []
    for i, k in enumerate(CAMPAIGNS, start=1):
        rows.append({
            "id": i,
            "client_id": client_ids[k.client],
            "name": k.name,
            "platform": k.platform,
            "objective": k.objective,
            "status": k.status,
            "start_date": k.start,
            "end_date": k.last_day if k.status == "ended" else None,
            "daily_budget": float(k.daily_budget),
        })
    return pd.DataFrame(rows)


def _make_ad_metrics(cal: pd.DataFrame) -> pd.DataFrame:
    frames = []
    latest_week = _latest_week_mask(cal["date"])
    client_specs = {c.name: c for c in CLIENTS}

    for campaign_id, k in enumerate(CAMPAIGNS, start=1):
        rng = _rng(1, campaign_id)
        n = N_DAYS
        weekday = np.array(WEEKDAY_PATTERNS[client_specs[k.client].weekday_pattern])[cal["weekday"].to_numpy()]

        spend_factor = np.ones(n)
        cpc_factor = np.ones(n)
        cvr_factor = weekday.copy()

        if k.client in FESTIVE_CLIENTS:
            spend_factor *= 1 + 0.40 * cal["festive"].to_numpy()  # bigger budgets around Diwali
            cvr_factor *= 1 + 0.25 * cal["festive"].to_numpy()  # and people buy more

        # STORY 4: Aranya keeps getting better (+25% conversion rate over 6 months)
        if k.client == "Aranya Skin Co.":
            cvr_factor *= 1 + 0.25 * cal["t"].to_numpy()

        # STORY 1: VidyaPath's Meta lead forms get worse in the latest week
        # (fewer leads per click, slightly pricier clicks) -> CPL up ~40%.
        if k.client == "VidyaPath Learning" and k.platform == "meta_ads":
            cvr_factor[latest_week] *= 0.76
            cpc_factor[latest_week] *= 1.03

        spend = k.daily_budget * cal["growth"].to_numpy() * spend_factor * rng.normal(1, 0.06, n)
        cpc = k.cpc * cpc_factor * rng.lognormal(0, 0.07, n)
        clicks = np.round(spend / cpc).astype(int)
        impressions = np.round(clicks / (k.ctr * rng.lognormal(0, 0.08, n))).astype(int)
        # Expected results x ~12% day-to-day noise. (Pure Poisson noise made small
        # clients jump +/-20% week to week, which would bury the planted stories.)
        results = np.round(clicks * k.cvr * cvr_factor * rng.lognormal(0, 0.12, n)).astype(int)

        if k.objective == "leads":
            leads = results
            conversions = rng.binomial(leads, k.qualified_rate)
            revenue = np.zeros(n)
        else:
            leads = np.zeros(n, dtype=int)
            conversions = results
            revenue = conversions * k.aov * rng.lognormal(0, 0.10, n)

        df = pd.DataFrame({
            "campaign_id": campaign_id,
            "date": cal["date"],
            "impressions": impressions,
            "clicks": clicks,
            "spend": np.round(spend, 2),
            "leads": leads,
            "conversions": conversions,
            "revenue": np.round(revenue, 2),
        })
        running = (cal["date"] >= k.start) & (cal["date"] <= (k.last_day or END_DATE))
        frames.append(df[running])

    return pd.concat(frames, ignore_index=True)


def _organic_multiplier(client: str, cal: pd.DataFrame) -> np.ndarray:
    day = cal["day"].to_numpy()
    t = cal["t"].to_numpy()

    if client == "SmileCraft Dental":
        # STORY 2: better rankings -> organic visits grow ~2.6x over 6 months
        return 1 + 1.6 * t

    if client == "IronCore Fitness Studio":
        # STORY 3: flat, then a slow slide (rankings slipping), then a sharp
        # drop in the latest week (e.g. after a Google algorithm update).
        m = np.ones(N_DAYS)
        slide = (day >= 112) & (day < N_DAYS - 7)
        m[slide] = 1 - 0.25 * (day[slide] - 112) / 63
        m[day >= N_DAYS - 7] = 0.75 * 0.77
        return m

    return 1 + 0.08 * t  # everyone else: gentle growth


def _make_traffic(cal: pd.DataFrame, ads: pd.DataFrame, campaigns: pd.DataFrame,
                  client_ids: dict[str, int]) -> pd.DataFrame:
    # Paid sessions follow the ad clicks: ~86% of clicks become a recorded visit.
    clicks_by_client_day = (
        ads.merge(campaigns[["id", "client_id"]], left_on="campaign_id", right_on="id")
        .groupby(["client_id", "date"])["clicks"].sum()
    )

    frames = []
    for c in CLIENTS:
        cid = client_ids[c.name]
        rng = _rng(2, cid)
        n = N_DAYS
        weekday = np.array(WEEKDAY_PATTERNS[c.weekday_pattern])[cal["weekday"].to_numpy()]
        weekday = 1 + 0.6 * (weekday - 1)  # traffic swings a bit less than conversions
        trend = 1 + 0.10 * cal["t"].to_numpy()
        festive = 1 + (0.35 * cal["festive"].to_numpy() if c.name in FESTIVE_CLIENTS else 0)

        paid_clicks = clicks_by_client_day.loc[cid].reindex(cal["date"], fill_value=0).to_numpy()
        sessions = {
            "organic": c.organic * _organic_multiplier(c.name, cal) * weekday * festive,
            "paid": paid_clicks * 0.86,
            "social": c.social * trend * weekday * festive,
            "direct": c.direct * trend * weekday * festive,
            "referral": c.referral * trend,
        }
        for source, expected in sessions.items():
            visits = np.round(expected * rng.lognormal(0, 0.07, n)).astype(int)
            conversions = rng.poisson(visits * c.site_cvr * SOURCE_CVR_FACTOR[source] * weekday)
            frames.append(pd.DataFrame({
                "client_id": cid,
                "date": cal["date"],
                "source": source,
                "sessions": visits,
                "conversions": conversions,
            }))

    return pd.concat(frames, ignore_index=True).sort_values(["client_id", "date", "source"],
                                                            ignore_index=True)


def _make_seo(client_ids: dict[str, int]) -> pd.DataFrame:
    sundays = [START_DATE + dt.timedelta(days=6 + 7 * w) for w in range(N_DAYS // 7)]
    n_weeks = len(sundays)
    rows = []
    for i, k in enumerate(KEYWORDS, start=1):
        rng = _rng(3, i)
        for w, day in enumerate(sundays):
            progress = max(0, w - k.trend_from_week) / (n_weeks - 1 - k.trend_from_week)
            trend_pos = k.start_pos + (k.end_pos - k.start_pos) * progress
            noisy = trend_pos + rng.normal(0, 0.5 + 0.06 * trend_pos)  # rankings wobble a little
            rows.append({
                "client_id": client_ids[k.client],
                "keyword": k.keyword,
                "is_near_me": k.near_me,
                "search_volume": k.search_volume,
                "date": day,
                "position": int(np.clip(round(noisy), 1, 100)),
            })
    return pd.DataFrame(rows)


def generate_synthetic_data() -> dict[str, pd.DataFrame]:
    """Build every table as a DataFrame. Pure function: no database involved."""
    cal = _calendar()
    clients = _make_clients()
    client_ids = dict(zip(clients["name"], clients["id"]))
    campaigns = _make_campaigns(client_ids)
    ads = _make_ad_metrics(cal)
    traffic = _make_traffic(cal, ads, campaigns, client_ids)
    seo = _make_seo(client_ids)
    return {
        "clients": clients,
        "campaigns": campaigns,
        "ad_metrics_daily": ads,
        "seo_keywords": seo,
        "website_traffic_daily": traffic,
    }


# ---------------------------------------------------------------------------
# Writing to the database
# ---------------------------------------------------------------------------
# Parents first, so foreign keys always point at rows that already exist.
_INSERT_ORDER = [
    ("clients", Client),
    ("campaigns", Campaign),
    ("ad_metrics_daily", AdMetricDaily),
    ("seo_keywords", SeoKeyword),
    ("website_traffic_daily", WebsiteTrafficDaily),
]


def seed_database(engine: Engine, data: dict[str, pd.DataFrame] | None = None) -> dict[str, int]:
    """Wipe the database and load the synthetic data. Returns rows inserted per table."""
    data = data if data is not None else generate_synthetic_data()
    reset_db(engine)
    inserted = {}
    with engine.begin() as conn:  # one transaction: all tables load, or none do
        for name, model in _INSERT_ORDER:
            df = data[name].astype(object).where(data[name].notna(), None)  # NaN -> NULL
            records = df.to_dict("records")
            conn.execute(model.__table__.insert(), records)
            inserted[name] = len(records)
    return inserted


def ensure_seeded(engine: Engine) -> bool:
    """Seed the database only if it is missing or empty. Returns True if it seeded.

    The web app calls this on start-up, so a fresh deployment (e.g. on
    Streamlit Cloud, where the .db file is not in git) builds its own demo data.
    """
    if inspect(engine).has_table("clients"):
        with engine.connect() as conn:
            if conn.execute(select(func.count()).select_from(Client)).scalar_one() > 0:
                return False
    seed_database(engine)
    return True


# ---------------------------------------------------------------------------
# Story check: the numbers the app should "discover" later.
# ---------------------------------------------------------------------------
def planted_story_metrics(data: dict[str, pd.DataFrame]) -> dict[str, float | str]:
    """Measure the four planted stories directly with Pandas (used by tests and the CLI)."""
    clients = data["clients"].set_index("id")["name"]
    ads = data["ad_metrics_daily"].merge(
        data["campaigns"][["id", "client_id", "platform"]], left_on="campaign_id", right_on="id"
    )
    ads["client"] = ads["client_id"].map(clients)
    traffic = data["website_traffic_daily"].copy()
    traffic["client"] = traffic["client_id"].map(clients)
    seo = data["seo_keywords"].copy()
    seo["client"] = seo["client_id"].map(clients)

    this_week_start = END_DATE - dt.timedelta(days=6)
    last_week_start = END_DATE - dt.timedelta(days=13)

    def week(df: pd.DataFrame, start: dt.date) -> pd.DataFrame:
        return df[(df["date"] >= start) & (df["date"] < start + dt.timedelta(days=7))]

    def pct(new: float, old: float) -> float:
        return round((new - old) / old * 100, 1)

    # STORY 1
    meta = ads[(ads["client"] == "VidyaPath Learning") & (ads["platform"] == "meta_ads")]
    cpl_now = week(meta, this_week_start)["spend"].sum() / week(meta, this_week_start)["leads"].sum()
    cpl_before = week(meta, last_week_start)["spend"].sum() / week(meta, last_week_start)["leads"].sum()

    # STORY 2
    smile = seo[seo["client"] == "SmileCraft Dental"]
    first_pos = smile[smile["date"] == smile["date"].min()]["position"].mean()
    last_pos = smile[smile["date"] == smile["date"].max()]["position"].mean()

    # STORY 3
    iron = traffic[(traffic["client"] == "IronCore Fitness Studio") & (traffic["source"] == "organic")]
    organic_now = week(iron, this_week_start)["sessions"].sum()
    organic_before = week(iron, last_week_start)["sessions"].sum()

    # STORY 4
    sales_week = week(ads, this_week_start).groupby("client")[["revenue", "spend"]].sum()
    sales_week = sales_week[sales_week["revenue"] > 0]
    roas = (sales_week["revenue"] / sales_week["spend"]).sort_values(ascending=False)

    return {
        "vidyapath_meta_cpl_this_week": round(cpl_now, 2),
        "vidyapath_meta_cpl_last_week": round(cpl_before, 2),
        "vidyapath_meta_cpl_change_pct": pct(cpl_now, cpl_before),
        "smilecraft_avg_position_first_week": round(first_pos, 1),
        "smilecraft_avg_position_latest_week": round(last_pos, 1),
        "ironcore_organic_sessions_this_week": int(organic_now),
        "ironcore_organic_sessions_last_week": int(organic_before),
        "ironcore_organic_change_pct": pct(organic_now, organic_before),
        "top_roas_client_this_week": roas.index[0],
        "top_roas_this_week": round(roas.iloc[0], 2),
        "second_roas_this_week": round(roas.iloc[1], 2),
    }


def main() -> None:
    engine = get_engine()
    print(f"Seeding database: {engine.url}")
    print(f"Date range: {START_DATE} -> {END_DATE} ({N_DAYS} days), seed={SEED}\n")

    data = generate_synthetic_data()
    seed_database(engine, data)

    print("Rows per table:")
    for table, count in table_row_counts(engine).items():
        print(f"  {table:<24} {count:>6,}")

    s = planted_story_metrics(data)
    print("\nPlanted stories (latest week = "
          f"{END_DATE - dt.timedelta(days=6)} -> {END_DATE}):")
    print(f"  1. VidyaPath Meta CPL: Rs {s['vidyapath_meta_cpl_last_week']:,.0f} -> "
          f"Rs {s['vidyapath_meta_cpl_this_week']:,.0f} ({s['vidyapath_meta_cpl_change_pct']:+}%)")
    print(f"  2. SmileCraft avg keyword position: {s['smilecraft_avg_position_first_week']} -> "
          f"{s['smilecraft_avg_position_latest_week']} (lower is better)")
    print(f"  3. IronCore organic sessions: {s['ironcore_organic_sessions_last_week']:,} -> "
          f"{s['ironcore_organic_sessions_this_week']:,} ({s['ironcore_organic_change_pct']:+}%)")
    print(f"  4. Top ROAS this week: {s['top_roas_client_this_week']} "
          f"({s['top_roas_this_week']}x; next best {s['second_roas_this_week']}x)")
    engine.dispose()  # close pooled connections cleanly before exiting
    print("\nDone.")


if __name__ == "__main__":
    main()
