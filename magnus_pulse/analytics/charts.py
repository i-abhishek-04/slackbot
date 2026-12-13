"""Automatic charts for query results.

We look at the *shape* of the result table and pick a chart only when one
actually helps:

    one number / one row            -> no chart (the answer says it)
    a time column + numbers         -> line chart (bars if 6 periods or fewer)
    a name column + numbers         -> horizontal bar chart (a ranking)
    anything else                   -> no chart (the table is enough)

Chart rules we follow (from data-visualisation best practice):
* One measure per chart, never two y-axes. If the table has e.g. spend AND
  leads, we chart only the first measure; the table shows the rest.
  Several measures are drawn together only when they are the same kind of
  thing (google_spend + meta_spend share the word "spend").
* Colours come in a fixed, colour-blind-tested order and follow the series
  name, so "meta_ads" is always the same colour.
* Every chart sits next to its data table, so nothing depends on colour alone.

This module returns Plotly figures and never imports Streamlit.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go

# Colour-blind-checked categorical palette, used in this fixed order.
PALETTE = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]

_TIME_NAMES = {"date", "day", "week", "month", "period", "year", "week_start", "month_start"}
_TIME_VALUES = re.compile(r"^\d{4}-\d{2}(-\d{2})?$|^\d{4}-W\d{1,2}$")
_FULL_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")
MAX_BARS = 25
MAX_SERIES = len(PALETTE)


@dataclass(frozen=True)
class ChartSpec:
    kind: Literal["line", "bar", "hbar"]
    x: str
    y: list[str]
    color: str | None = None  # a column that splits the data into series


def choose_chart(df: pd.DataFrame) -> ChartSpec | None:
    """Decide which chart (if any) fits this result table."""
    if df is None or len(df) < 2:
        return None

    numeric = [c for c in df.columns
               if pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c])
               and not _is_id(c)]
    text = [c for c in df.columns if c not in numeric and not _is_id(c)]
    if not numeric:
        return None

    time_col = next((c for c in df.columns if _is_time(df, c)), None)
    measures = _same_kind_measures(numeric)

    if time_col:
        others = [c for c in text if c != time_col]
        color = others[0] if others and df[others[0]].nunique() <= MAX_SERIES else None
        if others and color is None:
            return None  # too many series to read
        y = measures[:1] if color else measures
        n_periods = df[time_col].nunique()
        return ChartSpec("bar" if n_periods <= 6 else "line", time_col, y, color)

    if text and len(df) <= MAX_BARS:
        label = text[0]
        color = text[1] if len(text) > 1 and df[text[1]].nunique() <= MAX_SERIES else None
        return ChartSpec("hbar", label, measures[:1] if color else measures, color)

    return None


def make_chart(df: pd.DataFrame, title: str | None = None) -> go.Figure | None:
    """Return a Plotly figure for `df`, or None if a chart wouldn't help."""
    spec = choose_chart(df)
    if spec is None:
        return None

    data = df.copy()
    full_dates = spec.kind in ("line", "bar") and _all_match(data[spec.x], _FULL_DATE)
    if full_dates:
        data[spec.x] = pd.to_datetime(data[spec.x])  # real dates -> a proper time axis
    if spec.color:
        data[spec.color] = data[spec.color].astype(str)
    color_map = _color_map(data, spec)

    if spec.kind == "line":
        fig = px.line(data, x=spec.x, y=spec.y if not spec.color else spec.y[0], color=spec.color,
                      markers=len(data) <= 40, color_discrete_map=color_map,
                      color_discrete_sequence=PALETTE)
        fig.update_traces(line_width=2, marker_size=8)
    elif spec.kind == "bar":
        fig = px.bar(data, x=spec.x, y=spec.y if not spec.color else spec.y[0], color=spec.color,
                     barmode="group", color_discrete_map=color_map, color_discrete_sequence=PALETTE)
    else:  # horizontal bar: keep the query's order (rank 1 at the top)
        fig = px.bar(data, y=spec.x, x=spec.y if not spec.color else spec.y[0], color=spec.color,
                     orientation="h", barmode="group", color_discrete_map=color_map,
                     color_discrete_sequence=PALETTE)
        fig.update_yaxes(autorange="reversed")

    if spec.kind in ("line", "bar") and not full_dates:
        # Labels like '2026-09' or '2026-W49': show them exactly as written,
        # otherwise Plotly guesses they are dates and mislabels the axis.
        fig.update_xaxes(type="category")
    _style(fig, spec, title)
    return fig


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _is_id(column: str) -> bool:
    name = column.lower()
    return name == "id" or name.endswith("_id")


def _is_time(df: pd.DataFrame, column: str) -> bool:
    if column.lower() in _TIME_NAMES:
        return True
    if pd.api.types.is_datetime64_any_dtype(df[column]):
        return True
    return _all_match(df[column], _TIME_VALUES)


def _all_match(series: pd.Series, pattern: re.Pattern) -> bool:
    sample = series.dropna().astype(str).head(20)
    return len(sample) > 0 and bool(sample.str.match(pattern).all())


def _same_kind_measures(numeric: list[str]) -> list[str]:
    """All numeric columns if they share a word (google_spend, meta_spend), else just the first."""
    if len(numeric) == 1:
        return numeric
    word_sets = [set(c.lower().split("_")) for c in numeric[:4]]
    shared = set.intersection(*word_sets) - {"total", "avg", "sum"}
    return numeric[:4] if shared else numeric[:1]


def _color_map(data: pd.DataFrame, spec: ChartSpec) -> dict[str, str]:
    """Same name -> same colour, assigned in sorted order (not by rank)."""
    names = sorted(data[spec.color].unique()) if spec.color else spec.y
    return {name: PALETTE[i % len(PALETTE)] for i, name in enumerate(names)}


_ACRONYMS = {"cpl", "cpc", "ctr", "roas", "seo", "aov"}


def _pretty(column: str) -> str:
    """cost_per_lead -> 'Cost per lead'; cpl -> 'CPL'."""
    words = column.split("_")
    text = " ".join(w.upper() if w.lower() in _ACRONYMS else w for w in words)
    return text[0].upper() + text[1:] if text else text


def _style(fig: go.Figure, spec: ChartSpec, title: str | None) -> None:
    measure = spec.y[0] if len(spec.y) == 1 or spec.color else "value"
    value_axis = _pretty(measure)
    fig.update_layout(
        template="plotly_white",
        title=title,
        height=380,
        margin=dict(l=10, r=10, t=40 if title else 10, b=10),
        legend_title_text=_pretty(spec.color) if spec.color else "",
        showlegend=bool(spec.color) or len(spec.y) > 1,  # no legend for a single series
        hovermode="x unified" if spec.kind == "line" else "closest",
        bargap=0.45 if spec.kind == "hbar" else 0.3,
        bargroupgap=0.06,  # small gap between neighbouring bars
        font=dict(size=13),
    )
    # Rankings: position 1 is best, so put it at the top.
    lower_is_better = any(w in measure.lower() for w in ("position", "rank"))
    if spec.kind == "hbar":
        fig.update_xaxes(title=value_axis, gridcolor="#eeeeee")
        fig.update_yaxes(title=None)
    else:
        fig.update_xaxes(title=_pretty(spec.x))
        if lower_is_better:
            fig.update_yaxes(title=f"{value_axis} (1 = top)", gridcolor="#eeeeee", autorange="reversed")
        else:
            fig.update_yaxes(title=value_axis, gridcolor="#eeeeee", rangemode="tozero")
    fig.update_traces(marker_line_width=0, selector=dict(type="bar"))
