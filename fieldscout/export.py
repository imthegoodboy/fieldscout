"""Export the ranked prospect list to CSV, a formatted XLSX workbook and Google Sheets.

A row is a plain ``dict`` keyed by :data:`SHEET_COLUMNS`. Unknown keys are ignored
and missing keys become empty cells, so a partially filled row is always safe to
export. Every value is rendered as text except ``Rank`` and ``Score``, which stay
numeric so the spreadsheet can sort and filter on them.

Google Sheets access goes through a service account: the key file path and the
destination sheet come from the environment (see ``.env.example``), never from
code, and are only read when a sheet export is actually requested.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from fieldscout.config import settings

__all__ = ["SHEET_COLUMNS", "export_all", "to_csv", "to_google_sheet", "to_xlsx"]

SHEET_COLUMNS = [
    "Rank", "Company name + website", "Type of business", "City and number of sites",
    "Approx. hands-on workers", "Hands-on work we could record", "Why this company",
    "Person to contact", "Backup contact", "Source", "First channel", "Opening email / DM",
    "Priority", "Checked by you", "Edited by hand",
    # extra columns produced by the agent
    "Score", "Contact email", "Contact phone", "Contact LinkedIn", "Agent verification",
]

COMPANY_COLUMN = "Company name + website"
PRIORITY_COLUMN = "Priority"
NUMERIC_COLUMNS = frozenset({"Rank", "Score"})

PROSPECTS_SHEET = "Prospects"
SUMMARY_SHEET = "Run summary"

# Presentation only — no business data lives here.
_HEADER_FILL = "1F2937"
_HEADER_TEXT = "FFFFFF"
_LINK_TEXT = "0563C1"

# Priority label -> (cell fill, text colour). Matched on the value's lower-case prefix.
_PRIORITY_STYLES: dict[str, tuple[str, str]] = {
    "High": ("C6EFCE", "006100"),   # green
    "Medium": ("FFEB9C", "9C6500"),  # amber
    "Low": ("D9D9D9", "3F3F3F"),    # grey
}

# Column width in characters for Excel; the Sheets API gets pixels instead.
_COLUMN_WIDTHS: dict[str, int] = {
    "Rank": 7,
    COMPANY_COLUMN: 40,
    "Type of business": 26,
    "City and number of sites": 24,
    "Approx. hands-on workers": 14,
    "Hands-on work we could record": 48,
    "Why this company": 48,
    "Person to contact": 28,
    "Backup contact": 24,
    "Source": 24,
    "First channel": 14,
    "Opening email / DM": 60,
    "Priority": 12,
    "Checked by you": 12,
    "Edited by hand": 12,
    "Score": 9,
    "Contact email": 28,
    "Contact phone": 18,
    "Contact LinkedIn": 36,
    "Agent verification": 30,
}
_DEFAULT_WIDTH = 22
_MAX_CELL_CHARS = 32_767  # Excel's hard limit per cell

_SERVICE_ACCOUNT_HELP = """\
Google Sheets export needs a service-account key file, and none exists at:
  {path}

Set it up once:
  1. Create a service account in Google Cloud Console (IAM & Admin > Service accounts).
  2. Enable the "Google Sheets API" and "Google Drive API" for that project.
  3. Create a JSON key for the account and save it to the path above
     (or point GOOGLE_SERVICE_ACCOUNT_FILE in .env at your key file).
  4. Share your spreadsheet with the key's "client_email" as an Editor, or leave
     GOOGLE_SHEET_ID empty and set SHEET_SHARE_WITH so FieldScout can create a
     sheet and share it with you.
"""


# --------------------------------------------------------------------------
# value helpers
# --------------------------------------------------------------------------
def _company(value: Any) -> tuple[str, str]:
    """Split a company cell into ``(name, url)``; a plain string has no url."""
    if isinstance(value, Mapping):
        name = _text(value.get("text")).strip()
        url = _text(value.get("url")).strip()
        return name or url, url
    return _text(value).strip(), ""


def _text(value: Any) -> str:
    """Render any cell value as text. Missing values become an empty string."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (list, tuple, set)):
        return ", ".join(_text(item) for item in value)
    if isinstance(value, Mapping):
        return json.dumps(dict(value), ensure_ascii=False, default=str)
    return str(value)


