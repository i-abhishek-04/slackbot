"""Monthly client report: the Excel file, and understanding "November report for SmileCraft".

The Excel workbook is built with openpyxl and follows spreadsheet good practice:
* Raw numbers (impressions, spend, leads...) are values from the database.
* Every derived number (CTR, CPL, ROAS, totals, % change) is a live Excel
  FORMULA, so the client can see how it was calculated and it stays correct
  if anyone edits a value.
* The Summary sheet links to the Campaigns sheet totals, so the sheets can
  never disagree.
* Arial font, ₹ with Indian digit grouping (₹6,32,810), charts embedded.

Sheets: Summary (KPIs, highlights, charts) · Campaigns · Daily · SEO · Website traffic
"""

from __future__ import annotations

import calendar
import datetime as dt
import difflib
import io
import re
from dataclasses import dataclass, field

import pandas as pd
from openpyxl import Workbook
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from magnus_pulse.analytics.kpis import ClientReport

# --- Styles ---------------------------------------------------------------------------
FONT = "Arial"
BRAND = "257DE0"
# ₹ with Indian grouping: 1,23,45,678 (crore) / 6,32,810 (lakh) / 9,999
INR = '[>=10000000]"₹"##\\,##\\,##\\,##0;[>=100000]"₹"##\\,##\\,##0;"₹"#,##0'
INR_2DP = '"₹"#,##0.00'
COUNT = '[>=10000000]##\\,##\\,##\\,##0;[>=100000]##\\,##\\,##0;#,##0'
PCT = "0.0%"
MULTIPLE = '0.00"x"'
DATE = "dd-mmm-yyyy"
SUMMARY_HEADER_ROW = 8  # KPI table header on the Summary sheet; KPIs start on the next row

_THIN = Side(style="thin", color="D9D9D9")


def _font(**kw) -> Font:
    return Font(name=FONT, **kw)


def _header(ws: Worksheet, row: int, labels: list[str]) -> None:
    for col, label in enumerate(labels, start=1):
        cell = ws.cell(row=row, column=col, value=label)
        cell.font = _font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=BRAND)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _cell(ws: Worksheet, row: int, col: int, value, fmt: str | None = None, **font) -> None:
    cell = ws.cell(row=row, column=col, value=value)
    cell.font = _font(**font)
    cell.border = Border(bottom=_THIN)
    if fmt:
        cell.number_format = fmt


def _widths(ws: Worksheet, widths: list[int]) -> None:
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w


def _plain(text: str) -> str:
    return text.replace("**", "")


# --- Workbook -------------------------------------------------------------------------
def build_excel(report: ClientReport) -> bytes:
    """Return the report as .xlsx bytes (ready for a download button)."""
    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"
    camp_ws, total_row, camp_cols = _campaigns_sheet(wb, report)
    daily_ws = _daily_sheet(wb, report)
    _seo_sheet(wb, report)
    _traffic_sheet(wb, report)
    _summary_sheet(summary, report, total_row, camp_cols)
    _charts(summary, camp_ws, daily_ws, report, total_row, camp_cols)

    wb.calculation.fullCalcOnLoad = True  # Excel recalculates every formula when opened
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def excel_filename(report: ClientReport) -> str:
    safe = re.sub(r"[^A-Za-z0-9 ._-]", "", report.client["name"]).strip().replace(" ", "_")
    return f"{safe}_{report.period.start:%Y-%m}_report.xlsx"


