"""Per-elevator activity log builder and pure-Python Excel (.xlsx) exporter.

Produces a styled, Right-to-Left (RTL) Hebrew-friendly Microsoft Excel `.xlsx` workbook
with zero third-party dependencies (standard library `zipfile` + OpenXML SpreadsheetML):
    - Sheet 1 (`סיכום מעליות`): Per-elevator KPI summary + building totals.
    - Sheet 2 (`יומן מלא`): Chronological event-by-event log across all elevators.
    - Sheets 3..N (`מעלית E1`, `מעלית E2`, ...): Dedicated worksheet for every elevator
      documenting every assignment, pickup, and dropoff with exact timestamp, floor,
      origin/destination, passengers inside the car, passengers waiting on the floor,
      waiting/ride/total durations, and a natural Hebrew description sentence.
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from simulator.building import Building


_ACTION_HEBREW = {
    "ASSIGN": "הקצאת קריאה",
    "PICKUP": "איסוף נוסע",
    "DROPOFF": "הורדת נוסע",
}

_DETAIL_HEADERS = (
    "זמן (שניות)",
    "מעלית",
    "פעולה",
    "מזהה בקשה",
    "קומה",
    "קומת מוצא",
    "קומת יעד",
    "אנשים במעלית",
    "קיבולת מעלית",
    "ממתינים בקומה",
    "זמן המתנה (שניות)",
    "זמן נסיעה (שניות)",
    "זמן כולל (שניות)",
    "תיאור מלא",
)

_SUMMARY_HEADERS = (
    "מעלית",
    "קומות שירות",
    "קריאות שהוקצו",
    "איסופים (PICKUP)",
    "הורדות (DROPOFF)",
    "שיא נוסעים במעלית",
    "קיבולת מקסימלית",
    "זמן המתנה ממוצע (שניות)",
    "זמן נסיעה ממוצע (שניות)",
    "זמן מערכת ממוצע (שניות)",
)


def _retry_parent_id(request_id: str) -> str | None:
    """Return the prior request_id if `request_id` is a full-car retry (`*_retryN`), else None."""
    match = re.match(r"^(.*)_retry(\d+)$", request_id)
    if not match:
        return None
    base, num_str = match.group(1), match.group(2)
    num = int(num_str)
    return base if num <= 1 else f"{base}_retry{num - 1}"


def _format_floors_label(floors: frozenset[int]) -> str:
    """Format a floor set concisely (e.g. '-2..20 (23)' or '0, 10..20 (12)')."""
    sorted_f = sorted(floors)
    if not sorted_f:
        return "-"
    if len(sorted_f) == (sorted_f[-1] - sorted_f[0] + 1):
        return f"{sorted_f[0]}..{sorted_f[-1]} ({len(sorted_f)})"
    # Group contiguous runs cleanly
    runs: list[str] = []
    start = prev = sorted_f[0]
    for fl in sorted_f[1:]:
        if fl == prev + 1:
            prev = fl
        else:
            runs.append(str(start) if start == prev else f"{start}..{prev}")
            start = prev = fl
    runs.append(str(start) if start == prev else f"{start}..{prev}")
    return f"{', '.join(runs)} ({len(sorted_f)})"


def build_elevator_activity_rows(
    building: Building,
    output_records: list[dict],
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """Reconstruct detailed per-elevator activity logs and summary KPIs from simulation records.

    Args:
        building: The simulated `Building` containing all elevators and capacities.
        output_records: Chronological `OutputCsvRow` list produced by `SimulationEngine`.

    Returns:
        Tuple `(all_rows, rows_by_elevator, summary_rows)` where:
            - `all_rows`: Chronological list of enriched event dicts across all elevators.
            - `rows_by_elevator`: Mapping `elevator_id -> list[dict]` (preserving elevator order).
            - `summary_rows`: Per-elevator summary KPI dicts plus a final building total row.
    """
    persons_inside: dict[str, int] = {e.elevator_id: 0 for e in building.elevators}
    peak_persons: dict[str, int] = {e.elevator_id: 0 for e in building.elevators}
    max_cap: dict[str, int] = {e.elevator_id: e.max_persons for e in building.elevators}
    rows_by_elevator: dict[str, list[dict[str, Any]]] = {
        e.elevator_id: [] for e in building.elevators
    }

    waiting_reqs_by_floor: dict[int, set[str]] = {}
    assign_time_by_req: dict[str, float] = {}
    pickup_time_by_req: dict[str, float] = {}

    assigned_counts: dict[str, int] = {e.elevator_id: 0 for e in building.elevators}
    pickup_counts: dict[str, int] = {e.elevator_id: 0 for e in building.elevators}
    dropoff_counts: dict[str, int] = {e.elevator_id: 0 for e in building.elevators}
    wait_samples: dict[str, list[float]] = {e.elevator_id: [] for e in building.elevators}
    ride_samples: dict[str, list[float]] = {e.elevator_id: [] for e in building.elevators}
    total_samples: dict[str, list[float]] = {e.elevator_id: [] for e in building.elevators}

    all_rows: list[dict[str, Any]] = []

    for rec in output_records:
        el_id = str(rec["elevator_id"])
        ev = str(rec["event"])
        req_id = str(rec["request_id"])
        time_s = float(rec["time_s"])
        floor = int(rec["floor"])
        src = int(rec["src"])
        dst = int(rec["dst"])

        if el_id not in persons_inside:
            persons_inside[el_id] = 0
            peak_persons[el_id] = 0
            max_cap[el_id] = 0
            rows_by_elevator[el_id] = []
            assigned_counts[el_id] = 0
            pickup_counts[el_id] = 0
            dropoff_counts[el_id] = 0
            wait_samples[el_id] = []
            ride_samples[el_id] = []
            total_samples[el_id] = []

        wait_t: float | None = None
        ride_t: float | None = None
        total_t: float | None = None

        if ev == "ASSIGN":
            assign_time_by_req[req_id] = time_s
            assigned_counts[el_id] += 1
            floor_set = waiting_reqs_by_floor.setdefault(src, set())
            parent_id = _retry_parent_id(req_id)
            if parent_id is not None:
                floor_set.discard(parent_id)
            floor_set.add(req_id)
            waiting_cnt = len(floor_set)
            inside_cnt = persons_inside[el_id]
            desc = (
                f"מעלית {el_id} קיבלה קריאה {req_id} מקומה {src} אל קומה {dst} "
                f"בזמן {time_s:.2f} שנ' | במעלית: {inside_cnt} | ממתינים בקומה {floor}: {waiting_cnt}"
            )
        elif ev == "PICKUP":
            pickup_time_by_req[req_id] = time_s
            pickup_counts[el_id] += 1
            floor_set = waiting_reqs_by_floor.setdefault(floor, set())
            floor_set.discard(req_id)
            persons_inside[el_id] += 1
            if persons_inside[el_id] > peak_persons[el_id]:
                peak_persons[el_id] = persons_inside[el_id]
            if req_id in assign_time_by_req:
                wait_t = max(0.0, time_s - assign_time_by_req[req_id])
                wait_samples[el_id].append(wait_t)
            waiting_cnt = len(floor_set)
            inside_cnt = persons_inside[el_id]
            desc = (
                f"מעלית {el_id} אספה אדם ({req_id}) מקומה {floor} אל קומה {dst} "
                f"בזמן {time_s:.2f} שנ' | אנשים במעלית: {inside_cnt} | ממתינים בקומה {floor}: {waiting_cnt}"
            )
        elif ev == "DROPOFF":
            dropoff_counts[el_id] += 1
            persons_inside[el_id] = max(0, persons_inside[el_id] - 1)
            waiting_cnt = len(waiting_reqs_by_floor.get(floor, set()))
            inside_cnt = persons_inside[el_id]
            if req_id in assign_time_by_req:
                total_t = max(0.0, time_s - assign_time_by_req[req_id])
                total_samples[el_id].append(total_t)
            if req_id in pickup_time_by_req:
                ride_t = max(0.0, time_s - pickup_time_by_req[req_id])
                ride_samples[el_id].append(ride_t)
                if req_id in assign_time_by_req:
                    wait_t = max(0.0, pickup_time_by_req[req_id] - assign_time_by_req[req_id])
            desc = (
                f"מעלית {el_id} הורידה אדם ({req_id}) בקומה {floor} (עלה ב-{src}) "
                f"בזמן {time_s:.2f} שנ' | אנשים במעלית: {inside_cnt} | ממתינים בקומה {floor}: {waiting_cnt}"
            )
        else:
            waiting_cnt = len(waiting_reqs_by_floor.get(floor, set()))
            inside_cnt = persons_inside[el_id]
            desc = (
                f"מעלית {el_id} אירוע {ev} ({req_id}) בקומה {floor} בזמן {time_s:.2f} שנ'"
            )

        row: dict[str, Any] = {
            "time_s": round(time_s, 3),
            "elevator_id": el_id,
            "action_he": _ACTION_HEBREW.get(ev, ev),
            "event": ev,
            "request_id": req_id,
            "floor": floor,
            "src": src,
            "dst": dst,
            "persons_inside": inside_cnt,
            "max_persons": max_cap[el_id],
            "waiting_on_floor": waiting_cnt,
            "waiting_time_s": None if wait_t is None else round(wait_t, 3),
            "ride_time_s": None if ride_t is None else round(ride_t, 3),
            "total_time_s": None if total_t is None else round(total_t, 3),
            "description_he": desc,
        }
        all_rows.append(row)
        rows_by_elevator[el_id].append(row)

    # Build per-elevator KPI summary rows
    summary_rows: list[dict[str, Any]] = []
    all_waits: list[float] = []
    all_rides: list[float] = []
    all_totals: list[float] = []

    for el in building.elevators:
        eid = el.elevator_id
        ws = wait_samples[eid]
        rs = ride_samples[eid]
        ts = total_samples[eid]
        all_waits.extend(ws)
        all_rides.extend(rs)
        all_totals.extend(ts)
        summary_rows.append(
            {
                "elevator_id": eid,
                "served_floors": _format_floors_label(el.floors),
                "assigned_count": assigned_counts[eid],
                "pickups_count": pickup_counts[eid],
                "dropoffs_count": dropoff_counts[eid],
                "peak_persons": peak_persons[eid],
                "max_persons": el.max_persons,
                "avg_waiting_s": round(sum(ws) / len(ws), 2) if ws else 0.0,
                "avg_ride_s": round(sum(rs) / len(rs), 2) if rs else 0.0,
                "avg_total_s": round(sum(ts) / len(ts), 2) if ts else 0.0,
            }
        )

    summary_rows.append(
        {
            "elevator_id": "סה\"כ בניין",
            "served_floors": _format_floors_label(building.floors),
            "assigned_count": sum(assigned_counts.values()),
            "pickups_count": sum(pickup_counts.values()),
            "dropoffs_count": sum(dropoff_counts.values()),
            "peak_persons": max(peak_persons.values(), default=0),
            "max_persons": sum(e.max_persons for e in building.elevators),
            "avg_waiting_s": round(sum(all_waits) / len(all_waits), 2) if all_waits else 0.0,
            "avg_ride_s": round(sum(all_rides) / len(all_rides), 2) if all_rides else 0.0,
            "avg_total_s": round(sum(all_totals) / len(all_totals), 2) if all_totals else 0.0,
        }
    )

    return all_rows, rows_by_elevator, summary_rows


# ==================== Pure-Python OpenXML (.xlsx) Writer ====================

def _col_letter(col_idx_1based: int) -> str:
    """Convert 1-based column index to Excel column letters (1 -> 'A', 27 -> 'AA')."""
    letters = []
    n = col_idx_1based
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters.append(chr(ord("A") + rem))
    return "".join(reversed(letters))


def _sanitize_sheet_name(name: str, used: set[str]) -> str:
    """Sanitize a worksheet title to comply with Excel's 31-char and forbidden-char rules."""
    cleaned = re.sub(r"[:\\/?*\[\]]", "_", name).strip() or "Sheet"
    cleaned = cleaned[:31]
    candidate = cleaned
    suffix = 2
    while candidate in used:
        tag = f"_{suffix}"
        candidate = f"{cleaned[: 31 - len(tag)]}{tag}"
        suffix += 1
    used.add(candidate)
    return candidate


