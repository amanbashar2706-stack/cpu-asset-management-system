"""
Excel-backed data access layer for the asset dashboard.

Everything lives in the same workbook (config.EXCEL_FILE):
  - Sheet1    : the asset list (with a stable "ID" column added automatically)
  - History   : an append-only log of every "Added" / "Edited" action

No separate database is used, per project preference - the Excel file
remains the single source of truth.
"""

import openpyxl
from datetime import datetime

from config import EXCEL_FILE

HISTORY_SHEET = "History"
HISTORY_COLUMNS = ["Timestamp", "Asset ID", "S/NO", "Action", "Field", "Old Value", "New Value"]

# The asset fields, in the order they should appear (after ID) in Sheet1.
ASSET_FIELDS = ["LINE", "STATION", "MODEL", "S/NO", "DOE", "HOSTNAME", "I.P ADDRESS", "MAC ADDRESS"]


# ---------------------------------------------------------------- helpers --

def _load_wb():
    return openpyxl.load_workbook(EXCEL_FILE)


def _to_datetime(value):
    """Best-effort conversion of a cell/form value into a datetime (or None)."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    for fmt in ("%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(str(value), fmt)
        except ValueError:
            continue
    return None


def format_date(value):
    """Display format: dd-mm-yyyy"""
    d = _to_datetime(value)
    return d.strftime("%d-%m-%Y") if d else ""


def format_date_input(value):
    """HTML <input type="date"> format: yyyy-mm-dd"""
    d = _to_datetime(value)
    return d.strftime("%Y-%m-%d") if d else ""


def compute_warranty_status(doe_value):
    doe = _to_datetime(doe_value)
    if doe is None:
        return "Unknown"
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    days_left = (doe - today).days
    if days_left < 0:
        return "Expired"
    elif days_left <= 30:
        return "Expiring Soon"
    return "Active"


# ------------------------------------------------------------- migrations --

def ensure_schema():
    """Idempotent: adds the ID column and History sheet if they don't exist yet."""
    wb = _load_wb()
    ws = wb.active
    headers = [c.value for c in ws[1]]
    changed = False

    if not headers or headers[0] != "ID":
        ws.insert_cols(1)
        ws.cell(row=1, column=1, value="ID")
        next_id = 1
        for row in range(2, ws.max_row + 1):
            # skip fully blank rows
            if all(ws.cell(row=row, column=c).value in (None, "") for c in range(2, ws.max_column + 1)):
                continue
            ws.cell(row=row, column=1, value=next_id)
            next_id += 1
        changed = True

    if HISTORY_SHEET not in wb.sheetnames:
        hs = wb.create_sheet(HISTORY_SHEET)
        hs.append(HISTORY_COLUMNS)
        changed = True

    if changed:
        wb.save(EXCEL_FILE)

        # Log the initial import so the audit trail isn't empty for pre-existing rows.
        wb2 = _load_wb()
        ws2 = wb2.active
        headers2 = [c.value for c in ws2[1]]
        s_no_idx = headers2.index("S/NO")
        hs2 = wb2[HISTORY_SHEET]
        existing_logged = {row[1] for row in hs2.iter_rows(min_row=2, values_only=True) if row and row[1] is not None}
        for row in range(2, ws2.max_row + 1):
            asset_id = ws2.cell(row=row, column=1).value
            if asset_id is None or asset_id in existing_logged:
                continue
            s_no = ws2.cell(row=row, column=s_no_idx + 1).value
            hs2.append([datetime.now().strftime("%Y-%m-%d %H:%M:%S"), asset_id, s_no, "Imported", None, None, None])
        wb2.save(EXCEL_FILE)


# ----------------------------------------------------------------- reads --

def get_assets():
    wb = _load_wb()
    ws = wb.active
    headers = [c.value for c in ws[1]]
    assets = []
    for row in ws.iter_rows(min_row=2, values_only=False):
        if row[0].value is None:
            continue
        d = {headers[i]: row[i].value for i in range(len(headers))}
        assets.append(d)
    return assets


def get_asset(asset_id):
    for a in get_assets():
        if a.get("ID") == asset_id:
            return a
    return None


def get_history(asset_id=None):
    wb = _load_wb()
    if HISTORY_SHEET not in wb.sheetnames:
        return []
    hs = wb[HISTORY_SHEET]
    rows = []
    for row in hs.iter_rows(min_row=2, values_only=True):
        if row[0] is None:
            continue
        entry = dict(zip(HISTORY_COLUMNS, row))
        if asset_id is None or entry.get("Asset ID") == asset_id:
            rows.append(entry)
    rows.reverse()  # most recent first
    return rows


# ---------------------------------------------------------------- writes --

def log_history(asset_id, s_no, action, field, old_value, new_value):
    wb = _load_wb()
    if HISTORY_SHEET not in wb.sheetnames:
        hs = wb.create_sheet(HISTORY_SHEET)
        hs.append(HISTORY_COLUMNS)
    else:
        hs = wb[HISTORY_SHEET]
    hs.append([datetime.now().strftime("%Y-%m-%d %H:%M:%S"), asset_id, s_no, action, field, old_value, new_value])
    wb.save(EXCEL_FILE)


def add_asset(data):
    """data: dict keyed by ASSET_FIELDS. Returns the new asset's ID."""
    wb = _load_wb()
    ws = wb.active
    headers = [c.value for c in ws[1]]

    existing_ids = [ws.cell(row=r, column=1).value for r in range(2, ws.max_row + 1)
                     if ws.cell(row=r, column=1).value is not None]
    next_id = (max(existing_ids) + 1) if existing_ids else 1

    row_values = [next_id]
    for header in headers[1:]:
        val = data.get(header, "")
        if header == "DOE":
            val = _to_datetime(val)
        row_values.append(val)
    ws.append(row_values)
    wb.save(EXCEL_FILE)

    log_history(next_id, data.get("S/NO", ""), "Added", None, None, None)
    return next_id


def update_asset(asset_id, new_data):
    """Updates only the fields that actually changed, logging one History row per field.
    Returns the number of fields changed."""
    wb = _load_wb()
    ws = wb.active
    headers = [c.value for c in ws[1]]

    target_row = None
    for r in range(2, ws.max_row + 1):
        if ws.cell(row=r, column=1).value == asset_id:
            target_row = r
            break
    if target_row is None:
        raise ValueError(f"Asset #{asset_id} not found")

    s_no_col = headers.index("S/NO") + 1
    s_no_value = ws.cell(row=target_row, column=s_no_col).value

    changes = []
    for header in ASSET_FIELDS:
        col_idx = headers.index(header) + 1
        old_cell_val = ws.cell(row=target_row, column=col_idx).value
        if header not in new_data:
            continue
        raw_new_val = new_data[header]

        if header == "DOE":
            new_cell_val = _to_datetime(raw_new_val)
            old_display = format_date(old_cell_val)
            new_display = format_date(new_cell_val)
        else:
            new_cell_val = raw_new_val
            old_display = "" if old_cell_val is None else str(old_cell_val)
            new_display = "" if new_cell_val is None else str(new_cell_val)

        if old_display != new_display:
            ws.cell(row=target_row, column=col_idx, value=new_cell_val)
            changes.append((header, old_display, new_display))

    if changes:
        wb.save(EXCEL_FILE)
        for field, old_v, new_v in changes:
            log_history(asset_id, s_no_value, "Edited", field, old_v, new_v)

    return len(changes)
