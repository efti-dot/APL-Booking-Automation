import base64
import html
import io
import zipfile
from copy import copy
from numbers import Integral
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import streamlit as st
from openpyxl import load_workbook

from excel_prep.tradeflow.hs_lookup import TradeflowError, fetch_hs_codes
from frontend.auth import require_login
from frontend.components import GAP_COLOR, PAGES, inject_css, page_header

BOOKING_KEY = "gap_booking_excel"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
HEADER_SCAN_ROWS = 20
HS_RESULT_KEY = "gap_booking_hs_result"
MODE_KEY = "gap_booking_mode"
EDIT_MODE, SELECT_MODE = "Edit", "Select rows"
CUSTOMS_HEADERS = ("customs code", "custom code", "hs code")
STYLE_HEADERS = ("style#", "style", "style no")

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


def _empty_cell(value) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        text = value.strip()
        return text == "" or text.startswith("=")
    return False


def read_sheet(content: bytes, sheet: str) -> tuple[pd.DataFrame, int, list[int]]:
    ws = load_workbook(io.BytesIO(content))[sheet]
    header_row = _header_row(ws)
    names = _headers(ws, header_row)
    rows, sources = [], []
    for r in range(header_row + 1, ws.max_row + 1):
        row = [ws.cell(r, c).value for c in range(1, len(names) + 1)]
        if not all(_empty_cell(v) for v in row):  # skip blank rows
            rows.append(row)
            sources.append(r)
    columns = list(zip(*rows)) if rows else [[] for _ in names]
    return pd.DataFrame({n: _column(list(v)) for n, v in zip(names, columns)}), header_row, sources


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


def write_sheet(content: bytes, sheet: str, header_row: int, table: pd.DataFrame, sources: list[int]) -> bytes:
    wb = load_workbook(io.BytesIO(content))
    ws = wb[sheet]
    width = max(ws.max_column, len(table.columns))
    old_last = ws.max_row
    looks = {
        r: [(copy(ws.cell(r, c)._style), copy(ws.cell(r, c).hyperlink)) for c in range(1, width + 1)]
        for r in sources
    }
    for r in range(header_row + 1, old_last + 1):
        for c in range(1, width + 1):
            ws.cell(r, c).hyperlink = None

    for out_row, (label, row) in enumerate(zip(table.index, table.itertuples(index=False)),
                                           start=header_row + 1):
        source = sources[int(label)] if isinstance(label, Integral) and 0 <= label < len(sources) else None
        for c in range(1, width + 1):
            cell = ws.cell(out_row, c)
            if source is not None:
                style, link = looks[source][c - 1]
                cell._style = copy(style)
                if link is not None:
                    cell.hyperlink = link
            cell.value = _cell_value(row[c - 1]) if c <= len(row) else None
    new_last = header_row + len(table)
    if old_last > new_last:
        ws.delete_rows(new_last + 1, old_last - new_last)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# HS codes
def _find(table: pd.DataFrame, names: tuple[str, ...]) -> str | None:
    for col in table.columns:
        if " ".join(str(col).replace("_", " ").split()).lower() in names:
            return col
    return None


def _blank(value) -> bool:
    return value is None or value is pd.NA or (isinstance(value, float) and pd.isna(value)) \
        or str(value).strip() == ""


def _style_text(value) -> str:
    if _blank(value):
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def apply_hs_codes(table: pd.DataFrame, rows: list[int], customs: str, style: str, codes: dict[str, str]) -> tuple[pd.DataFrame, int]:
    table = table.copy()
    if pd.api.types.is_numeric_dtype(table[customs]) and any(
            not c.isdigit() or c.startswith("0") for c in codes.values()):
        table[customs] = table[customs].astype("string")
    numeric = pd.api.types.is_numeric_dtype(table[customs])
    filled = 0
    for i in rows:
        code = codes.get(_style_text(table.at[i, style]))
        if code:
            table.at[i, customs] = int(code) if numeric else code
            filled += 1
    return table, filled


def _thumbnail(shot: bytes | None) -> str | None:
    if not shot:
        return None
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(shot))
        img = img.crop((0, 0, img.width, min(img.height, int(img.width * 0.75))))  # top of the page
        img.thumbnail((240, 180))
        out = io.BytesIO()
        img.convert("RGB").save(out, "JPEG", quality=70)
        return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()
    except Exception:
        return None


