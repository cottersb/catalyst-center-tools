"""
Shared openpyxl access and sheet helpers for the Excel exports.

openpyxl is optional at import time: HAS_OPENPYXL tells the tools whether they
can write a workbook, and the names below are None when it is missing. Library
module: prints nothing on its own.
"""

from functools import lru_cache

try:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    HAS_OPENPYXL = True
except ImportError:
    Workbook = Alignment = Font = PatternFill = None
    HAS_OPENPYXL = False

MISSING_MESSAGE = "openpyxl is required to write the Excel report"


@lru_cache(maxsize=None)
def solid_fill(color):
    """Solid cell fill for a hex colour such as "C6EFCE"."""
    return PatternFill("solid", start_color=color, end_color=color)


def put_cell(sheet, row, column, value):
    """Set a cell. Text is stored as text, so a value like "=1+1" is not a formula."""
    cell = sheet.cell(row=row, column=column)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        cell.value = value
    else:
        cell.value = "" if value is None else str(value)
        cell.data_type = "s"
    return cell


def write_table(sheet, headers, rows, *, fills=None):
    """
    Header row, then one row per entry of rows. fills maps a 1-based column to a
    function from the cell value to a fill (or None), for status columns.
    """
    for column, header in enumerate(headers, start=1):
        put_cell(sheet, 1, column, header)
    for row, values in enumerate(rows, start=2):
        for column, value in enumerate(values, start=1):
            cell = put_cell(sheet, row, column, value)
            fill_for = (fills or {}).get(column)
            fill = fill_for(value) if fill_for else None
            if fill is not None:
                cell.fill = fill


def fit_columns(sheet, *, max_width, min_width=0, padding=3):
    """Width each column to its longest line (plus padding), within the limits."""
    for column in sheet.columns:
        longest = 0
        for cell in column:
            lines = str(cell.value or "").splitlines() or [""]
            longest = max(longest, max(len(line) for line in lines))
        width = min(max(longest + padding, min_width), max_width)
        sheet.column_dimensions[column[0].column_letter].width = width


def wrap_cells(sheet):
    """Top-align every cell and wrap long text."""
    for row in sheet.iter_rows():
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)


def finish_sheet(sheet, header_rows=1):
    """Audit table layout: bold header, frozen header and first column, fitted widths, wrapped text."""
    for cell in sheet[header_rows]:
        cell.font = Font(bold=True)
    sheet.freeze_panes = sheet.cell(row=header_rows + 1, column=2)
    fit_columns(sheet, max_width=70, min_width=8)
    wrap_cells(sheet)