def _campaign_columns(leads_client: bool) -> list[tuple[str, str, str | None, str]]:
    """(header, data key, formula template or None, number format).
    Formula templates use {col_name} placeholders filled with column letters."""
    cols = [
        ("Campaign", "campaign", None, "@"),
        ("Platform", "platform", None, "@"),
        ("Status", "status", None, "@"),
        ("Impressions", "impressions", None, COUNT),
        ("Clicks", "clicks", None, COUNT),
        ("Spend (₹)", "spend", None, INR),
    ]
    if leads_client:
        cols += [("Leads", "leads", None, COUNT), ("Qualified leads", "conversions", None, COUNT)]
    else:
        cols += [("Orders", "conversions", None, COUNT), ("Revenue (₹)", "revenue", None, INR)]
    cols += [
        ("CTR", "ctr", "=IFERROR({clicks}{r}/{impressions}{r},\"\")", PCT),
        ("CPC (₹)", "cpc", "=IFERROR({spend}{r}/{clicks}{r},\"\")", INR_2DP),
    ]
    if leads_client:
        cols += [("CPL (₹)", "cpl", "=IFERROR({spend}{r}/{leads}{r},\"\")", INR_2DP)]
    else:
        cols += [("ROAS", "roas", "=IFERROR({revenue}{r}/{spend}{r},\"\")", MULTIPLE)]
    return cols


def _campaigns_sheet(wb: Workbook, report: ClientReport):
    ws = wb.create_sheet("Campaigns")
    cols = _campaign_columns(report.is_leads_client)
    letters = {key: get_column_letter(i) for i, (_, key, _, _) in enumerate(cols, start=1)}
    _header(ws, 1, [c[0] for c in cols])

    data = report.campaigns
    first, last = 2, 1 + len(data)
    for r, row in enumerate(data.itertuples(index=False), start=first):
        values = row._asdict()
        for c, (_, key, formula, fmt) in enumerate(cols, start=1):
            if formula:
                _cell(ws, r, c, formula.format(r=r, **letters), fmt)
            else:
                value = values[key]
                if key == "platform":
                    value = {"google_ads": "Google Ads", "meta_ads": "Meta Ads"}.get(value, value)
                _cell(ws, r, c, float(value) if fmt in (COUNT, INR) else value, fmt)

    total = last + 1
    _cell(ws, total, 1, "Total", bold=True)
    for c, (_, key, formula, fmt) in enumerate(cols, start=1):
        letter = get_column_letter(c)
        if formula:
            _cell(ws, total, c, formula.format(r=total, **letters), fmt, bold=True)
        elif fmt in (COUNT, INR):
            _cell(ws, total, c, f"=SUM({letter}{first}:{letter}{last})", fmt, bold=True)
    ws.freeze_panes = "B2"
    _widths(ws, [44, 12, 10] + [14] * (len(cols) - 3))
    return ws, total, letters


def _daily_sheet(wb: Workbook, report: ClientReport) -> Worksheet:
    ws = wb.create_sheet("Daily")
    result_label = "Leads" if report.is_leads_client else "Revenue (₹)"
    result_key = "leads" if report.is_leads_client else "revenue"
    _header(ws, 1, ["Date", "Spend (₹)", result_label])
    for r, row in enumerate(report.daily.itertuples(index=False), start=2):
        _cell(ws, r, 1, row.date, DATE)
        _cell(ws, r, 2, float(row.spend), INR)
        _cell(ws, r, 3, float(getattr(row, result_key)), COUNT if report.is_leads_client else INR)
    ws.freeze_panes = "A2"
    _widths(ws, [14, 14, 14])
    return ws


def _seo_sheet(wb: Workbook, report: ClientReport) -> None:
    ws = wb.create_sheet("SEO")
    _header(ws, 1, ["Keyword", "Near me", "Monthly searches", "Position at start",
                    "Position at end", "Places gained"])
    for r, row in enumerate(report.seo.itertuples(index=False), start=2):
        _cell(ws, r, 1, row.keyword)
        _cell(ws, r, 2, "Yes" if row.near_me else "No")
        _cell(ws, r, 3, int(row.search_volume), COUNT)
        _cell(ws, r, 4, None if pd.isna(row.start_position) else int(row.start_position), "0")
        _cell(ws, r, 5, int(row.end_position), "0")
        _cell(ws, r, 6, f'=IFERROR(D{r}-E{r},"")', '+0;-0;0')
    note_row = len(report.seo) + 3
    _cell(ws, note_row, 1, "Google position: 1 = top result. Places gained = start - end "
                           "(positive means the keyword moved up).", italic=True, color="666666")
    _widths(ws, [42, 10, 16, 16, 16, 14])


