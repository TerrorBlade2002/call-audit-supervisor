"""Exports of stored audits: the scorecard workbook (Excel) and the objection log (CSV).

The workbook is built for the people who work out incentives and coaching plans, so it holds
results only: one row per recording, one group of columns per scorecard item (outcome, points
awarded, severity). The AI's reasons and evidence are deliberately left out; they live one
click away in the dashboard and would only bury the numbers here.
"""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.api import csv_safe

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

OUTCOME_LABEL = {
    "YES": "Yes",
    "NO": "No",
    "PARTIAL": "Partial",
    "NA": "N/A",
    "NON_AUDITABLE": "Non-auditable",
}
# (fill, font) per outcome: the same meaning as the colours on screen.
_OUTCOME_STYLE = {
    "YES": ("C6EFCE", "006100"),
    "NO": ("FFC7CE", "9C0006"),
    "PARTIAL": ("FFEB9C", "7F6000"),
    "NA": ("EDEDED", "595959"),
    "NON_AUDITABLE": ("EDEDED", "595959"),
}
_GOOD = ("C6EFCE", "006100")
_BAD = ("FFC7CE", "9C0006")
_MUTED = ("EDEDED", "595959")
_BRAND = "8C3A55"
_GROUP_TINTS = ("F6E9EE", "EEF2F7")  # alternate per item so the 3-column groups read apart

_THIN = Side(style="thin", color="D9D9D9")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_WRAP_CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
_CENTER = Alignment(horizontal="center", vertical="center")
_LEFT = Alignment(horizontal="left", vertical="center")

FIXED_HEADERS = (
    ("Recording", 46),
    ("Uploaded (UTC)", 17),
    ("Agent / folder", 22),
    ("Call type", 16),
    ("Duration", 10),
    ("Score %", 10),
    ("Result", 16),
    ("HRD failed (x/y)", 12),
)


def _fill(hex_colour: str) -> PatternFill:
    return PatternFill(start_color=hex_colour, end_color=hex_colour, fill_type="solid")


def _put(ws: Any, row: int, col: int, value: Any, **style: Any) -> Any:
    """Write one cell. Text is always stored as text, never as a formula: recording names
    and item wording are user input and a leading "=" must not be executed by Excel."""
    cell = ws.cell(row=row, column=col)
    cell.value = value
    if isinstance(value, str):
        cell.data_type = "s"
    for key, val in style.items():
        setattr(cell, key, val)
    return cell


def _tone(cell: Any, colours: tuple[str, str], *, bold: bool = False) -> None:
    cell.fill = _fill(colours[0])
    cell.font = Font(color=colours[1], bold=bold)


def _duration(sec: int | None) -> str:
    if sec is None:
        return ""
    return f"{sec // 60}:{sec % 60:02d}"


def _result(detail: dict[str, Any]) -> str:
    if detail["passed"] is None:
        return "Not scored"
    return "Met pass mark" if detail["passed"] else "Below pass mark"


def _key(text: str) -> str:
    return " ".join(text.split()).casefold()


