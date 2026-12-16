from openpyxl import Workbook

from excel_util import finish_sheet, fit_columns, put_cell, solid_fill, write_table


def test_put_cell_keeps_formula_like_text_as_text():
    sheet = Workbook().active
    cell = put_cell(sheet, 1, 1, "=1+1")
    assert cell.value == "=1+1"
    assert cell.data_type == "s"
    assert put_cell(sheet, 1, 2, 5).value == 5
    assert put_cell(sheet, 1, 3, None).value == ""
    assert put_cell(sheet, 1, 4, True).value == "True"


def test_write_table_applies_fills_to_the_named_column():
    sheet = Workbook().active
    green = solid_fill("C6EFCE")
    write_table(
        sheet,
        ["Name", "Status"],
        [["a", "PASS"], ["b", "FAIL"]],
        fills={2: lambda value: green if value == "PASS" else None},
    )
    assert [c.value for c in sheet[1]] == ["Name", "Status"]
    assert sheet.cell(2, 2).fill.start_color.rgb.endswith("C6EFCE")
    assert sheet.cell(3, 2).fill.fill_type is None


def test_fit_columns_uses_the_longest_line_within_the_limits():
    sheet = Workbook().active
    sheet.append(["short", "line one\nline number two is longer", "x" * 200])
    fit_columns(sheet, max_width=40, min_width=10)
    widths = [sheet.column_dimensions[letter].width for letter in "ABC"]
    assert widths == [10, len("line number two is longer") + 3, 40]


def test_finish_sheet_freezes_below_the_header_and_after_the_first_column():
    sheet = Workbook().active
    sheet.append(["Setting", "Value"])
    sheet.append(["ntp", "a"])
    finish_sheet(sheet)
    assert sheet.freeze_panes == "B2"
    assert sheet["A1"].font.bold
