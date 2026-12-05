"""Tests for fieldscout.export: CSV and XLSX output only (Google is never called)."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from fieldscout.export import SHEET_COLUMNS, to_csv, to_google_sheet, to_xlsx

COMPANY_COLUMN = "Company name + website"
PRIORITY_COLUMN = "Priority"


def _sample_rows() -> list[dict]:
    """Two prospects; the second one leaves most keys out on purpose."""
    return [
        {
            "Rank": 1,
            "Company name + website": {"text": "Rapid Repairs", "url": "https://rapid.example.com"},
            "Type of business": "Mobile repair chain",
            "City and number of sites": "Pune, 12 sites",
            "Approx. hands-on workers": "45",
            "Hands-on work we could record": "Replacing screens\nMicro-soldering boards",
            "Why this company": "Multi-branch chain, owner can say yes quickly",
            "Person to contact": "Asha Rao - Founder",
            "Backup contact": "ops@rapid.example.com",
            "Source": "https://rapid.example.com/about",
            "First channel": "Email",
            "Opening email / DM": "Hi Asha,\n\ncould we film a repair?",
            "Priority": "High",
            "Score": 84.5,
            "Contact email": "asha@rapid.example.com",
        },
        {
            "Rank": 2,
            "Company name + website": {"text": "Slow Spanners", "url": ""},
            "Type of business": "Two-wheeler service centre",
            "Opening email / DM": "Hello there",
            "Priority": "Low",
            "Score": 31,
        },
    ]


def _read_csv(path: Path) -> list[dict[str, str]]:
    """Parse the exported CSV into one dict per data row, keyed by column name."""
    with open(path, encoding="utf-8-sig", newline="") as handle:
        table = list(csv.reader(handle))
    assert table[0] == SHEET_COLUMNS
    return [dict(zip(SHEET_COLUMNS, line)) for line in table[1:]]


# --------------------------------------------------------------------------
# CSV
# --------------------------------------------------------------------------
def test_to_csv_header_order_hyperlink_and_bom(tmp_path: Path) -> None:
    path = to_csv(_sample_rows(), tmp_path / "nested" / "prospects.csv")

    assert path.exists()
    assert path.read_bytes().startswith(b"\xef\xbb\xbf"), "UTF-8 BOM keeps Excel happy"

    with open(path, encoding="utf-8-sig", newline="") as handle:
        header = next(csv.reader(handle))
    assert header == SHEET_COLUMNS

    first, second = _read_csv(path)
    assert first["Rank"] == "1"
    assert first[COMPANY_COLUMN] == "Rapid Repairs (https://rapid.example.com)"
    assert first["Score"] == "84.5"
    assert first["Opening email / DM"].startswith("Hi Asha,")
    assert "Micro-soldering boards" in first["Hands-on work we could record"]

    # no url -> just the name; missing keys -> empty fields
    assert second[COMPANY_COLUMN] == "Slow Spanners"
    assert second["Backup contact"] == ""
    assert second["Contact phone"] == ""


def test_to_csv_with_no_rows_writes_only_the_header(tmp_path: Path) -> None:
    path = to_csv([], tmp_path / "empty.csv")
    with open(path, encoding="utf-8-sig", newline="") as handle:
        table = list(csv.reader(handle))
    assert table == [SHEET_COLUMNS]


# --------------------------------------------------------------------------
# XLSX
# --------------------------------------------------------------------------
def test_to_xlsx_header_freeze_filter_and_hyperlink(tmp_path: Path) -> None:
    path = to_xlsx(_sample_rows(), tmp_path / "prospects.xlsx", "FieldScout - Repair - Pune")
    sheet = load_workbook(path)["Prospects"]

    assert [cell.value for cell in sheet[1]] == SHEET_COLUMNS
    for cell in sheet[1]:
        assert cell.font.bold is True
        assert cell.font.color.rgb.endswith("FFFFFF")
        assert cell.fill.start_color.rgb.endswith("1F2937")

    assert sheet.freeze_panes == "C2"
    last_column = get_column_letter(len(SHEET_COLUMNS))
    assert sheet.auto_filter.ref == f"A1:{last_column}3"

    company_column = SHEET_COLUMNS.index(COMPANY_COLUMN) + 1
    company = sheet.cell(row=2, column=company_column)
    assert company.value == "Rapid Repairs"
    assert company.hyperlink is not None
    assert company.hyperlink.target == "https://rapid.example.com"
    assert company.alignment.wrap_text is True

    # numbers stay numeric so the autofilter can sort them
    assert sheet.cell(row=2, column=1).value == 1
    score_column = SHEET_COLUMNS.index("Score") + 1
    assert sheet.cell(row=2, column=score_column).value == pytest.approx(84.5)

    # every column got a sensible width
    for index in range(1, len(SHEET_COLUMNS) + 1):
        width = sheet.column_dimensions[get_column_letter(index)].width
        assert width is not None and width > 0

    # a row without a url is plain text, not a broken link
    assert sheet.cell(row=3, column=company_column).hyperlink is None


def test_to_xlsx_priority_colours(tmp_path: Path) -> None:
    path = to_xlsx(_sample_rows(), tmp_path / "prospects.xlsx", "FieldScout - Repair - Pune")
    sheet = load_workbook(path)["Prospects"]
    priority_column = SHEET_COLUMNS.index(PRIORITY_COLUMN) + 1

    assert "C6EFCE" in sheet.cell(row=2, column=priority_column).fill.start_color.rgb  # High
    assert "D9D9D9" in sheet.cell(row=3, column=priority_column).fill.start_color.rgb  # Low


def test_to_xlsx_summary_sheet(tmp_path: Path) -> None:
    summary = {"Industry": "Repair and Servicing", "City": "Pune", "Rows exported": 2}
    path = to_xlsx(_sample_rows(), tmp_path / "prospects.xlsx", "FieldScout - Repair - Pune", summary)

    workbook = load_workbook(path)
    assert workbook.sheetnames == ["Prospects", "Run summary"]

    sheet = workbook["Run summary"]
    assert sheet["A1"].value == "FieldScout - Repair - Pune"
    assert (sheet["A2"].value, sheet["B2"].value) == ("Metric", "Value")
    pairs = {(row[0].value, row[1].value) for row in sheet.iter_rows(min_row=3)}
    assert pairs == {(key, str(value)) for key, value in summary.items()}


# --------------------------------------------------------------------------
# Google Sheets: setup errors only, nothing is sent to Google
# --------------------------------------------------------------------------
def test_to_google_sheet_without_key_file_gives_setup_instructions(tmp_path: Path) -> None:
    missing = tmp_path / "no-service-account.json"

    with pytest.raises(RuntimeError) as error:
        to_google_sheet(_sample_rows(), "FieldScout test", service_account_file=missing)

    message = str(error.value)
    assert str(missing) in message
    assert "service-account" in message.lower()
    assert "GOOGLE_SERVICE_ACCOUNT_FILE" in message
