"""Database tables, defined once as Python classes (SQLAlchemy ORM).

Each class below becomes one table. SQLAlchemy turns these classes into
the right `CREATE TABLE` SQL for whichever database we use (SQLite now,
PostgreSQL later), so we never hand-write database-specific SQL here.

Every table and column carries a plain-English `comment`. In Step 2 we
read these comments to build the schema description we send to the LLM,
so the LLM knows, for example, that `spend` is in Indian rupees.
"""

from __future__ import annotations

# Imported as `dt` because several tables have a column literally named
# `date`; writing `dt.date` for the type avoids a name clash with it.
import datetime as dt

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Allowed values, kept here so the importer, forms and tests can reuse them.
PLATFORMS = ("google_ads", "meta_ads")
OBJECTIVES = ("leads", "sales")
CAMPAIGN_STATUSES = ("active", "paused", "ended")
BUSINESS_GOALS = ("leads", "sales")
TRAFFIC_SOURCES = ("organic", "paid", "social", "direct", "referral")


def _in(column: str, values: tuple[str, ...]) -> str:
    """Build a SQL CHECK expression like: platform IN ('google_ads', 'meta_ads')."""
    quoted = ", ".join(f"'{v}'" for v in values)
    return f"{column} IN ({quoted})"


class Base(DeclarativeBase):
    """Parent class for all tables. SQLAlchemy collects them in Base.metadata."""


class Client(Base):
    __tablename__ = "clients"
    __table_args__ = (
        CheckConstraint(_in("business_goal", BUSINESS_GOALS), name="ck_clients_goal"),
        {"comment": "Businesses the agency runs marketing for. One row per client."},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(
        String(120), unique=True, comment="Client business name, e.g. 'SmileCraft Dental'"
    )
    industry: Mapped[str] = mapped_column(
        String(60), comment="Industry, e.g. 'D2C Skincare', 'Dental Clinics', 'Real Estate'"
    )
    city: Mapped[str] = mapped_column(String(60), comment="Head-office city in India")
    business_goal: Mapped[str] = mapped_column(
        String(10),
        comment="'leads' = success measured in leads/CPL; 'sales' = measured in revenue/ROAS",
    )
    monthly_budget: Mapped[float] = mapped_column(
        Float, comment="Agreed monthly ad budget in Indian rupees (INR)"
    )
    account_manager: Mapped[str] = mapped_column(
        String(80), comment="Agency team member who manages this client"
    )
    onboarded_on: Mapped[dt.date] = mapped_column(Date, comment="Date the client joined the agency")
    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, comment="True if the agency still works with this client"
    )