def _traffic_sheet(wb: Workbook, report: ClientReport) -> None:
    ws = wb.create_sheet("Website traffic")
    _header(ws, 1, ["Source", "Sessions", "Conversions", "Conversion rate",
                    f"Sessions ({report.period.prev_label})", "Change"])
    t = report.traffic
    for r, row in enumerate(t.itertuples(index=False), start=2):
        _cell(ws, r, 1, str(row.source).capitalize())
        _cell(ws, r, 2, int(row.sessions), COUNT)
        _cell(ws, r, 3, int(row.conversions), COUNT)
        _cell(ws, r, 4, f'=IFERROR(C{r}/B{r},"")', PCT)
        _cell(ws, r, 5, int(row.previous_sessions), COUNT)
        _cell(ws, r, 6, f'=IFERROR((B{r}-E{r})/E{r},"")', PCT)
    total = len(t) + 2
    _cell(ws, total, 1, "Total", bold=True)
    for c, fmt in ((2, COUNT), (3, COUNT), (5, COUNT)):
        letter = get_column_letter(c)
        _cell(ws, total, c, f"=SUM({letter}2:{letter}{total - 1})", fmt, bold=True)
    _cell(ws, total, 4, f'=IFERROR(C{total}/B{total},"")', PCT, bold=True)
    _cell(ws, total, 6, f'=IFERROR((B{total}-E{total})/E{total},"")', PCT, bold=True)
    _widths(ws, [14, 12, 13, 15, 26, 10])


def _summary_sheet(ws: Worksheet, report: ClientReport, total_row: int, cc: dict[str, str]) -> None:
    c, p = report.client, report.period
    ws["A1"] = "Monthly Marketing Report"
    ws["A1"].font = _font(bold=True, size=16, color=BRAND)
    ws["A2"] = c["name"]
    ws["A2"].font = _font(bold=True, size=13)
    ws["A3"] = f"{c['industry']} · {c['city']} · Account manager: {c['account_manager']}"
    ws["A4"] = f"Period: {p.label}, compared with {p.prev_label}"
    ws["A5"] = f"Source: Magnus Pulse database (synthetic demo data), generated {dt.date.today():%d %b %Y}."
    ws["A6"] = "Green values link to the Campaigns sheet totals; previous-period values come from the database."
    for ref in ("A3", "A4"):
        ws[ref].font = _font()
    for ref in ("A5", "A6"):
        ws[ref].font = _font(italic=True, size=9, color="666666")

    _header(ws, SUMMARY_HEADER_ROW, ["Metric", "This period", "Previous period", "Change"])
    tot = lambda key: f"=Campaigns!{cc[key]}{total_row}"  # noqa: E731  (link to Campaigns totals)
    prev = report.prev_totals
    has_prev = prev["spend"] > 0
    rows: dict[str, int] = {}

    def add(label: str, this_value, prev_value, fmt: str) -> None:
        r = SUMMARY_HEADER_ROW + 1 + len(rows)
        rows[label] = r
        _cell(ws, r, 1, label, bold=True)
        _cell(ws, r, 2, this_value, fmt, color="008000" if str(this_value).startswith("=Campaigns") else None)
        _cell(ws, r, 3, prev_value if has_prev else None, fmt)
        _cell(ws, r, 4, f'=IFERROR((B{r}-C{r})/C{r},"")', PCT)

    def ratio(a: str, b: str, col: str) -> str:
        return f'=IFERROR({col}{rows[a]}/{col}{rows[b]},"")'

    add("Impressions", tot("impressions"), prev["impressions"], COUNT)
    add("Clicks", tot("clicks"), prev["clicks"], COUNT)
    add("CTR", ratio("Clicks", "Impressions", "B"), ratio("Clicks", "Impressions", "C"), PCT)
    add("Ad spend", tot("spend"), prev["spend"], INR)
    add("CPC", ratio("Ad spend", "Clicks", "B"), ratio("Ad spend", "Clicks", "C"), INR_2DP)
    if report.is_leads_client:
        add("Leads", tot("leads"), prev["leads"], COUNT)
        add("Cost per lead (CPL)", ratio("Ad spend", "Leads", "B"), ratio("Ad spend", "Leads", "C"), INR_2DP)
        add("Qualified leads", tot("conversions"), prev["conversions"], COUNT)
        add("Lead-to-qualified rate", ratio("Qualified leads", "Leads", "B"),
            ratio("Qualified leads", "Leads", "C"), PCT)
    else:
        add("Orders", tot("conversions"), prev["conversions"], COUNT)
        add("Revenue", tot("revenue"), prev["revenue"], INR)
        add("ROAS", ratio("Revenue", "Ad spend", "B"), ratio("Revenue", "Ad spend", "C"), MULTIPLE)
        add("Average order value", ratio("Revenue", "Orders", "B"), ratio("Revenue", "Orders", "C"), INR_2DP)
        add("Conversion rate", ratio("Orders", "Clicks", "B"), ratio("Orders", "Clicks", "C"), PCT)

    r = SUMMARY_HEADER_ROW + 1 + len(rows) + 1
    ws.cell(row=r, column=1, value="Highlights").font = _font(bold=True, size=12)
    for i, text in enumerate(report.highlights, start=1):
        ws.cell(row=r + i, column=1, value=f"• {_plain(text)}").font = _font()
    r += len(report.highlights) + 2
    ws.cell(row=r, column=1, value="Definitions").font = _font(bold=True)
    ws.cell(row=r + 1, column=1, value="CTR = clicks ÷ impressions · CPC = spend ÷ clicks · "
                                       "CPL = spend ÷ leads · ROAS = revenue ÷ ad spend").font = _font(size=9)
    _widths(ws, [30, 16, 16, 10])
    ws.sheet_view.showGridLines = False


