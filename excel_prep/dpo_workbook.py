from __future__ import annotations

import csv
import io
import re
from collections import Counter
from copy import copy
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import PatternFill
from openpyxl.utils import get_column_letter

PO_HEADERS = ("DPO",)
HEADER_SCAN_ROWS = 20
MISSING_FILL = PatternFill("solid", fgColor="FFF2CC")  # light yellow = amount not found
TOTAL_LABEL = re.compile(r"^\s*(grand|sub)?[\s-]*totals?\b", re.IGNORECASE)
TOTAL_FORMULA = re.compile(r"^=\s*(SUM|SUBTOTAL|AGGREGATE)\s*\(", re.IGNORECASE)


class DpoExcelError(Exception):
    """The DPO file couldn't be read the way we expect."""


@dataclass
class DpoSheet:
    workbook: Workbook
    header_row: int
    po_col: int
    pos: list[str] = field(default_factory=list)  # unique PO
    rows_before: int = 0
    duplicates_removed: int = 0
    total_rows_removed: int = 0


def load_and_dedupe(content: bytes, filename: str) -> DpoSheet:
    wb = _open(content, filename)
    ws = wb.active
    header_row, po_col = _find_po_header(ws)

    seen: set[str] = set()
    duplicate_rows: list[int] = []
    total_rows: list[int] = []
    pos: list[str] = []
    rows_before = 0
    for r in range(header_row + 1, ws.max_row + 1):
        po = po_text(ws.cell(r, po_col).value)
        if _is_total_row(ws, r, has_po=bool(po) and not TOTAL_LABEL.match(po)):
            total_rows.append(r)
            continue
        if not po:
            continue
        rows_before += 1
        if po in seen:
            duplicate_rows.append(r)
        else:
            seen.add(po)
            pos.append(po)

    for r in sorted(duplicate_rows + total_rows, reverse=True):
        ws.delete_rows(r)

    return DpoSheet(wb, header_row, po_col, pos, rows_before, len(duplicate_rows), len(total_rows))


# Destinations that share one customs code
SHARED_CUSTOMS_CITIES = (
    "GROVEPORT", "GALLATIN", "FISHKILL", "FRESNO", "PHOENIX", "LAREDO", "LONGVIEW",
    "OHIO", "WEST CHESTER", "CHINO", "RANCHO", "FRENCH CAMP",
)
CUSTOMS_HEADER = "Customs Code"
STYLE_HEADER = "Style#"
CITY_HEADER = "DESTINATION CITY"


def fill_customs_codes(sheet: DpoSheet) -> int:
    ws = sheet.workbook.active
    cols = {_norm(ws.cell(sheet.header_row, c).value): c for c in range(1, ws.max_column + 1)}
    code_col, style_col, city_col = (cols.get(_norm(h)) for h in (CUSTOMS_HEADER, STYLE_HEADER, CITY_HEADER))
    if not (code_col and style_col and city_col):
        return 0

    rows = [] 
    codes: dict[str, Counter] = {}
    for r in range(sheet.header_row + 1, ws.max_row + 1):
        style = po_text(ws.cell(r, style_col).value)
        if not style or not _is_shared_city(ws.cell(r, city_col).value):
            continue
        rows.append((r, style))
        code = ws.cell(r, code_col).value
        if po_text(code):
            codes.setdefault(style, Counter())[code] += 1

    filled = 0
    for r, style in rows:
        cell = ws.cell(r, code_col)
        if not po_text(cell.value) and style in codes:
            cell.value = codes[style].most_common(1)[0][0]
            filled += 1
    return filled


def _is_shared_city(value) -> bool:
    city = _norm(value).upper()
    return any(city == c or city.startswith(c + " ") for c in SHARED_CUSTOMS_CITIES)


def drop_columns(sheet: DpoSheet, headers: tuple[str, ...]) -> list[str]:
    ws = sheet.workbook.active
    wanted = {_norm(h): h for h in headers}
    found = {}
    for c in range(1, ws.max_column + 1):
        key = _norm(ws.cell(sheet.header_row, c).value)
        if key in wanted and c != sheet.po_col:
            found[c] = wanted[key]

    widths = {c: ws.column_dimensions[get_column_letter(c)].width for c in range(1, ws.max_column + 1)}
    for c in sorted(found, reverse=True):  # right to left
        ws.delete_cols(c)
    kept = [c for c in sorted(widths) if c not in found]
    for new, old in enumerate(kept, start=1):
        ws.column_dimensions[get_column_letter(new)].width = widths[old]
    sheet.po_col -= sum(c < sheet.po_col for c in found)
    return [h for h in headers if h not in found.values()]