def _build_cell_xml(ref: str, value: Any, style_id: int) -> str:
    """Render a single OpenXML `<c>` cell element."""
    if value is None or value == "":
        return f'<c r="{ref}" s="{style_id}"/>'
    if isinstance(value, bool):
        return f'<c r="{ref}" t="b" s="{style_id}"><v>{1 if value else 0}</v></c>'
    if isinstance(value, (int, float)):
        return f'<c r="{ref}" s="{style_id}"><v>{value}</v></c>'
    text = escape(str(value))
    return f'<c r="{ref}" t="inlineStr" s="{style_id}"><is><t>{text}</t></is></c>'


def _build_worksheet_xml(
    headers: tuple[str, ...],
    rows: list[tuple[Any, ...]],
    row_styles: list[int],
    col_widths: list[float],
    float_cols: set[int],
) -> str:
    """Build a complete RTL OpenXML worksheet XML document with frozen header & auto-filter."""
    num_cols = len(headers)
    last_col = _col_letter(num_cols)
    last_row = max(1, len(rows) + 1)

    cols_xml = "".join(
        f'<col min="{i}" max="{i}" width="{w:.1f}" customWidth="1"/>'
        for i, w in enumerate(col_widths, start=1)
    )

    # Row 1: Styled bold header row (style 1)
    hdr_cells = "".join(
        _build_cell_xml(f"{_col_letter(c)}1", title, style_id=1)
        for c, title in enumerate(headers, start=1)
    )
    sheet_rows_xml = [f'<row r="1" ht="24" customHeight="1">{hdr_cells}</row>']

    # Data rows
    for r_offset, (row_vals, base_style) in enumerate(zip(rows, row_styles), start=2):
        cells = []
        for c_idx, val in enumerate(row_vals, start=1):
            # Use dedicated 2-decimal number format style for float columns
            if c_idx in float_cols and isinstance(val, (int, float)):
                style_id = base_style + 10 if base_style in (0, 2, 3, 4, 5) else base_style
            else:
                style_id = base_style
            cells.append(_build_cell_xml(f"{_col_letter(c_idx)}{r_offset}", val, style_id))
        sheet_rows_xml.append(f'<row r="{r_offset}" ht="19" customHeight="1">{"".join(cells)}</row>')

    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetViews>'
        '<sheetView tabSelected="0" rightToLeft="1" workbookViewId="0">'
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
        '</sheetView>'
        '</sheetViews>'
        '<sheetFormatPr defaultRowHeight="19"/>'
        f'<cols>{cols_xml}</cols>'
        f'<sheetData>{"".join(sheet_rows_xml)}</sheetData>'
        f'<autoFilter ref="A1:{last_col}{last_row}"/>'
        '</worksheet>'
    )


