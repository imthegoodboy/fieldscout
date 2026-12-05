"""Google Sheets export through Composio — no Google Cloud project or service account needed.

Connect once with `fieldscout connect-sheets` (approve Google Sheets access in the browser). The sheet is
created in your own Google Drive, so you can share it with "anyone with the link" from Sheets as usual.
"""
from __future__ import annotations

from typing import Any

from .config import settings
from .export import SHEET_COLUMNS, _sheet_row, _summary_table
from .outreach.email import _find

TOOLS = {
    "create": "GOOGLESHEETS_CREATE_GOOGLE_SHEET1",
    "write": "GOOGLESHEETS_BATCH_UPDATE",
    "format": "GOOGLESHEETS_FORMAT_CELL",
    "properties": "GOOGLESHEETS_UPDATE_SHEET_PROPERTIES",
    "add_sheet": "GOOGLESHEETS_ADD_SHEET",
    "clear": "GOOGLESHEETS_CLEAR_VALUES",
}


class SheetsError(RuntimeError):
    pass


class ComposioSheets:
    def __init__(self) -> None:
        from composio import Composio

        if not settings.env("COMPOSIO_API_KEY"):
            raise SheetsError("COMPOSIO_API_KEY is not set.")
        self.c = Composio(api_key=settings.env("COMPOSIO_API_KEY"))
        self.user_id = settings.env("COMPOSIO_USER_ID", "fieldscout-default")
        self.account_id = settings.env("COMPOSIO_SHEETS_ACCOUNT_ID")
        self.tools = {**TOOLS, **(settings.get("composio.sheets_tools", {}) or {})}

    def run(self, key: str, args: dict) -> Any:
        kwargs: dict[str, Any] = {"user_id": self.user_id, "dangerously_skip_version_check": True}
        if self.account_id:
            kwargs["connected_account_id"] = self.account_id
        res = self.c.tools.execute(self.tools[key], args, **kwargs)
        res = dict(res) if not isinstance(res, dict) else res
        if not res.get("successful", True) or res.get("error"):
            err = str(res.get("error"))
            if "connected account" in err.lower() or "no connection" in err.lower():
                err += " — run `fieldscout connect-sheets` once to connect Google Sheets."
            raise SheetsError(f"{self.tools[key]}: {err}")
        return res.get("data") or {}


def to_google_sheet_composio(rows: list[dict], title: str, summary: dict | None = None, sheet_id: str | None = None) -> str:
    gs = ComposioSheets()
    sheet_id = sheet_id or settings.env("GOOGLE_SHEET_ID")
    tab = "Prospects"
    if not sheet_id:
        data = gs.run("create", {"title": title})
        sheet_id = _find(data, "spreadsheetId", "spreadsheet_id", "id")
        if not sheet_id:
            raise SheetsError(f"Sheet created but no id returned: {str(data)[:200]}")
        # A new spreadsheet has one tab with id 0: rename it and freeze the header + company columns.
        gs.run("properties", {"spreadsheetId": sheet_id, "updateSheetProperties": {
            "properties": {"sheetId": 0, "title": tab, "gridProperties": {"frozenRowCount": 1, "frozenColumnCount": 2}},
            "fields": "title,gridProperties.frozenRowCount,gridProperties.frozenColumnCount"}})
    else:
        try:
            gs.run("clear", {"spreadsheet_id": sheet_id, "range": f"{tab}!A1:Z2000"})
        except SheetsError:
            gs.run("add_sheet", {"spreadsheet_id": sheet_id, "title": tab, "force_unique": False})
    values = [list(SHEET_COLUMNS)] + [_sheet_row(r) for r in rows]
    gs.run("write", {"spreadsheet_id": sheet_id, "sheet_name": tab, "values": values,
                     "value_input_option": "USER_ENTERED", "first_cell_location": "A1"})
    last_col = chr(ord("A") + len(SHEET_COLUMNS) - 1)
    try:  # cosmetic: a failure here must not lose the data that was written
        gs.run("format", {"spreadsheet_id": sheet_id, "sheet_name": tab, "range": f"A1:{last_col}1", "bold": True,
                          "red": 0.09, "green": 0.13, "blue": 0.17, "text_color": "FFFFFF"})
    except SheetsError:
        pass
    if summary:
        table, _ = _summary_table(title, summary)
        try:
            gs.run("add_sheet", {"spreadsheet_id": sheet_id, "title": "Run summary", "force_unique": False})
        except SheetsError:
            pass  # already exists
        gs.run("write", {"spreadsheet_id": sheet_id, "sheet_name": "Run summary", "values": table,
                         "value_input_option": "USER_ENTERED", "first_cell_location": "A1"})
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit"


def connect_sheets(timeout_s: int = 300) -> str:
    """Create a Composio Connect Link for Google Sheets and wait for the user to approve it."""
    from composio import Composio

    c = Composio(api_key=settings.env("COMPOSIO_API_KEY"))
    user_id = settings.env("COMPOSIO_USER_ID", "fieldscout-default")
    auth_config_id = c.toolkits._get_auth_config_id("googlesheets")
    req = c.connected_accounts.link(user_id=user_id, auth_config_id=auth_config_id, allow_multiple=True)
    url = getattr(req, "redirect_url", None) or getattr(req, "redirectUrl", None)
    print(f"\nOpen this link and allow Google Sheets access:\n  {url}\n", flush=True)
    try:
        import webbrowser

        webbrowser.open(url)
    except Exception:
        pass
    acct = req.wait_for_connection(timeout=timeout_s)
    return getattr(acct, "id", "") or ""