def _is_total_row(ws, r: int, has_po: bool) -> bool:
    if has_po:
        return False
    for c in range(1, ws.max_column + 1):
        value = ws.cell(r, c).value
        if isinstance(value, str) and (TOTAL_LABEL.match(value) or TOTAL_FORMULA.match(value)):
            return True
    return False


@dataclass
class NewColumn:
    header: str
    values: dict[str, Decimal | str | date | None]
    number_format: str | None = None
    width: int = 16
    blank: bool = False


def blank_column(header: str, width: int = 16) -> NewColumn:
    """An empty column for the user to fill in by hand (CARTON, CBM, …)."""
    return NewColumn(header, {}, width=width, blank=True)


def add_columns(sheet: DpoSheet, columns: list[NewColumn]) -> bytes:
    ws = sheet.workbook.active
    for column in columns:
        _write_column(ws, sheet, column)
    out = io.BytesIO()
    sheet.workbook.save(out)
    return out.getvalue()


def _write_column(ws, sheet: DpoSheet, column: NewColumn) -> None:
    po_header = ws.cell(sheet.header_row, sheet.po_col)
    col = _column_for(ws, sheet.header_row, column.header)

    head = ws.cell(sheet.header_row, col, column.header)
    for attr in ("font", "fill", "border", "alignment"):
        setattr(head, attr, copy(getattr(po_header, attr)))
    ws.column_dimensions[get_column_letter(col)].width = column.width
    if column.blank:
        return

    for r in range(sheet.header_row + 1, ws.max_row + 1):
        po = po_text(ws.cell(r, sheet.po_col).value)
        if not po:
            continue
        cell = ws.cell(r, col)
        value = column.values.get(po)
        if value is None or value == "":
            cell.value = None
            cell.fill = MISSING_FILL
        elif isinstance(value, Decimal):
            cell.value = float(value)
            cell.number_format = column.number_format or "General"
        elif isinstance(value, date):
            cell.value = value
            cell.number_format = column.number_format or "DD/MM/YYYY"
        else:
            cell.value = value


def po_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


#helpers
def _norm(value) -> str:
    return re.sub(r"[\s_.:]+", " ", str(value or "")).strip().lower()


def _open(content: bytes, filename: str) -> Workbook:
    ext = Path(filename).suffix.lower()
    if ext in (".xlsx", ".xlsm"):
        try:
            return load_workbook(io.BytesIO(content))
        except Exception as exc:
            raise DpoExcelError(f"Couldn't open the DPO Excel ({filename}): {exc}") from exc
    if ext == ".csv":
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("cp1252")
        wb = Workbook()
        for row in csv.reader(io.StringIO(text)):
            wb.active.append(row)
        return wb
    raise DpoExcelError(
        f"Infor Nexus sent a '{ext or 'unknown'}' file ({filename}). "
        "Only .xlsx and .csv are supported right now."
    )


def _find_po_header(ws) -> tuple[int, int]:
    wanted = {_norm(h) for h in PO_HEADERS}
    seen = []
    for r in range(1, min(ws.max_row, HEADER_SCAN_ROWS) + 1):
        for c in range(1, ws.max_column + 1):
            text = _norm(ws.cell(r, c).value)
            if text in wanted:
                return r, c
            if text:
                seen.append(str(ws.cell(r, c).value).strip())
    raise DpoExcelError(
        "Couldn't find the PO column in the DPO Excel. Headers found: "
        + ", ".join(seen[:30])
        + ". Add the right name to PO_HEADERS in excel_prep/dpo_workbook.py."
    )


def _column_for(ws, header_row: int, header: str) -> int:
    last = 0
    for row in ws.iter_rows():
        for cell in row:
            if cell.value is not None:
                last = max(last, cell.column)
    for c in range(1, last + 1):
        if _norm(ws.cell(header_row, c).value) == _norm(header):
            return c
    return last + 1