def _number(value: Any) -> int | float | None:
    """Return a real number for a Rank/Score cell, or ``None`` when it is not one."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    text = str(value).strip()
    try:
        return int(text)
    except ValueError:
        try:
            return float(text)
        except ValueError:
            return None


def _cell_text(row: Mapping[str, Any], column: str) -> str:
    """Text for one cell of ``row``; the company column is reduced to its name."""
    if column == COMPANY_COLUMN:
        return _company(row.get(column))[0]
    return _text(row.get(column))


def _priority_style(value: str) -> tuple[str, str] | None:
    """Fill/font colours for a priority label, tolerant of 'High (72)' style values."""
    key = value.strip().lower()
    for label, colours in _PRIORITY_STYLES.items():
        if key.startswith(label.lower()):
            return colours
    return None


def _clean_xlsx(text: str) -> str:
    """Drop characters Excel cannot store and respect the 32k per-cell limit."""
    return ILLEGAL_CHARACTERS_RE.sub("", text)[:_MAX_CELL_CHARS]


def _summary_pairs(summary: Mapping[str, Any]) -> list[tuple[str, str]]:
    """``(label, value)`` text pairs for a "Run summary" sheet."""
    return [(str(key), _text(value)) for key, value in summary.items()]


def _hex_to_rgb(color: str) -> dict[str, float]:
    """``'C6EFCE'`` -> ``{'red': 0.776, ...}`` as the Sheets API expects it."""
    value = color.lstrip("#")
    return {
        "red": int(value[0:2], 16) / 255,
        "green": int(value[2:4], 16) / 255,
        "blue": int(value[4:6], 16) / 255,
    }


def _pixel_width(chars: int) -> int:
    """Convert an Excel column width in characters to (approximate) pixels."""
    return int(chars * 7 + 5)


# --------------------------------------------------------------------------
# CSV
# --------------------------------------------------------------------------
def to_csv(rows: list[dict], path: Path) -> Path:
    """Write ``rows`` as UTF-8-with-BOM CSV (so Excel opens it correctly).

    The company column is flattened to ``"Name (url)"``; missing keys and missing
    values are written as empty fields. Returns the written path.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    with open(path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(SHEET_COLUMNS)
        for row in rows:
            values: list[str] = []
            for column in SHEET_COLUMNS:
                if column == COMPANY_COLUMN:
                    name, url = _company(row.get(column))
                    values.append(f"{name} ({url})" if name and url else name or url)
                else:
                    values.append(_cell_text(row, column))
            writer.writerow(values)
    return path


# --------------------------------------------------------------------------
# XLSX
# --------------------------------------------------------------------------
def to_xlsx(rows: list[dict], path: Path, title: str, summary: dict | None = None) -> Path:
    """Write a formatted workbook with a "Prospects" sheet and an optional summary.

    The header row is frozen with the first two columns, carries an autofilter,
    wraps its text, and the company column is a real hyperlink. When ``summary``
    is given, a second "Run summary" sheet lists its key/value pairs. ``title``
    becomes the document title and heads that summary sheet.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    workbook = Workbook()
    workbook.properties.title = title
    prospects = workbook.active
    prospects.title = PROSPECTS_SHEET

    _write_xlsx_header(prospects)
    for row_index, row in enumerate(rows, start=2):
        _write_xlsx_row(prospects, row_index, row)
    _finish_xlsx_layout(prospects, len(rows))

    if summary:
        _write_xlsx_summary(workbook, title, summary)

    workbook.save(path)
    return path


def _write_xlsx_header(sheet: Worksheet) -> None:
    """Bold white header labels on a dark fill, centred and wrapped."""
    fill = PatternFill(start_color=_HEADER_FILL, end_color=_HEADER_FILL, fill_type="solid")
    font = Font(bold=True, color=_HEADER_TEXT)
    for index, column in enumerate(SHEET_COLUMNS, start=1):
        cell = sheet.cell(row=1, column=index, value=column)
        cell.fill = fill
        cell.font = font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    sheet.row_dimensions[1].height = 30


def _write_xlsx_row(sheet: Worksheet, row_index: int, row: Mapping[str, Any]) -> None:
    """Write one prospect row: hyperlinked company cell and coloured priority."""
    for index, column in enumerate(SHEET_COLUMNS, start=1):
        cell = sheet.cell(row=row_index, column=index)
        centred = column in NUMERIC_COLUMNS or column == PRIORITY_COLUMN
        cell.alignment = Alignment(wrap_text=True, vertical="top",
                                   horizontal="center" if centred else None)

        if column == COMPANY_COLUMN:
            name, url = _company(row.get(column))
            cell.value = _clean_xlsx(name)
            if url:
                cell.hyperlink = url
                cell.font = Font(color=_LINK_TEXT, underline="single")
        elif column in NUMERIC_COLUMNS:
            number = _number(row.get(column))
            cell.value = number if number is not None else _clean_xlsx(_cell_text(row, column))
            if number is not None:
                cell.number_format = "0.0" if column == "Score" else "0"
        else:
            cell.value = _clean_xlsx(_cell_text(row, column))

        if column == PRIORITY_COLUMN:
            colours = _priority_style(_cell_text(row, column))
            if colours:
                fill_hex, text_hex = colours
                cell.fill = PatternFill(start_color=fill_hex, end_color=fill_hex, fill_type="solid")
                cell.font = Font(color=text_hex, bold=True)


def _finish_xlsx_layout(sheet: Worksheet, data_rows: int) -> None:
    """Freeze the header and first two columns, add the filter and column widths."""
    last_column = get_column_letter(len(SHEET_COLUMNS))
    sheet.freeze_panes = "C2"
    sheet.auto_filter.ref = f"A1:{last_column}{max(data_rows + 1, 1)}"
    for index, column in enumerate(SHEET_COLUMNS, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = _COLUMN_WIDTHS.get(column, _DEFAULT_WIDTH)


def _write_xlsx_summary(workbook: Workbook, title: str, summary: Mapping[str, Any]) -> None:
    """Add the "Run summary" sheet: title, then Metric/Value rows."""
    sheet = workbook.create_sheet(SUMMARY_SHEET)
    header_row = 1
    if title:
        sheet.cell(row=1, column=1, value=title).font = Font(bold=True, size=14)
        header_row = 2

    header_fill = PatternFill(start_color=_HEADER_FILL, end_color=_HEADER_FILL, fill_type="solid")
    for index, label in enumerate(("Metric", "Value"), start=1):
        cell = sheet.cell(row=header_row, column=index, value=label)
        cell.fill = header_fill
        cell.font = Font(bold=True, color=_HEADER_TEXT)
        cell.alignment = Alignment(horizontal="center", vertical="center")

    for offset, (label, value) in enumerate(_summary_pairs(summary), start=1):
        key_cell = sheet.cell(row=header_row + offset, column=1, value=_clean_xlsx(label))
        key_cell.font = Font(bold=True)
        key_cell.alignment = Alignment(vertical="top", wrap_text=True)
        value_cell = sheet.cell(row=header_row + offset, column=2, value=_clean_xlsx(value))
        value_cell.alignment = Alignment(vertical="top", wrap_text=True)

    sheet.column_dimensions["A"].width = 32
    sheet.column_dimensions["B"].width = 90
    sheet.freeze_panes = f"A{header_row + 1}"


# --------------------------------------------------------------------------
# Google Sheets
# --------------------------------------------------------------------------
def to_google_sheet(rows: list[dict], title: str, sheet_id: str | None = None,
                    share_with: str | None = None, service_account_file: Path | None = None,
                    summary: dict | None = None) -> str:
    """Write ``rows`` to the "Prospects" worksheet of a Google Sheet.

    Args:
        rows: prospect rows keyed by :data:`SHEET_COLUMNS`.
        title: name of the spreadsheet created when ``sheet_id`` is not given.
        sheet_id: existing spreadsheet key; defaults to ``GOOGLE_SHEET_ID``.
        share_with: email to share a newly created sheet with; defaults to
            ``SHEET_SHARE_WITH``. Ignored for an existing sheet.
        service_account_file: service-account key; defaults to
            ``GOOGLE_SERVICE_ACCOUNT_FILE`` under the project root.
        summary: optional key/value pairs for an extra "Run summary" worksheet.

    Returns:
        The spreadsheet URL.

    Raises:
        RuntimeError: when the service-account key file is missing or the Google
            libraries are not installed, with setup instructions.
    """
    key_file = (Path(service_account_file) if service_account_file is not None
                else settings.path(settings.env("GOOGLE_SERVICE_ACCOUNT_FILE",
                                               "secrets/service-account.json")))
    if not key_file.exists():
        raise RuntimeError(_SERVICE_ACCOUNT_HELP.format(path=key_file))

    gspread = _require_gspread()
    client = gspread.service_account(filename=str(key_file))

    target = sheet_id or settings.env("GOOGLE_SHEET_ID")
    if target:
        book = client.open_by_key(target)
    else:
        book = client.create(title)
        recipient = share_with or settings.env("SHEET_SHARE_WITH")
        if recipient:
            book.share(recipient, perm_type="user", role="writer", notify=False)

    prospects = _ensure_worksheet(book, PROSPECTS_SHEET, rows_needed=len(rows) + 1)
    prospects.update(
        values=[SHEET_COLUMNS, *[_sheet_row(row) for row in rows]],
        range_name="A1",
        value_input_option="USER_ENTERED",
    )
    book.batch_update({"requests": _prospect_format_requests(prospects.id, len(rows))})

    if summary:
        table, header_index = _summary_table(title, summary)
        sheet = _ensure_worksheet(book, SUMMARY_SHEET, rows_needed=len(table), cols=2)
        sheet.update(values=table, range_name="A1", value_input_option="USER_ENTERED")
        book.batch_update({"requests": _summary_format_requests(sheet.id, len(table), header_index)})

    return book.url


def _require_gspread() -> Any:
    """Import gspread on demand so CSV/XLSX export never needs the Google extras."""
    try:
        import gspread
    except ModuleNotFoundError as exc:  # pragma: no cover - declared dependency
        raise RuntimeError(
            "Google Sheets export needs the 'gspread' and 'google-auth' packages: "
            "pip install gspread google-auth"
        ) from exc
    return gspread


def _ensure_worksheet(book: Any, name: str, rows_needed: int, cols: int | None = None) -> Any:
    """Return the worksheet ``name``, creating it or clearing its old values."""
    gspread = _require_gspread()
    column_count = cols if cols is not None else len(SHEET_COLUMNS)
    try:
        worksheet = book.worksheet(name)
    except gspread.exceptions.WorksheetNotFound:
        return book.add_worksheet(title=name, rows=max(rows_needed, 20), cols=column_count)

    worksheet.clear()
    if worksheet.row_count < rows_needed or worksheet.col_count < column_count:
        worksheet.resize(rows=max(rows_needed, worksheet.row_count),
                         cols=max(column_count, worksheet.col_count))
    return worksheet


def _sheet_row(row: Mapping[str, Any]) -> list[Any]:
    """One row as Sheets API values: numbers stay numeric, company becomes a formula."""
    values: list[Any] = []
    for column in SHEET_COLUMNS:
        if column == COMPANY_COLUMN:
            name, url = _company(row.get(column))
            if name and url:
                values.append(f'=HYPERLINK("{_escape_formula(url)}","{_escape_formula(name)}")')
            else:
                values.append(name or url)
        elif column in NUMERIC_COLUMNS:
            number = _number(row.get(column))
            values.append(number if number is not None else _cell_text(row, column))
        else:
            values.append(_cell_text(row, column))
    return values


def _escape_formula(text: str) -> str:
    """Escape a string for use inside a quoted formula argument."""
    return text.replace('"', '""')


def _summary_table(title: str, summary: Mapping[str, Any]) -> tuple[list[list[str]], int]:
    """Rows for the "Run summary" worksheet plus the index of its header row."""
    table: list[list[str]] = []
    if title:
        table.append([title, ""])
    header_index = len(table)
    table.append(["Metric", "Value"])
    table.extend([label, value] for label, value in _summary_pairs(summary))
    return table, header_index


def _prospect_format_requests(sheet_id: int, data_rows: int) -> list[dict]:
    """batchUpdate requests: frozen bold header, wrapped body, widths, priority colours."""
    column_count = len(SHEET_COLUMNS)
    header_format = {
        "backgroundColor": _hex_to_rgb(_HEADER_FILL),
        "textFormat": {"bold": True, "foregroundColor": _hex_to_rgb(_HEADER_TEXT)},
        "horizontalAlignment": "CENTER",
        "verticalAlignment": "MIDDLE",
        "wrapStrategy": "WRAP",
    }
    requests: list[dict] = [
        {
            "updateSheetProperties": {
                "properties": {
                    "sheetId": sheet_id,
                    "gridProperties": {"frozenRowCount": 1, "frozenColumnCount": 2},
                },
                "fields": "gridProperties.frozenRowCount,gridProperties.frozenColumnCount",
            }
        },
        {
            "repeatCell": {
                "range": {"sheetId": sheet_id, "startRowIndex": 0, "endRowIndex": 1,
                          "startColumnIndex": 0, "endColumnIndex": column_count},
                "cell": {"userEnteredFormat": header_format},
                "fields": ("userEnteredFormat(backgroundColor,textFormat,horizontalAlignment,"
                           "verticalAlignment,wrapStrategy)"),
            }
        },
    ]

    if data_rows:
        requests.append({
            "repeatCell": {
                "range": {"sheetId": sheet_id, "startRowIndex": 1, "endRowIndex": data_rows + 1,
                          "startColumnIndex": 0, "endColumnIndex": column_count},
                "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "TOP"}},
                "fields": "userEnteredFormat(wrapStrategy,verticalAlignment)",
            }
        })

    for index, column in enumerate(SHEET_COLUMNS):
        requests.append({
            "updateDimensionProperties": {
                "range": {"sheetId": sheet_id, "dimension": "COLUMNS",
                          "startIndex": index, "endIndex": index + 1},
                "properties": {"pixelSize": _pixel_width(_COLUMN_WIDTHS.get(column, _DEFAULT_WIDTH))},
                "fields": "pixelSize",
            }
        })

    if data_rows:
        priority_index = SHEET_COLUMNS.index(PRIORITY_COLUMN)
        for position, (label, (fill_hex, text_hex)) in enumerate(_PRIORITY_STYLES.items()):
            requests.append({
                "addConditionalFormatRule": {
                    "rule": {
                        "ranges": [{"sheetId": sheet_id, "startRowIndex": 1, "endRowIndex": data_rows + 1,
                                    "startColumnIndex": priority_index,
                                    "endColumnIndex": priority_index + 1}],
                        "booleanRule": {
                            "condition": {"type": "TEXT_CONTAINS",
                                          "values": [{"userEnteredValue": label}]},
                            "format": {
                                "backgroundColor": _hex_to_rgb(fill_hex),
                                "textFormat": {"foregroundColor": _hex_to_rgb(text_hex), "bold": True},
                            },
                        },
                    },
                    "index": position,
                }
            })
    return requests


def _summary_format_requests(sheet_id: int, table_rows: int, header_index: int) -> list[dict]:
    """batchUpdate requests for the "Run summary" worksheet."""
    requests: list[dict] = [
        {
            "updateSheetProperties": {
                "properties": {"sheetId": sheet_id,
                               "gridProperties": {"frozenRowCount": header_index + 1}},
                "fields": "gridProperties.frozenRowCount",
            }
        },
        {
            "repeatCell": {
                "range": {"sheetId": sheet_id, "startRowIndex": header_index,
                          "endRowIndex": header_index + 1, "startColumnIndex": 0, "endColumnIndex": 2},
                "cell": {"userEnteredFormat": {
                    "backgroundColor": _hex_to_rgb(_HEADER_FILL),
                    "textFormat": {"bold": True, "foregroundColor": _hex_to_rgb(_HEADER_TEXT)},
                    "horizontalAlignment": "CENTER",
                }},
                "fields": "userEnteredFormat(backgroundColor,textFormat,horizontalAlignment)",
            }
        },
        {"updateDimensionProperties": {
            "range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": 0, "endIndex": 1},
            "properties": {"pixelSize": _pixel_width(32)}, "fields": "pixelSize"}},
        {"updateDimensionProperties": {
            "range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": 1, "endIndex": 2},
            "properties": {"pixelSize": _pixel_width(90)}, "fields": "pixelSize"}},
    ]

    if table_rows > header_index + 1:
        requests.append({
            "repeatCell": {
                "range": {"sheetId": sheet_id, "startRowIndex": header_index + 1,
                          "endRowIndex": table_rows, "startColumnIndex": 0, "endColumnIndex": 2},
                "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "TOP"}},
                "fields": "userEnteredFormat(wrapStrategy,verticalAlignment)",
            }
        })

    if header_index:
        requests.append({
            "repeatCell": {
                "range": {"sheetId": sheet_id, "startRowIndex": 0, "endRowIndex": 1,
                          "startColumnIndex": 0, "endColumnIndex": 2},
                "cell": {"userEnteredFormat": {"textFormat": {"bold": True, "fontSize": 14}}},
                "fields": "userEnteredFormat.textFormat",
            }
        })
    return requests


# --------------------------------------------------------------------------
# everything at once
# --------------------------------------------------------------------------
def export_all(rows: list[dict], basename: str, title: str, summary: dict | None = None,
               sheets: bool = False) -> dict:
    """Write ``<export.directory>/<basename>.csv`` and ``.xlsx``, plus a Google Sheet.

    An existing sheet needs ``GOOGLE_SHEET_ID``; otherwise one is created and
    shared with ``SHEET_SHARE_WITH`` when that is set. A sheet failure never
    fails the export: it is reported in ``sheet_error`` and the local files stand.

    Returns:
        ``{"csv", "xlsx", "sheet_url", "sheet_error"}`` — paths as strings.
    """
    directory = settings.path(settings.get("export.directory", "exports"))
    directory.mkdir(parents=True, exist_ok=True)

    csv_path = to_csv(rows, directory / f"{basename}.csv")
    xlsx_path = to_xlsx(rows, directory / f"{basename}.xlsx", title, summary)

    result: dict[str, Any] = {
        "csv": str(csv_path),
        "xlsx": str(xlsx_path),
        "sheet_url": None,
        "sheet_error": None,
    }
    if sheets:
        try:
            provider = settings.get("export.sheets_provider", "auto")
            sa_file = settings.path(settings.env("GOOGLE_SERVICE_ACCOUNT_FILE", "secrets/service-account.json"))
            if provider == "composio" or (provider == "auto" and not sa_file.exists() and settings.env("COMPOSIO_API_KEY")):
                from .sheets_composio import to_google_sheet_composio

                result["sheet_url"] = to_google_sheet_composio(rows, title, summary=summary)
            else:
                result["sheet_url"] = to_google_sheet(rows, title, summary=summary)
        except Exception as exc:  # noqa: BLE001 - the local files must survive any upload problem
            result["sheet_error"] = str(exc)
    return result