def _style_chart(chart, title: str, y_format: str) -> None:
    chart.title = title  # the title names the unit, so no axis titles
    chart.y_axis.numFmt = y_format
    chart.roundedCorners = False
    chart.legend = None  # one series per chart: the title names it
    chart.x_axis.delete = False
    chart.y_axis.delete = False
    chart.y_axis.scaling.min = 0  # start at zero, so small changes don't look dramatic
    chart.height, chart.width = 7.5, 16
    if chart.title is not None:
        chart.title.overlay = False


def _charts(summary: Worksheet, camp_ws: Worksheet, daily_ws: Worksheet, report: ClientReport,
            total_row: int, cc: dict[str, str]) -> None:
    n = len(report.daily)
    if n:
        dates = Reference(daily_ws, min_col=1, min_row=2, max_row=n + 1)
        spend = LineChart()
        spend.add_data(Reference(daily_ws, min_col=2, min_row=1, max_row=n + 1), titles_from_data=True)
        spend.set_categories(dates)
        _style_chart(spend, "Daily ad spend (₹)", '#,##0')
        spend.x_axis.number_format = "dd-mmm"
        spend.series[0].graphicalProperties.line.solidFill = BRAND
        spend.series[0].graphicalProperties.line.width = 22000  # ~2px
        spend.series[0].smooth = False  # straight lines: smoothing would invent values between days
        summary.add_chart(spend, "F8")

        result = LineChart()
        result.add_data(Reference(daily_ws, min_col=3, min_row=1, max_row=n + 1), titles_from_data=True)
        result.set_categories(dates)
        label = "Daily leads" if report.is_leads_client else "Daily revenue (₹)"
        _style_chart(result, label, '#,##0')
        result.x_axis.number_format = "dd-mmm"
        result.series[0].graphicalProperties.line.solidFill = "F47230"
        result.series[0].graphicalProperties.line.width = 22000
        result.series[0].smooth = False
        summary.add_chart(result, "F24")

    if total_row > 2:  # bar chart of the key efficiency metric per campaign, on the Campaigns sheet
        key = "cpl" if report.is_leads_client else "roas"
        col = list(cc).index(key) + 1
        bars = BarChart()
        bars.type = "bar"
        bars.add_data(Reference(camp_ws, min_col=col, min_row=1, max_row=total_row - 1), titles_from_data=True)
        bars.set_categories(Reference(camp_ws, min_col=1, min_row=2, max_row=total_row - 1))
        title = "Cost per lead by campaign (₹)" if key == "cpl" else "ROAS by campaign"
        _style_chart(bars, title, '#,##0' if key == "cpl" else '0.0')
        bars.series[0].graphicalProperties.solidFill = BRAND
        bars.gapWidth = 80
        bars.x_axis.scaling.orientation = "maxMin"  # same top-to-bottom order as the table
        bars.y_axis.crosses = "max"  # ...and keep the value axis at the bottom
        camp_ws.add_chart(bars, f"A{total_row + 3}")


