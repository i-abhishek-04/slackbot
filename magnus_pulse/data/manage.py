"""Small write operations for the Data page: add a client, update a campaign, read the audit log.

Each function checks its inputs and raises ValueError with a message that is
safe to show to the user, so the page can simply display it.
"""

from __future__ import annotations

import datetime as dt

import pandas as pd
from sqlalchemy import Engine, func, insert, select, update

from magnus_pulse.data.models import (
    BUSINESS_GOALS,
    CAMPAIGN_STATUSES,
    AdMetricDaily,
    AuditLog,
    Campaign,
    Client,
)


def add_client(engine: Engine, name: str, industry: str, city: str, business_goal: str,
               monthly_budget: float, account_manager: str,
               onboarded_on: dt.date | None = None) -> int:
    """Create a client and return its id."""
    name = (name or "").strip()
    problems = []
    if not name:
        problems.append("Client name is required.")
    if business_goal not in BUSINESS_GOALS:
        problems.append("Goal must be 'leads' or 'sales'.")
    if monthly_budget is None or monthly_budget < 0:
        problems.append("Monthly budget can't be negative.")
    for label, value in (("Industry", industry), ("City", city), ("Account manager", account_manager)):
        if not (value or "").strip():
            problems.append(f"{label} is required.")
    if problems:
        raise ValueError(" ".join(problems))

    with engine.begin() as conn:
        exists = conn.execute(select(Client.id).where(func.lower(Client.name) == name.lower())).scalar()
        if exists:
            raise ValueError(f"A client called '{name}' already exists.")
        return conn.execute(insert(Client).values(
            name=name, industry=industry.strip(), city=city.strip(), business_goal=business_goal,
            monthly_budget=float(monthly_budget), account_manager=account_manager.strip(),
            onboarded_on=onboarded_on or dt.date.today(), is_active=True,
        )).inserted_primary_key[0]


def client_campaigns(engine: Engine, client_name: str) -> pd.DataFrame:
    """The client's campaigns with their current settings."""
    query = (select(Campaign.id, Campaign.name, Campaign.platform, Campaign.status,
                    Campaign.daily_budget, Campaign.start_date, Campaign.end_date)
             .join(Client, Client.id == Campaign.client_id)
             .where(Client.name == client_name).order_by(Campaign.name))
    with engine.connect() as conn:
        result = conn.execute(query)
        return pd.DataFrame(result.fetchall(), columns=list(result.keys()))


def update_campaign(engine: Engine, campaign_id: int, status: str, daily_budget: float) -> str:
    """Change a campaign's status and daily budget. Returns a confirmation message."""
    if status not in CAMPAIGN_STATUSES:
        raise ValueError(f"Status must be one of: {', '.join(CAMPAIGN_STATUSES)}.")
    if daily_budget is None or daily_budget < 0:
        raise ValueError("Daily budget can't be negative.")

    with engine.begin() as conn:
        campaign = conn.execute(select(Campaign.name, Campaign.status).where(Campaign.id == campaign_id)).one_or_none()
        if campaign is None:
            raise ValueError("That campaign no longer exists.")
        end_date = None
        if status == "ended":  # the campaign ended on its last day with data (or today)
            end_date = conn.execute(select(func.max(AdMetricDaily.date))
                                    .where(AdMetricDaily.campaign_id == campaign_id)).scalar() or dt.date.today()
        conn.execute(update(Campaign).where(Campaign.id == campaign_id)
                     .values(status=status, daily_budget=float(daily_budget), end_date=end_date))
    return f"Updated '{campaign.name}': status {campaign.status} → {status}, daily budget ₹{daily_budget:,.0f}."


def recent_audit_log(engine: Engine, limit: int = 50) -> pd.DataFrame:
    """The latest questions asked in the app, newest first."""
    query = (select(AuditLog.created_at, AuditLog.session_id, AuditLog.question, AuditLog.status,
                    AuditLog.row_count, AuditLog.duration_ms, AuditLog.error_message, AuditLog.generated_sql)
             .order_by(AuditLog.id.desc()).limit(limit))
    with engine.connect() as conn:
        result = conn.execute(query)
        return pd.DataFrame(result.fetchall(), columns=list(result.keys()))
