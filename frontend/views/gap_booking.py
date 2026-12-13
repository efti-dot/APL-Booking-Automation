import html
import io
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import streamlit as st
from openpyxl import load_workbook

from frontend.auth import require_login
from frontend.components import GAP_COLOR, PAGES, inject_css, page_header

BOOKING_KEY = "gap_booking_excel"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
HEADER_SCAN_ROWS = 20

inject_css()
session = require_login(PAGES["gap_login"])


# Excel
def _header_row(ws) -> int:
    for r in range(1, min(ws.max_row, HEADER_SCAN_ROWS) + 1):
        if sum(ws.cell(r, c).value not in (None, "") for c in range(1, ws.max_column + 1)) >= 2:
            return r
    return 1


def _headers(ws, header_row: int) -> list[str]:
    names, seen = [], set()
    for c in range(1, ws.max_column + 1):
        name = str(ws.cell(header_row, c).value or "").strip() or f"Column {c}"
        base, n = name, 2
        while name in seen:
            name, n = f"{base} ({n})", n + 1
        seen.add(name)
        names.append(name)
    return names


def _column(values: list) -> pd.Series:
    filled = [v for v in values if v not in (None, "")]
    if filled and all(isinstance(v, bool) for v in filled):
        return pd.Series(values, dtype="boolean")
    if filled and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in filled):
        if all(float(v).is_integer() for v in filled):
            return pd.Series([None if v in (None, "") else int(v) for v in values], dtype="Int64")
        return pd.Series([None if v in (None, "") else float(v) for v in values], dtype="float64")
    if filled and all(isinstance(v, (datetime, date)) for v in filled):
        return pd.to_datetime(pd.Series([None if v in (None, "") else v for v in values]))
    return pd.Series([None if v in (None, "") else str(v) for v in values], dtype="string")


def read_sheet(content: bytes, sheet: str) -> tuple[pd.DataFrame, int]:
    ws = load_workbook(io.BytesIO(content))[sheet]
    header_row = _header_row(ws)
    names = _headers(ws, header_row)
    rows = [
        [ws.cell(r, c).value for c in range(1, len(names) + 1)]
        for r in range(header_row + 1, ws.max_row + 1)
    ]
    while rows and all(v in (None, "") for v in rows[-1]):  #empty rows
        rows.pop()
    columns = list(zip(*rows)) if rows else [[] for _ in names]
    return pd.DataFrame({n: _column(list(v)) for n, v in zip(names, columns)}), header_row


def _date_columns(table: pd.DataFrame) -> dict:
    config = {}
    for name in table.columns:
        col = table[name]
        if pd.api.types.is_datetime64_any_dtype(col):
            has_time = (col.dropna() != col.dropna().dt.normalize()).any()
            config[name] = (st.column_config.DatetimeColumn(format="DD/MM/YYYY HH:mm") if has_time
                            else st.column_config.DateColumn(format="DD/MM/YYYY"))
    return config


def _cell_value(value):
    if value is None or value is pd.NA or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return datetime.combine(value, datetime.min.time())
    if isinstance(value, pd.Timestamp):
        if pd.isna(value):
            return None
        return value.to_pydatetime()
    if hasattr(value, "item"):
        return value.item()
    return value


def write_sheet(content: bytes, sheet: str, header_row: int, table: pd.DataFrame) -> bytes:
    wb = load_workbook(io.BytesIO(content))
    ws = wb[sheet]
    old_last = ws.max_row
    for i, row in enumerate(table.itertuples(index=False), start=header_row + 1):
        for c, value in enumerate(row, start=1):
            ws.cell(i, c).value = _cell_value(value)
    new_last = header_row + len(table)
    if old_last > new_last:  # rows the user deleted
        ws.delete_rows(new_last + 1, old_last - new_last)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# Upload
@st.dialog("Insert Excel")
def insert_excel_dialog() -> None:
    upload = st.file_uploader("Choose an Excel file", type=["xlsx", "xlsm"])
    if upload is None:
        return
    content = upload.getvalue()
    try:
        sheets = load_workbook(io.BytesIO(content), read_only=True).sheetnames
    except Exception as exc:
        st.error(f"Couldn't open {upload.name}: {exc}")
        return
    st.session_state[BOOKING_KEY] = {"name": upload.name, "content": content, "sheets": sheets, "version": 0}
    st.rerun()  # closes the popup


# Page
top_left, top_right = st.columns([4, 1])
with top_left:
    page_header(
        "👖 GAP · Booking",
        f"Logged in to Infor Nexus as <b>{html.escape(session['username'])}</b>",
        GAP_COLOR,
    )
with top_right:
    if st.button("← DPO List", width="stretch"):
        st.switch_page(PAGES["gap_dpo"])

st.write("")
_, mid, _ = st.columns([1, 1, 1])
with mid:
    if st.button("Insert Excel", key="insert_excel", type="primary", width="stretch",
                 icon=":material/upload_file:"):
        insert_excel_dialog()

booking = st.session_state.get(BOOKING_KEY)
if booking:
    st.write("")
    name_col, sheet_col = st.columns([3, 1])
    name_col.markdown(f"**{html.escape(booking['name'])}**")
    sheet = sheet_col.selectbox("Sheet", booking["sheets"], label_visibility="collapsed") \
        if len(booking["sheets"]) > 1 else booking["sheets"][0]

    table, header_row = read_sheet(booking["content"], sheet)
    st.caption("Click a cell to edit it. Add rows at the bottom; select rows on the left to delete them.")
    edited = st.data_editor(
        table,
        num_rows="dynamic",
        hide_index=True,
        width="stretch",
        height=min(38 + 35 * (len(table) + 1), 600),
        key=f"booking_editor_{booking['version']}_{sheet}",
        column_config=_date_columns(table),
    )

    changed = not edited.equals(table)
    save_col, download_col, clear_col = st.columns([1, 1, 1])
    with save_col:
        if st.button("Save", type="primary", width="stretch", disabled=not changed,
                     icon=":material/save:"):
            booking["content"] = write_sheet(booking["content"], sheet, header_row, edited)
            booking["version"] += 1  # fresh editor showing the saved file
            st.session_state["booking_saved"] = True
            st.rerun()
    with download_col:
        st.download_button(
            "Download Excel",
            data=booking["content"],
            file_name=f"{Path(booking['name']).stem}.xlsx",
            mime=XLSX_MIME,
            on_click="ignore",
            width="stretch",
            icon=":material/download:",
            help="Downloads the last saved version.",
        )
    with clear_col:
        if st.button("Remove file", width="stretch", icon=":material/close:"):
            st.session_state.pop(BOOKING_KEY, None)
            st.rerun()

    if changed:
        st.info("You have unsaved changes, click **Save** to keep them.")
    elif st.session_state.pop("booking_saved", False):
        st.success("Saved. Click **Download Excel** to get the file on this PC.")