# --- "November report for SmileCraft" ----------------------------------------------------
_MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
_MONTHS |= {name.lower(): i for i, name in enumerate(calendar.month_abbr) if name}
_MONTHS["sept"] = 9
_GENERIC = {"report", "for", "the", "of", "and", "month", "monthly", "client", "please", "make",
            "create", "generate", "show", "me", "a", "an", "in", "co"}


@dataclass
class ReportRequest:
    client: str | None = None
    year: int | None = None
    month: int | None = None
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.client is not None and self.month is not None


def parse_report_request(text: str, clients: list[str], months: list[tuple[int, int]]) -> ReportRequest:
    """Understand requests like 'November report for SmileCraft' or 'aranya last month'.

    Simple rules and fuzzy matching, no LLM: it is instant, free and predictable.
    `months` are the (year, month) pairs that have data, newest first.
    """
    words = re.findall(r"[a-z0-9]+", text.lower())
    req = ReportRequest()

    # Month
    lowered = " ".join(words)
    year_words = [int(w) for w in words if re.fullmatch(r"20\d\d", w)]
    if "last month" in lowered or "previous month" in lowered:
        req.year, req.month = months[1] if len(months) > 1 else months[0]
    elif "this month" in lowered or "month to date" in lowered:
        req.year, req.month = months[0]
    else:
        month = next((_MONTHS[w] for w in words if w in _MONTHS), None)
        if month is not None:
            match = [(y, m) for (y, m) in months if m == month and (not year_words or y == year_words[0])]
            if match:
                req.year, req.month = match[0]
            else:
                req.problems.append(f"There is no data for {calendar.month_name[month]}"
                                    f"{' ' + str(year_words[0]) if year_words else ''}.")
        else:
            req.problems.append("Which month? e.g. “November” or “last month”.")

    # Client: score each client by how many of its name words appear (allowing typos)
    candidates = [w for w in words if w not in _GENERIC and w not in _MONTHS and len(w) >= 4
                  and not w.isdigit()]
    candidates += [a + b for a, b in zip(words, words[1:])]  # "vidya path" -> "vidyapath"
    scores = {}
    for name in clients:
        name_words = [w for w in re.findall(r"[a-z0-9]+", name.lower()) if len(w) >= 4]
        scores[name] = sum(1 for nw in name_words
                           if difflib.get_close_matches(nw, candidates, n=1, cutoff=0.8))
    best = max(scores.values(), default=0)
    winners = [n for n, s in scores.items() if s == best]
    if best > 0 and len(winners) == 1:
        req.client = winners[0]
    elif best > 0:
        req.problems.append(f"That could be {' or '.join(winners)}. Please be more specific.")
    else:
        req.problems.append("Which client? Use a name from the list, e.g. “SmileCraft”.")
    return req