def _build_styles_xml() -> str:
    """Build OpenXML `xl/styles.xml` with clean header, event-color, and decimal styles.

    Style IDs:
        0  : Default cell (plain)
        1  : Dark-navy bold white header
        2  : Soft blue row (ASSIGN)
        3  : Soft green row (PICKUP)
        4  : Soft amber row (DROPOFF)
        5  : Bold summary total row
        10, 12, 13, 14, 15 : Same fills/fonts as 0, 2, 3, 4, 5 with `0.00` number format
    """
    # Fills: 0=none, 1=gray125 (required), 2=navy header, 3=assign blue, 4=pickup green, 5=dropoff amber, 6=total gray-blue
    fills = (
        '<fills count="7">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FF1E293B"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFEFF6FF"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFECFDF5"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFFFFBEB"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFE2E8F0"/></patternFill></fill>'
        '</fills>'
    )
    fonts = (
        '<fonts count="3">'
        '<font><sz val="10"/><name val="Calibri"/><color rgb="FF0F172A"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/><color rgb="FFFFFFFF"/></font>'
        '<font><b/><sz val="10"/><name val="Calibri"/><color rgb="FF0F172A"/></font>'
        '</fonts>'
    )
    borders = (
        '<borders count="2">'
        '<border><left/><right/><top/><bottom/><diagonal/></border>'
        '<border>'
        '<left style="thin"><color rgb="FFCBD5E1"/></left>'
        '<right style="thin"><color rgb="FFCBD5E1"/></right>'
        '<top style="thin"><color rgb="FFCBD5E1"/></top>'
        '<bottom style="thin"><color rgb="FFCBD5E1"/></bottom>'
        '<diagonal/>'
        '</border>'
        '</borders>'
    )

    # 16 xf entries indexed 0..15 so `base_style + 10` maps directly to 0.00 decimal formatting
    xfs = [
        # 0: Default
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" applyFont="1" applyBorder="1" applyAlignment="1"><alignment vertical="center"/></xf>',
        # 1: Header
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>',
        # 2: ASSIGN
        '<xf numFmtId="0" fontId="0" fillId="3" borderId="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center"/></xf>',
        # 3: PICKUP
        '<xf numFmtId="0" fontId="0" fillId="4" borderId="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center"/></xf>',
        # 4: DROPOFF
        '<xf numFmtId="0" fontId="0" fillId="5" borderId="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center"/></xf>',
        # 5: Total bold
        '<xf numFmtId="0" fontId="2" fillId="6" borderId="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center"/></xf>',
        # 6..9: Unused placeholders
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1"/>',
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1"/>',
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1"/>',
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1"/>',
        # 10: Default + 0.00
        '<xf numFmtId="2" fontId="0" fillId="0" borderId="1" applyNumberFormat="1" applyFont="1" applyBorder="1" applyAlignment="1"><alignment vertical="center"/></xf>',
        # 11: Unused
        '<xf numFmtId="2" fontId="0" fillId="0" borderId="1"/>',
        # 12: ASSIGN + 0.00
        '<xf numFmtId="2" fontId="0" fillId="3" borderId="1" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center"/></xf>',
        # 13: PICKUP + 0.00
        '<xf numFmtId="2" fontId="0" fillId="4" borderId="1" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center"/></xf>',
        # 14: DROPOFF + 0.00
        '<xf numFmtId="2" fontId="0" fillId="5" borderId="1" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center"/></xf>',
        # 15: Total bold + 0.00
        '<xf numFmtId="2" fontId="2" fillId="6" borderId="1" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center"/></xf>',
    ]
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"{fonts}{fills}{borders}"
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        f'<cellXfs count="{len(xfs)}">{"".join(xfs)}</cellXfs>'
        '</styleSheet>'
    )