class Campaign(Base):
    __tablename__ = "campaigns"
    __table_args__ = (
        CheckConstraint(_in("platform", PLATFORMS), name="ck_campaigns_platform"),
        CheckConstraint(_in("objective", OBJECTIVES), name="ck_campaigns_objective"),
        CheckConstraint(_in("status", CAMPAIGN_STATUSES), name="ck_campaigns_status"),
        {"comment": "Ad campaigns on Google Ads or Meta Ads. Each belongs to one client."},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    client_id: Mapped[int] = mapped_column(
        ForeignKey("clients.id"), index=True, comment="The client this campaign belongs to (clients.id)"
    )
    name: Mapped[str] = mapped_column(String(160), comment="Campaign name as shown in the ad platform")
    platform: Mapped[str] = mapped_column(
        String(20), comment="Ad platform: 'google_ads' or 'meta_ads' (Meta = Facebook + Instagram)"
    )
    objective: Mapped[str] = mapped_column(
        String(10), comment="'leads' (form fills, calls) or 'sales' (online purchases/orders)"
    )
    status: Mapped[str] = mapped_column(
        String(10), comment="'active', 'paused' or 'ended' as of the latest data date"
    )
    start_date: Mapped[dt.date] = mapped_column(Date, comment="First day the campaign ran")
    end_date: Mapped[dt.date | None] = mapped_column(
        Date, nullable=True, comment="Last day the campaign ran; NULL if still running or only paused"
    )
    daily_budget: Mapped[float] = mapped_column(Float, comment="Planned daily budget in INR")


class AdMetricDaily(Base):
    __tablename__ = "ad_metrics_daily"
    __table_args__ = (
        UniqueConstraint("campaign_id", "date", name="uq_ad_metrics_campaign_date"),
        Index("ix_ad_metrics_date", "date"),
        {
            "comment": (
                "Daily performance of each campaign. One row per campaign per day. "
                "Join to campaigns (campaign_id) for platform/client. "
                "Cost per lead (CPL) = SUM(spend)/SUM(leads); "
                "ROAS = SUM(revenue)/SUM(spend); CTR = SUM(clicks)/SUM(impressions)."
            )
        },
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(
        ForeignKey("campaigns.id"), comment="The campaign these numbers belong to (campaigns.id)"
    )
    date: Mapped[dt.date] = mapped_column(Date, comment="Calendar day of the numbers (YYYY-MM-DD)")
    impressions: Mapped[int] = mapped_column(Integer, comment="Times the ad was shown")
    clicks: Mapped[int] = mapped_column(Integer, comment="Clicks on the ad")
    spend: Mapped[float] = mapped_column(Float, comment="Money spent that day in INR")
    leads: Mapped[int] = mapped_column(
        Integer, comment="Lead form submissions / calls. 0 for sales campaigns"
    )
    conversions: Mapped[int] = mapped_column(
        Integer,
        comment=(
            "For sales campaigns: number of orders. For lead campaigns: leads that "
            "became qualified (e.g. appointment booked, demo attended)"
        ),
    )
    revenue: Mapped[float] = mapped_column(
        Float, comment="Order revenue in INR attributed to the ads. 0 for lead campaigns"
    )


class SeoKeyword(Base):
    __tablename__ = "seo_keywords"
    __table_args__ = (
        UniqueConstraint("client_id", "keyword", "date", name="uq_seo_client_keyword_date"),
        {
            "comment": (
                "Weekly Google ranking snapshot for each tracked SEO keyword. "
                "One row per client per keyword per week (taken on Sundays). "
                "Lower position is better (1 = top result)."
            )
        },
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    client_id: Mapped[int] = mapped_column(
        ForeignKey("clients.id"), index=True, comment="The client tracking this keyword (clients.id)"
    )
    keyword: Mapped[str] = mapped_column(String(160), comment="Search phrase, e.g. 'dentist near me'")
    is_near_me: Mapped[bool] = mapped_column(
        Boolean, comment="True for local 'near me' searches (local SEO)"
    )
    search_volume: Mapped[int] = mapped_column(
        Integer, comment="Estimated monthly Google searches for this keyword in the client's target area"
    )
    date: Mapped[dt.date] = mapped_column(Date, comment="Date the ranking was checked (weekly, Sundays)")
    position: Mapped[int] = mapped_column(
        Integer, comment="Google ranking position, 1-100. Lower is better"
    )


class WebsiteTrafficDaily(Base):
    __tablename__ = "website_traffic_daily"
    __table_args__ = (
        CheckConstraint(_in("source", TRAFFIC_SOURCES), name="ck_traffic_source"),
        UniqueConstraint("client_id", "date", "source", name="uq_traffic_client_date_source"),
        Index("ix_traffic_date", "date"),
        {
            "comment": (
                "Daily website visits for each client, split by traffic source "
                "(like Google Analytics). One row per client per day per source."
            )
        },
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    client_id: Mapped[int] = mapped_column(
        ForeignKey("clients.id"), comment="The client's website (clients.id)"
    )
    date: Mapped[dt.date] = mapped_column(Date, comment="Calendar day (YYYY-MM-DD)")
    source: Mapped[str] = mapped_column(
        String(20),
        comment="'organic' (SEO / Google search), 'paid' (ads), 'social', 'direct' or 'referral'",
    )
    sessions: Mapped[int] = mapped_column(Integer, comment="Website visits")
    conversions: Mapped[int] = mapped_column(
        Integer, comment="Goal completions on the website (orders, forms, calls)"
    )


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        {"comment": "Internal log of every question asked in the app. Not for analytics questions."},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    question: Mapped[str] = mapped_column(Text)
    generated_sql: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), comment="'ok', 'rejected' or 'error'")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    row_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
