"""What the LLM is allowed to see and query, generated from models.py.

Two outputs, both built from the same table definitions so they can never
disagree:

* `allowed_columns()`  -> used by the SQL guard (which tables/columns are OK)
* `schema_for_llm()`   -> the text description sent to the LLM in its prompt

`audit_log` is deliberately left out: it is internal, so the LLM never sees
it and the guard rejects any query that touches it.
"""

from __future__ import annotations

from magnus_pulse.data.models import Base

ANALYTICS_TABLES = (
    "clients",
    "campaigns",
    "ad_metrics_daily",
    "seo_keywords",
    "website_traffic_daily",
)


def allowed_columns() -> dict[str, set[str]]:
    """{table_name: {column names}} for every table the LLM may query."""
    tables = Base.metadata.tables
    return {name: {col.name for col in tables[name].columns} for name in ANALYTICS_TABLES}


def schema_for_llm() -> str:
    """A compact, human-readable description of the analytics tables."""
    lines: list[str] = []
    for name in ANALYTICS_TABLES:
        table = Base.metadata.tables[name]
        lines.append(f"TABLE {name}: {table.comment}")
        for col in table.columns:
            fk = next(iter(col.foreign_keys), None)
            link = f" (links to {fk.target_fullname})" if fk else ""
            note = f": {col.comment}" if col.comment else ""
            lines.append(f"  - {col.name} {col.type}{link}{note}")
        lines.append("")
    return "\n".join(lines).strip()