def _detail_rows_to_tuples(
    rows: list[dict[str, Any]]
) -> tuple[list[tuple[Any, ...]], list[int]]:
    """Convert detailed activity row dicts into worksheet cell tuples and style IDs."""
    event_style_map = {"ASSIGN": 2, "PICKUP": 3, "DROPOFF": 4}
    tuples: list[tuple[Any, ...]] = []
    styles: list[int] = []
    for r in rows:
        tuples.append(
            (
                r["time_s"],
                r["elevator_id"],
                r["action_he"],
                r["request_id"],
                r["floor"],
                r["src"],
                r["dst"],
                r["persons_inside"],
                r["max_persons"],
                r["waiting_on_floor"],
                r["waiting_time_s"],
                r["ride_time_s"],
                r["total_time_s"],
                r["description_he"],
            )
        )
        styles.append(event_style_map.get(r["event"], 0))
    return tuples, styles


def export_excel_report(
    building: Building,
    output_records: list[dict],
    output_path: str | Path,
) -> Path:
    """Export a multi-sheet Hebrew Excel (`.xlsx`) documentation workbook for all elevators.

    Creates:
        1. `סיכום מעליות` — Summary KPIs per elevator and overall building totals.
        2. `יומן מלא` — Combined chronological log across all elevators.
        3. `מעלית <id>` — Dedicated tab for every elevator in `building`.

    Args:
        building: The simulated `Building`.
        output_records: Chronological `OutputCsvRow` list from `SimulationEngine.output_records`.
        output_path: Destination `.xlsx` file path (parent directories created automatically).

    Returns:
        Resolved `Path` of the written `.xlsx` file.
    """
    dest = Path(output_path)
    if dest.suffix.lower() != ".xlsx":
        dest = dest.with_suffix(".xlsx")
    dest.parent.mkdir(parents=True, exist_ok=True)

    all_rows, rows_by_elevator, summary_rows = build_elevator_activity_rows(
        building, output_records
    )

    used_names: set[str] = set()
    sheets: list[tuple[str, str]] = []  # (sheet_title, worksheet_xml)

    # Sheet 1: Summary per elevator
    summary_tuples = [
        (
            s["elevator_id"],
            s["served_floors"],
            s["assigned_count"],
            s["pickups_count"],
            s["dropoffs_count"],
            s["peak_persons"],
            s["max_persons"],
            s["avg_waiting_s"],
            s["avg_ride_s"],
            s["avg_total_s"],
        )
        for s in summary_rows
    ]
    summary_styles = [0] * (len(summary_tuples) - 1) + ([5] if summary_tuples else [])
    summary_widths = [14.0, 20.0, 15.0, 16.0, 16.0, 18.0, 16.0, 21.0, 21.0, 22.0]
    sheets.append(
        (
            _sanitize_sheet_name("סיכום מעליות", used_names),
            _build_worksheet_xml(
                _SUMMARY_HEADERS,
                summary_tuples,
                summary_styles,
                summary_widths,
                float_cols={8, 9, 10},
            ),
        )
    )

    detail_widths = [
        13.0, 10.0, 15.0, 13.0, 9.0, 11.0, 11.0, 14.0, 13.0, 15.0, 17.0, 17.0, 17.0, 62.0
    ]
    detail_float_cols = {1, 11, 12, 13}

    # Sheet 2: Combined chronological log
    all_tuples, all_styles = _detail_rows_to_tuples(all_rows)
    sheets.append(
        (
            _sanitize_sheet_name("יומן מלא", used_names),
            _build_worksheet_xml(
                _DETAIL_HEADERS,
                all_tuples,
                all_styles,
                detail_widths,
                float_cols=detail_float_cols,
            ),
        )
    )

    # Sheets 3..N: One dedicated sheet per elevator
    for el in building.elevators:
        el_rows = rows_by_elevator.get(el.elevator_id, [])
        el_tuples, el_styles = _detail_rows_to_tuples(el_rows)
        title = _sanitize_sheet_name(f"מעלית {el.elevator_id}", used_names)
        sheets.append(
            (
                title,
                _build_worksheet_xml(
                    _DETAIL_HEADERS,
                    el_tuples,
                    el_styles,
                    detail_widths,
                    float_cols=detail_float_cols,
                ),
            )
        )

    # Assemble OpenXML package parts
    content_types_overrides = [
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
    ]
    workbook_sheets_xml = []
    workbook_rels_xml = [
        '<Relationship Id="rIdStyles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    ]

    for idx, (sheet_title, _) in enumerate(sheets, start=1):
        rid = f"rId{idx}"
        content_types_overrides.append(
            f'<Override PartName="/xl/worksheets/sheet{idx}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        )
        workbook_sheets_xml.append(
            f'<sheet name="{escape(sheet_title)}" sheetId="{idx}" r:id="{rid}"/>'
        )
        workbook_rels_xml.append(
            f'<Relationship Id="{rid}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{idx}.xml"/>'
        )

    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'{"".join(content_types_overrides)}'
        '</Types>'
    )
    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets>{"".join(workbook_sheets_xml)}</sheets>'
        '</workbook>'
    )
    workbook_rels_doc = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'{"".join(workbook_rels_xml)}'
        '</Relationships>'
    )

    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", root_rels_xml)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels_doc)
        zf.writestr("xl/styles.xml", _build_styles_xml())
        for idx, (_, sheet_xml) in enumerate(sheets, start=1):
            zf.writestr(f"xl/worksheets/sheet{idx}.xml", sheet_xml)

    return dest
