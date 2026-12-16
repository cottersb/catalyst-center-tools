"""
Read-only Excel report: Catalyst Center PoE report, switch model, and PSUs.

Runs the built-in Network Devices / PoE report (CSV), waits for it, and writes
.xlsx. Inventory and switch PSUs are read while the report generates. Power
Remaining is inserted after Power Usage(%). Scope defaults to Global.

Examples:
  python power_report.py
  python power_report.py --site "Global/Area/Building"
  python power_report.py -o site_power
"""

import argparse
import re
import sys
from datetime import datetime
from pathlib import Path

import config
from auth import get_token
from device_power import (
    attach_inventory,
    collect_report_context,
    insert_power_remaining,
    parse_csv,
)

try:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment

    HAS_OPENPYXL = True
except ImportError:
    HAS_OPENPYXL = False

# A whole cell: 60, 804.5, -12, or 1,825. Not an IP, a date, or text with units.
_PLAIN_NUMBER = re.compile(r"^-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$")


def _excel_number(value):
    """int or float when the cell is only a number. None for text."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value:
            return None
        if value.is_integer():
            return int(value)
        return value
    text = str(value).strip().replace("\xa0", "")
    if not _PLAIN_NUMBER.fullmatch(text):
        return None
    number = float(text.replace(",", ""))
    if number.is_integer():
        return int(number)
    return number


def _numeric_headers(headers, rows):
    """Headers whose non-empty cells are all plain numbers."""
    numeric = set()
    for header in headers:
        saw_number = False
        numeric_column = True
        for row in rows:
            value = row.get(header, "")
            if value is None or str(value).strip() == "":
                continue
            if _excel_number(value) is None:
                numeric_column = False
                break
            saw_number = True
        if numeric_column and saw_number:
            numeric.add(header)
    return numeric


def _sheet_value(header, raw, numeric_headers):
    if header not in numeric_headers:
        return "" if raw is None else raw
    if raw is None or str(raw).strip() == "":
        return None
    return _excel_number(raw)


def export_xlsx(headers, rows, path):
    """Write rows in header order. Returns False when openpyxl is missing."""
    if not HAS_OPENPYXL:
        return False

    path = Path(path)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "PoE"
    numeric_headers = _numeric_headers(headers, rows)
    sheet.append(list(headers))
    for row in rows:
        sheet.append([
            _sheet_value(header, row.get(header, ""), numeric_headers)
            for header in headers
        ])
    for column_index, header in enumerate(headers, start=1):
        if header not in numeric_headers:
            continue
        for cell in sheet.iter_rows(
            min_row=2,
            min_col=column_index,
            max_col=column_index,
        ):
            value = cell[0].value
            if isinstance(value, float):
                cell[0].number_format = "#,##0.0"
            elif isinstance(value, int) and not isinstance(value, bool):
                cell[0].number_format = "#,##0"

    sheet.freeze_panes = "A2"
    for column in sheet.columns:
        width = 0
        for cell in column:
            lines = str(cell.value or "").splitlines() or [""]
            width = max(width, max(len(line) for line in lines))
        sheet.column_dimensions[column[0].column_letter].width = min(width + 3, 90)

    for row in sheet.iter_rows():
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    workbook.save(path)
    return True


def build_parser():
    parser = argparse.ArgumentParser(
        description=(
            "Run the Catalyst Center PoE report and write Excel with "
            "Power Remaining, switch model, and PSU columns."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  %(prog)s\n"
            "  %(prog)s --site \"Global/Area/Building\"\n"
            "  %(prog)s -o site_power\n"
        ),
    )
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        metavar="NAME",
        help="Output base name without extension (default: switch_power_TIMESTAMP)",
    )
    parser.add_argument(
        "--site",
        default="Global",
        help="Location scope for the PoE report (default: Global)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=600,
        help="Seconds to wait for the report execution (default: 600)",
    )
    config.add_controller_arguments(parser)
    return parser


def _run_one(args, controller, multiple):
    try:
        token = get_token(controller)
    except Exception as e:
        print(f"Error obtaining token: {e}", file=sys.stderr)
        return 1

    try:
        csv_text, columns, devices, psu_cache = collect_report_context(
            token,
            site=args.site,
            timeout=args.timeout,
            controller=controller,
        )
        if isinstance(columns, dict):
            usage_name = columns.get("usage") or ""
            budget_name = columns.get("budget") or ""
            consumed_name = columns.get("consumed") or ""
        else:
            usage_name = columns or ""
            budget_name = ""
            consumed_name = ""
        print(f"Inventory: {len(devices)} device(s)")
        headers, rows = parse_csv(csv_text)
        print(f"PoE report rows: {len(rows)}")
        headers, rows = insert_power_remaining(
            headers,
            rows,
            usage_name=usage_name,
            budget_name=budget_name,
            consumed_name=consumed_name,
        )
        headers, rows = attach_inventory(
            headers, rows, devices, token, psu_cache, controller=controller
        )
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    if not rows:
        print("PoE report returned no rows; nothing to write.")
        return 0

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = config.location_output_base(
        args.output or f"switch_power_{ts}",
        controller,
        multiple,
    )
    path = Path(f"{base}.xlsx")
    if not export_xlsx(headers, rows, path):
        print("openpyxl is required to write the Excel report", file=sys.stderr)
        return 1
    print(f"Wrote {len(rows)} row(s) to {path}")
    return 0


def main(argv=None):
    args = build_parser().parse_args(argv)
    if not HAS_OPENPYXL:
        print("openpyxl is required to write the Excel report", file=sys.stderr)
        return 1
    return config.run_for_controllers(args, _run_one)


if __name__ == "__main__":
    sys.exit(main())