def _item_columns(details: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One column group per scorecard item, in scorecard order.

    Keyed by wording, so a call scored on an older version of the scorecard still lands in
    the same column. The most recently audited call decides the order; items that only exist
    on older versions follow at the end.
    """
    columns: dict[str, dict[str, Any]] = {}
    for detail in sorted(details, key=lambda d: d["audited_at"], reverse=True):
        for item in detail["items"]:
            key = _key(item["text"])
            if key not in columns:
                columns[key] = {
                    "key": key,
                    "text": item["text"],
                    "weight": item["weight"],
                    "severity": item["severity"],
                    "scoring": item["scoring"],
                    "auditable": item["auditable"],
                    "scored": item.get("scored", True),
                    "yes": 0,
                    "partial": 0,
                    "no": 0,
                    "na": 0,
                }
    for detail in details:
        for item in detail["items"]:
            column = columns[_key(item["text"])]
            outcome = item["outcome"]
            if outcome == "YES":
                column["yes"] += 1
            elif outcome == "PARTIAL":
                column["partial"] += 1
            elif outcome == "NO":
                column["no"] += 1
            else:
                column["na"] += 1
    return list(columns.values())


def _severity_label(item: dict[str, Any]) -> str:
    if not item["auditable"]:
        return f"{item['severity']} (not auditable)"
    if not item.get("scored", True):
        return f"{item['severity']} (monitor only)"
    return str(item["severity"])


def _scorecard_sheet(ws: Any, details: list[dict[str, Any]], columns: list[dict[str, Any]]) -> None:
    head_font = Font(color="FFFFFF", bold=True)
    for index, (label, width) in enumerate(FIXED_HEADERS, start=1):
        ws.merge_cells(start_row=1, start_column=index, end_row=2, end_column=index)
        _put(ws, 1, index, label, font=head_font, fill=_fill(_BRAND), alignment=_WRAP_CENTER,
             border=_BORDER)
        ws.cell(row=2, column=index).border = _BORDER
        ws.column_dimensions[get_column_letter(index)].width = width

    first_item_col = len(FIXED_HEADERS) + 1
    position: dict[str, int] = {}
    for number, column in enumerate(columns, start=1):
        start = first_item_col + (number - 1) * 3
        position[column["key"]] = start
        tint = _fill(_GROUP_TINTS[number % 2])
        ws.merge_cells(start_row=1, start_column=start, end_row=1, end_column=start + 2)
        _put(ws, 1, start, f"Q{number}. {column['text']}", font=Font(bold=True), fill=tint,
             alignment=_WRAP_CENTER, border=_BORDER)
        subheads = ("Outcome", f"Score (max {column['weight']:g})", "Severity")
        for offset, label in enumerate(subheads):
            _put(ws, 2, start + offset, label, font=Font(bold=True, size=9), fill=tint,
                 alignment=_WRAP_CENTER, border=_BORDER)
            ws.cell(row=1, column=start + offset).border = _BORDER
            ws.column_dimensions[get_column_letter(start + offset)].width = (13, 12, 13)[offset]
    ws.row_dimensions[1].height = 64
    ws.row_dimensions[2].height = 30

    for row_no, detail in enumerate(details, start=3):
        _put(ws, row_no, 1, detail["original_filename"] or str(detail["call_id"]),
             alignment=_LEFT, border=_BORDER)
        uploaded = detail["uploaded_at"].astimezone(UTC).replace(tzinfo=None)
        _put(ws, row_no, 2, uploaded, number_format="yyyy-mm-dd hh:mm", alignment=_CENTER,
             border=_BORDER)
        _put(ws, row_no, 3, detail["agent_name"] or "", alignment=_LEFT, border=_BORDER)
        _put(ws, row_no, 4, detail.get("call_type") or "Not classified", alignment=_CENTER,
             border=_BORDER)
        _put(ws, row_no, 5, _duration(detail["duration_sec"]), alignment=_CENTER, border=_BORDER)

        score = detail["score_pct"]
        tone = _MUTED if detail["passed"] is None else (_GOOD if detail["passed"] else _BAD)
        score_cell = _put(ws, row_no, 6, "Not scored" if score is None else score,
                          number_format='0.0"%"', alignment=_CENTER, border=_BORDER)
        _tone(score_cell, tone, bold=True)
        _tone(_put(ws, row_no, 7, _result(detail), alignment=_CENTER, border=_BORDER), tone)

        hrd_total, hrd_failed = detail["hrd_total"], detail["hrd_failed"]
        hrd_cell = _put(ws, row_no, 8, f"{hrd_failed}/{hrd_total}" if hrd_total else "–",
                        alignment=_CENTER, border=_BORDER)
        _tone(hrd_cell, _MUTED if not hrd_total else (_BAD if hrd_failed else _GOOD), bold=True)

        for item in detail["items"]:
            start = position[_key(item["text"])]
            outcome = item["outcome"]
            _tone(
                _put(ws, row_no, start, OUTCOME_LABEL.get(outcome, outcome), alignment=_CENTER,
                     border=_BORDER),
                _OUTCOME_STYLE.get(outcome, _MUTED),
            )
            # Points only where the item counted. Blank (not 0) for N/A, non-auditable and
            # monitor-only, so a column sum is the points really awarded.
            awarded = item["awarded"] if item["possible"] > 0 else None
            _put(ws, row_no, start + 1, awarded, number_format="0.##", alignment=_CENTER,
                 border=_BORDER)
            severity = _put(ws, row_no, start + 2, _severity_label(item), alignment=_CENTER,
                            border=_BORDER)
            if item["severity"] == "HRD":
                severity.font = Font(color="9C0006", bold=True)

    last_col = get_column_letter(len(FIXED_HEADERS) + len(columns) * 3)
    ws.freeze_panes = "B3"
    ws.auto_filter.ref = f"A2:{last_col}{max(len(details) + 2, 2)}"


def _table(ws: Any, headers: list[tuple[str, int]], rows: list[list[Any]]) -> None:
    for index, (label, width) in enumerate(headers, start=1):
        _put(ws, 1, index, label, font=Font(color="FFFFFF", bold=True), fill=_fill(_BRAND),
             alignment=_WRAP_CENTER, border=_BORDER)
        ws.column_dimensions[get_column_letter(index)].width = width
    ws.row_dimensions[1].height = 32
    for row_no, row in enumerate(rows, start=2):
        for index, value in enumerate(row, start=1):
            _put(ws, row_no, index, value, border=_BORDER,
                 alignment=_LEFT if index == 1 or isinstance(value, str) and len(value) > 24
                 else _CENTER)
    ws.freeze_panes = "A2"


def _agents_sheet(ws: Any, agents: list[dict[str, Any]]) -> None:
    rows = [
        [
            a.get("agent_name") or "Unknown",
            a["calls"],
            a["avg_score"],
            a["passed"],
            a["pass_rate"],
            a["hrd_failed_calls"],
            f"{a['hrd_failed_items']}/{a['hrd_total_items']}" if a["hrd_total_items"] else "–",
            a["hrd_fail_pct"],
        ]
        for a in agents
    ]
    _table(
        ws,
        [
            ("Agent / folder", 28), ("Calls audited", 12), ("Average score %", 14),
            ("Met pass mark", 12), ("Pass rate %", 12), ("Calls with an HRD failure", 16),
            ("HRD checks failed (x/y)", 16), ("HRD failure %", 13),
        ],
        rows,
    )


def _items_sheet(ws: Any, columns: list[dict[str, Any]]) -> None:
    rows = []
    for number, c in enumerate(columns, start=1):
        judged = c["yes"] + c["partial"] + c["no"]
        if not c["auditable"]:
            counts = "No (not auditable from a call)"
        elif not c["scored"]:
            counts = "No (monitor only)"
        else:
            counts = "Yes"
        rows.append(
            [
                f"Q{number}", c["text"], c["severity"], c["scoring"].capitalize(), c["weight"],
                counts, judged, c["yes"], c["partial"], c["no"], c["na"],
                round(c["yes"] * 100.0 / judged, 1) if judged else None,
            ]
        )
    _table(
        ws,
        [
            ("#", 6), ("Scorecard item", 70), ("Severity", 10), ("Type", 12), ("Points", 9),
            ("Counts in score", 26), ("Times judged", 11), ("Yes", 8), ("Partial", 9), ("No", 8),
            ("N/A or not auditable", 14), ("Yes %", 9),
        ],
        rows,
    )
    for row_no in range(2, len(rows) + 2):
        ws.cell(row=row_no, column=2).alignment = Alignment(vertical="center", wrap_text=True)


_METRIC_LABEL = {"YES": "Yes", "NO": "No"}


def _metrics_sheet(ws: Any, details: list[dict[str, Any]]) -> None:
    """One row per recording: each tracked metric's outcome and, for a "No", the reason."""
    names: dict[str, str] = {}
    for detail in sorted(details, key=lambda d: d["audited_at"], reverse=True):
        for metric in detail.get("metrics") or []:
            names.setdefault(_key(metric["text"]), metric["text"])
    head = Font(color="FFFFFF", bold=True)
    fixed = (("Recording", 44), ("Uploaded (UTC)", 18), ("Agent / folder", 22))
    for index, (label, width) in enumerate(fixed, start=1):
        _put(ws, 1, index, label, font=head, fill=_fill(_BRAND), alignment=_WRAP_CENTER,
             border=_BORDER)
        ws.column_dimensions[get_column_letter(index)].width = width
    position: dict[str, int] = {}
    for number, (key, text) in enumerate(names.items()):
        start = len(fixed) + 1 + number * 2
        position[key] = start
        for offset, (label, width) in enumerate(((text, 18), (f"{text}: reason if No", 44))):
            _put(ws, 1, start + offset, label, font=head, fill=_fill(_BRAND),
                 alignment=_WRAP_CENTER, border=_BORDER)
            ws.column_dimensions[get_column_letter(start + offset)].width = width
    ws.row_dimensions[1].height = 48
    for row_no, detail in enumerate(details, start=2):
        _put(ws, row_no, 1, detail["original_filename"] or str(detail["call_id"]),
             alignment=_LEFT, border=_BORDER)
        uploaded = detail["uploaded_at"].astimezone(UTC).replace(tzinfo=None)
        _put(ws, row_no, 2, uploaded, number_format="yyyy-mm-dd hh:mm", alignment=_CENTER,
             border=_BORDER)
        _put(ws, row_no, 3, detail["agent_name"] or "", alignment=_LEFT, border=_BORDER)
        for metric in detail.get("metrics") or []:
            start = position[_key(metric["text"])]
            outcome = metric["outcome"]
            tone = _GOOD if outcome == "YES" else (_BAD if outcome == "NO" else _MUTED)
            _tone(
                _put(ws, row_no, start, _METRIC_LABEL.get(outcome, "N/A"), alignment=_CENTER,
                     border=_BORDER),
                tone,
            )
            _put(ws, row_no, start + 1, metric.get("reason_category") or "", alignment=_LEFT,
                 border=_BORDER)
    last_col = get_column_letter(len(fixed) + len(names) * 2)
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = f"A1:{last_col}{max(len(details) + 1, 1)}"


def _about_sheet(ws: Any, facts: list[tuple[str, str]]) -> None:
    ws.column_dimensions["A"].width = 26
    ws.column_dimensions["B"].width = 96
    row_no = 1
    for label, value in facts:
        _put(ws, row_no, 1, label, font=Font(bold=True), alignment=Alignment(vertical="top"))
        _put(ws, row_no, 2, value, alignment=Alignment(vertical="top", wrap_text=True))
        row_no += 1
    row_no += 1
    _put(ws, row_no, 1, "How to read it", font=Font(bold=True, color=_BRAND))
    legend = [
        ("Yes", "The requirement was met: full points."),
        ("Partial", "Partly met: half the points. Only possible on subjective items."),
        ("No", "The requirement applied and was missed: no points."),
        ("N/A", "Did not apply on this call. Left out of the score completely."),
        ("Non-auditable", "Cannot be judged from a recording. Left out of the score."),
        ("Monitor only", "Judged and shown, but never counted in the score or the HRD figure."),
        ("Score %", "Points awarded ÷ points that applied × 100. Blank score cells count as "
                    "neither."),
        ("HRD failed (x/y)", "High-risk items answered No ÷ high-risk items that applied."),
    ]
    for label, value in legend:
        row_no += 1
        _put(ws, row_no, 1, label, font=Font(bold=True))
        _put(ws, row_no, 2, value, alignment=Alignment(wrap_text=True, vertical="top"))


def scorecard_workbook(
    details: list[dict[str, Any]],
    *,
    agents: list[dict[str, Any]],
    process: str,
    scope: str,
    filters: str = "",
    generated_at: datetime | None = None,
) -> bytes:
    """The scorecard workbook: Scorecard (one row per recording), By agent, Items, About."""
    book: Any = Workbook()
    default_sheet = book.active
    if default_sheet is not None:
        book.remove(default_sheet)
    columns = _item_columns(details)
    _scorecard_sheet(book.create_sheet("Scorecard"), details, columns)
    _agents_sheet(book.create_sheet("By agent"), agents)
    _items_sheet(book.create_sheet("Items"), columns)
    if any(detail.get("metrics") for detail in details):
        _metrics_sheet(book.create_sheet("Tracked metrics"), details)
    stamp = (generated_at or datetime.now(UTC)).astimezone(UTC)
    _about_sheet(
        book.create_sheet("About"),
        [
            ("Process", process),
            ("Period", scope),
            ("Other filters", filters or "none"),
            ("Recordings in this file", str(len(details))),
            ("Generated (UTC)", stamp.strftime("%Y-%m-%d %H:%M")),
        ],
    )
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def objections_csv(details: list[dict[str, Any]]) -> str:
    """One row per objection raised on an audited call: the raw material for rebuttal training."""
    handling = {"WELL": "Handled well", "PARTIAL": "Partly handled", "FAILED": "Not handled"}
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Recording", "Uploaded (UTC)", "Agent / folder", "Objection type", "Objection",
            "How it was handled", "What the agent did", "What was missing",
            "A rebuttal that works", "Call score %", "Call ID",
        ]
    )
    for d in details:
        for o in d["objections"]:
            writer.writerow(
                [
                    csv_safe(d["original_filename"]) or "",
                    d["uploaded_at"].astimezone(UTC).strftime("%Y-%m-%d %H:%M"),
                    csv_safe(d["agent_name"]) or "",
                    csv_safe(str(o.get("category") or "")) or "",
                    csv_safe(str(o.get("objection") or "")) or "",
                    handling.get(str(o.get("handling") or "").upper(), ""),
                    csv_safe(str(o.get("agent_did") or "")) or "",
                    csv_safe(str(o.get("missing") or "")) or "",
                    csv_safe(str(o.get("rebuttal") or "")) or "",
                    "" if d["score_pct"] is None else d["score_pct"],
                    str(d["call_id"]),
                ]
            )
    return buf.getvalue()