def _results_zip(lookups: list[dict]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        summary = []
        for row in lookups:
            style = "".join(ch for ch in row["Style#"] if ch.isalnum()) or "style"
            summary.append(f"{row['Style#']}\t{row['HS Code']}\t{row['Note']}")
            if row.get("shot"):
                zf.writestr(f"{style}.jpg", row["shot"])
            if row.get("html"):
                zf.writestr(f"{style}.html", row["html"])
        zf.writestr("results.txt", "Style#\tHS Code\tNote\n" + "\n".join(summary))
    return out.getvalue()


def show_hs_results(lookups: list[dict]) -> None:
    st.caption("Click a row to see the Tradeflow page.")
    event = st.dataframe(
        [{k: row[k] for k in ("Style#", "HS Code", "Note", "Page")} for row in lookups],
        hide_index=True,
        width="stretch",
        row_height=70,
        column_config={
            "Page": st.column_config.ImageColumn("Tradeflow page", width="small"),
            "Note": st.column_config.TextColumn(width="large"),
        },
        on_select="rerun",
        selection_mode="single-row",
        key="hs_results_table",
    )
    st.download_button(
        "Download troubleshooting file",
        data=_results_zip(lookups),
        file_name="tradeflow_results.zip",
        mime="application/zip",
        on_click="ignore",
        icon=":material/bug_report:",
        help="Screenshot + HTML of each Tradeflow result page. Send it to whoever maintains this app.",
    )
    picked = event.selection.rows
    if picked:
        row = lookups[picked[0]]
        if row["shot"]:
            st.image(row["shot"], caption=f"Tradeflow page for Style# {row['Style#']}")
        else:
            st.info("No screenshot was taken for this Style#.")


@st.dialog("Get HS Code from Tradeflow")
def get_hs_code_dialog(edited: pd.DataFrame, rows: list[int], customs: str, style: str,
                       sheet: str, header_row: int, sources: list[int]) -> None:
    styles = list(dict.fromkeys(s for s in (_style_text(edited.at[i, style]) for i in rows) if s))
    st.caption(f"{len(rows)} row(s) selected · {len(styles)} Style# to look up on Tradeflow.")
    with st.form("tradeflow_login", border=False):
        username = st.text_input("Tradeflow ID", autocomplete="username")
        password = st.text_input("Password", type="password", autocomplete="current-password")
        start = st.form_submit_button("Start", type="primary", width="stretch")
    if not start:
        return
    if not styles:
        st.error("The selected rows have no Style#.")
        return

    bar = st.progress(0.0, text="Logging in to Tradeflow…")
    st.caption("Each Style# is searched on Tradeflow one by one — please keep this tab open.")

    def on_style(done: int, total: int, style_no: str) -> None:
        if style_no:
            bar.progress(done / total, text=f"Searching Style# {style_no} ({done + 1} of {total})")

    try:
        found = fetch_hs_codes(username.strip(), password, styles, progress=on_style)
    except TradeflowError as exc:
        bar.empty()
        st.error(str(exc))
        if exc.screenshot:
            with st.expander("What Tradeflow showed"):
                st.image(exc.screenshot)
        if exc.debug_zip:
            st.download_button(
                "Download troubleshooting file",
                data=exc.debug_zip,
                file_name="tradeflow_debug.zip",
                mime="application/zip",
                on_click="ignore",
                icon=":material/bug_report:",
                help="Screenshot + HTML of the Tradeflow page where it stopped. "
                     "Send it to whoever maintains this app.",
            )
        return

    codes = {s: r.hs_code for s, r in found.items() if r.hs_code}
    updated, filled = apply_hs_codes(edited, rows, customs, style, codes)
    booking = st.session_state[BOOKING_KEY]
    booking["content"] = write_sheet(booking["content"], sheet, header_row, updated, sources)
    booking["version"] += 1
    booking["tick_missing"] = False
    st.session_state[HS_RESULT_KEY] = {
        "filled": filled,
        "rows": len(rows),
        "lookups": [{"Style#": s, "HS Code": r.hs_code or "—", "Note": r.note, "shot": r.screenshot, "html": r.page_html,
                     "Page": _thumbnail(r.screenshot)} for s, r in found.items()],
    }
    st.rerun()  # closes the popup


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
    st.session_state.pop(HS_RESULT_KEY, None)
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
booking = st.session_state.get(BOOKING_KEY)
if booking:
    insert_slot, missing_slot, hs_slot, save_slot, download_slot, remove_slot = st.columns(6)
    messages = st.container()
else:
    _, insert_slot, _ = st.columns([1, 1, 1])
with insert_slot:
    if st.button("Insert Excel", key="insert_excel", type="primary", width="stretch",
                 icon=":material/upload_file:", help="Upload an Excel (replaces the one shown)"):
        insert_excel_dialog()

if booking:
    st.write("")
    name_col, sheet_col = st.columns([3, 1])
    name_col.markdown(f"**{html.escape(booking['name'])}**")
    sheet = sheet_col.selectbox("Sheet", booking["sheets"], label_visibility="collapsed") \
        if len(booking["sheets"]) > 1 else booking["sheets"][0]

    table, header_row, sources = read_sheet(booking["content"], sheet)
    customs_col, style_col = _find(table, CUSTOMS_HEADERS), _find(table, STYLE_HEADERS)
    hs_ready = customs_col is not None and style_col is not None
    editor_key = f"booking_editor_{booking['version']}_{sheet}"
    pending = st.session_state.get(editor_key) or {}
    unsaved = any(pending.get(k) for k in ("edited_rows", "added_rows", "deleted_rows"))

    if booking.pop("switch_to_select", False):
        st.session_state[MODE_KEY] = SELECT_MODE
    mode = st.segmented_control(
        "Table mode", [EDIT_MODE, SELECT_MODE], default=EDIT_MODE, required=True,
        key=MODE_KEY, label_visibility="collapsed", disabled=unsaved,
        help="Save your changes before switching to Select rows." if unsaved else None,
    )
    height = min(38 + 35 * (len(table) + 1), 600)
    picked: list[int] = []
    if mode == SELECT_MODE:
        st.caption("Tick the boxes on the left of the rows whose Customs Code is missing, "
                   "then click **Get HS Code**.")
        default = None
        if booking.get("tick_missing") and customs_col:
            default = {"selection": {"rows": [i for i, v in enumerate(table[customs_col]) if _blank(v)],
                                     "columns": []}}
        event = st.dataframe(
            table,
            hide_index=True,
            width="stretch",
            height=height,
            key=f"booking_select_{booking['version']}_{sheet}_{bool(default)}",
            column_config=_date_columns(table),
            on_select="rerun",
            selection_mode="multi-row",
            selection_default=default,
        )
        picked = list(event.selection.rows)
        edited_data = table
    else:
        st.caption("Click a cell to edit it. Add rows at the bottom; select rows on the left to delete them.")
        edited_data = st.data_editor(
            table,
            num_rows="dynamic",
            hide_index=True,
            width="stretch",
            height=height,
            key=editor_key,
            column_config=_date_columns(table),
        )
    changed = not edited_data.equals(table)

    with missing_slot:
        if st.button("Select missing", width="stretch", disabled=not hs_ready or changed,
                     icon=":material/checklist:", help="Select every row whose Customs Code is empty"):
            booking["tick_missing"] = True
            booking["version"] += 1
            booking["switch_to_select"] = True
            st.rerun()
    with hs_slot:
        if st.button("Get HS Code", type="primary", width="stretch", disabled=not hs_ready,
                     icon=":material/travel_explore:",
                     help="Look up the selected rows' HS codes on Tradeflow" if hs_ready
                     else "This sheet needs a 'Customs Code' and a 'Style#' column."):
            if mode != SELECT_MODE:
                st.toast(f"Switch the table to **{SELECT_MODE}** and tick the rows first.")
            elif not picked:
                st.toast("Tick at least one row first.")
            else:
                get_hs_code_dialog(table, picked, customs_col, style_col, sheet, header_row, sources)
    with save_slot:
        if st.button("Save", type="primary", width="stretch", disabled=not changed,
                     icon=":material/save:", help="Keep your edits in the Excel"):
            booking["content"] = write_sheet(booking["content"], sheet, header_row, edited_data, sources)
            booking["version"] += 1
            st.session_state["booking_saved"] = True
            st.rerun()
    with download_slot:
        st.download_button(
            "Download",
            data=booking["content"],
            file_name=f"{Path(booking['name']).stem}.xlsx",
            mime=XLSX_MIME,
            on_click="ignore",
            width="stretch",
            icon=":material/download:",
            help="Downloads the last saved version of the Excel.",
        )
    with remove_slot:
        if st.button("Remove", width="stretch", icon=":material/close:", help="Close this Excel"):
            st.session_state.pop(BOOKING_KEY, None)
            st.session_state.pop(HS_RESULT_KEY, None)
            st.rerun()

    with messages:
        hs_result = st.session_state.get(HS_RESULT_KEY)
        if hs_result:
            st.success(f"Tradeflow: HS code filled for **{hs_result['filled']} of {hs_result['rows']}** "
                       "selected row(s) and saved. Click **Download** to get the file.")
            with st.expander(f"Tradeflow results ({len(hs_result['lookups'])} Style#)"):
                show_hs_results(hs_result["lookups"])
        if changed:
            st.info("You have unsaved changes — click **Save** to keep them.")
        elif st.session_state.pop("booking_saved", False):
            st.success("Saved. Click **Download** to get the file on this PC.")
