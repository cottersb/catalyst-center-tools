"""Excel reports for the settings audit (per site, and across controllers)."""

from datetime import datetime
from pathlib import Path

from audit_engine import ERROR, FAIL, NA, PASS, site_type
import audit_rules
from audit_rules import describe_rules

try:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    HAS_OPENPYXL = True
except ImportError:
    HAS_OPENPYXL = False

_FILLS = {}
_COLORS = {PASS: "C6EFCE", FAIL: "FFC7CE", ERROR: "FFEB9C", NA: "D9D9D9"}


def _fill(status):
    if status not in _FILLS and status in _COLORS:
        _FILLS[status] = PatternFill("solid", start_color=_COLORS[status], end_color=_COLORS[status])
    return _FILLS.get(status)


def _put(sheet, row, column, value):
    """Set a cell. Text is stored as text, so a value like "=1+1" is not a formula."""
    cell = sheet.cell(row=row, column=column)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        cell.value = value
    else:
        cell.value = "" if value is None else str(value)
        cell.data_type = "s"
    return cell


def _finish(sheet, header_rows=1):
    for cell in sheet[header_rows]:
        cell.font = Font(bold=True)
    sheet.freeze_panes = sheet.cell(row=header_rows + 1, column=2)
    for column in sheet.columns:
        longest = 0
        for cell in column:
            lines = str(cell.value or "").splitlines() or [""]
            longest = max(longest, max(len(line) for line in lines))
        sheet.column_dimensions[column[0].column_letter].width = min(max(longest + 3, 8), 70)
    for row in sheet.iter_rows():
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)


def _by_rule(result):
    return {rule.key: rule for rule in result.rules}


def failure_rows(result):
    rules = _by_rule(result)
    rows = []
    for cell in result.problems():
        rule = rules[cell.key]
        rows.append([
            cell.site_name,
            cell.status,
            rule.category,
            rule.label,
            cell.key,
            "hard check (match)" if rule.mode == "match" else "required (presence)",
            cell.reason,
            cell.value,
            cell.expected,
            cell.inherited,
        ])
    return rows


def write_workbook(result, path):
    """Write the audit workbook. Returns False when openpyxl is missing."""
    if not HAS_OPENPYXL:
        return False
    rules = list(result.rules)
    workbook = Workbook()

    summary = workbook.active
    summary.title = "Summary"
    counts = result.counts()
    baseline = result.baseline
    rows = [
        ("Controller", result.controller),
        ("Release", result.release),
        ("Generated", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        ("Baseline site", (baseline.get("siteNameHierarchy") or baseline.get("name")) if baseline else "(none)"),
        ("Sites audited", len(result.sites)),
        ("Settings checked", len(rules)),
        ("PASS", counts[PASS]),
        ("FAIL", counts[FAIL]),
        ("ERROR", counts[ERROR]),
        ("N/A", counts[NA]),
        ("Requests", result.requests_made),
        ("Retries", result.retried),
    ]
    legend = [
        ("PASS", "presence rule: set (directly or inherited). match rule: equals the baseline."),
        ("FAIL", "presence rule: not set. match rule: differs from the baseline."),
        ("ERROR", "could not be read or compared; see the Failures sheet."),
        ("N/A", "the controller release does not serve this endpoint."),
    ]
    for row, (label, value) in enumerate(rows, start=1):
        _put(summary, row, 1, label).font = Font(bold=True)
        _put(summary, row, 2, value)
    for row, (status, text) in enumerate(legend, start=len(rows) + 2):
        _put(summary, row, 1, status).fill = _fill(status)
        _put(summary, row, 2, text)
    summary.column_dimensions["A"].width = 18
    summary.column_dimensions["B"].width = 90

    matrix = workbook.create_sheet("Matrix")
    _put(matrix, 1, 1, "Site")
    _put(matrix, 1, 2, "Type")
    for column, rule in enumerate(rules, start=3):
        _put(matrix, 1, column, f"{rule.category}: {rule.label}")
    for row, site in enumerate(result.sites, start=2):
        label = site.get("siteNameHierarchy") or site.get("name")
        if baseline is not None and site.get("id") == baseline.get("id"):
            label = f"{label} (baseline)"
        _put(matrix, row, 1, label)
        _put(matrix, row, 2, site_type(site))
        for column, rule in enumerate(rules, start=3):
            cell = result.cell(site, rule.key)
            target = _put(matrix, row, column, cell.status if cell else "")
            if cell is not None:
                target.fill = _fill(cell.status)
    _finish(matrix)

    values = workbook.create_sheet("Values")
    _put(values, 1, 1, "Site")
    for column, rule in enumerate(rules, start=2):
        _put(values, 1, column, f"{rule.category}: {rule.label}")
    for row, site in enumerate(result.sites, start=2):
        _put(values, row, 1, site.get("siteNameHierarchy") or site.get("name"))
        for column, rule in enumerate(rules, start=2):
            cell = result.cell(site, rule.key)
            if cell is None:
                continue
            text = cell.value if cell.status in (PASS, FAIL) else cell.reason
            if cell.inherited:
                text = f"{text} ({cell.inherited})"
            _put(values, row, column, text)
    _finish(values)

    failures = workbook.create_sheet("Failures")
    headers = ["Site", "Status", "Category", "Setting", "Key", "Rule", "Reason",
               "Found", "Expected", "Inherited"]
    for column, header in enumerate(headers, start=1):
        _put(failures, 1, column, header)
    for row, values_row in enumerate(failure_rows(result), start=2):
        for column, value in enumerate(values_row, start=1):
            target = _put(failures, row, column, value)
            if column == 2:
                target.fill = _fill(value)
    _finish(failures)

    rules_sheet = workbook.create_sheet("Rules")
    headers = ["Key", "Category", "Setting", "Mode", "Expected", "Response paths"]
    for column, header in enumerate(headers, start=1):
        _put(rules_sheet, 1, column, header)
    for row, values_row in enumerate(describe_rules(rules), start=2):
        for column, value in enumerate(values_row, start=1):
            _put(rules_sheet, row, column, value)
    _finish(rules_sheet)

    workbook.save(Path(path))
    return True


def compare_failure_rows(result):
    """Failures and errors of a controller comparison, grouped by setting."""
    rules = _by_rule(result)
    releases = {e.name: e.release for e in result.entries}
    order = {rule.key: index for index, rule in enumerate(result.rules)}
    rows = []
    for cell in sorted(result.problems(), key=lambda c: (order[c.key], c.site_name)):
        rule = rules[cell.key]
        rows.append([
            f"{rule.category}: {rule.label}",
            cell.site_name,
            cell.status,
            releases.get(cell.site_name, ""),
            "hard check (match)" if rule.mode == "match" else "required (presence)",
            cell.reason,
            cell.value,
            cell.expected,
        ])
    return rows


def write_compare_workbook(result, path):
    """
    Write the controller comparison workbook: one row per setting, one column
    per controller (baseline first). Returns False when openpyxl is missing.
    """
    if not HAS_OPENPYXL:
        return False
    build_compare_workbook(result).save(Path(path))
    return True


def build_compare_workbook(result):
    """The controller comparison workbook, not yet saved (the template audit adds sheets to it)."""
    rules = list(result.rules)
    controllers = [site["id"] for site in result.sites]
    baseline = result.baseline["id"]
    heads = [f"{name} (baseline)" if name == baseline else name for name in controllers]
    workbook = Workbook()

    summary = workbook.active
    summary.title = "Summary"
    counts = result.counts()
    rows = [
        ("Mode", "Controller comparison, Global-level settings"),
        ("Baseline controller", baseline),
        ("Controllers", len(controllers)),
        ("Settings checked", len(rules)),
        ("Generated", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        ("PASS", counts[PASS]),
        ("FAIL", counts[FAIL]),
        ("ERROR", counts[ERROR]),
        ("N/A", counts[NA]),
        ("Requests", result.requests_made),
        ("Retries", result.retried),
    ]
    for row, (label, value) in enumerate(rows, start=1):
        _put(summary, row, 1, label).font = Font(bold=True)
        _put(summary, row, 2, value)
    row = len(rows) + 2
    for column, header in enumerate(("Controller", "Role", "Release", "Note"), start=1):
        _put(summary, row, column, header).font = Font(bold=True)
    for entry in result.entries:
        row += 1
        for column, value in enumerate((entry.name, entry.role, entry.release or "unknown", entry.note), start=1):
            _put(summary, row, column, value)
    legend = [
        ("PASS", "presence rule: set. match rule: equals the baseline controller's value."),
        ("FAIL", "presence rule: not set. match rule: differs from the baseline."),
        ("ERROR", "could not be read or compared; see the Failures sheet."),
        ("N/A", "the release does not serve the setting, or the field does not exist on one of the releases."),
    ]
    row += 2
    for status, text in legend:
        _put(summary, row, 1, status).fill = _fill(status)
        _put(summary, row, 2, text)
        row += 1
    summary.column_dimensions["A"].width = 22
    summary.column_dimensions["B"].width = 40
    summary.column_dimensions["C"].width = 30
    summary.column_dimensions["D"].width = 60

    matrix = workbook.create_sheet("Matrix")
    values = workbook.create_sheet("Values")
    for sheet in (matrix, values):
        _put(sheet, 1, 1, "Setting")
    _put(matrix, 1, 2, "Rule")
    for column, head in enumerate(heads, start=3):
        _put(matrix, 1, column, head)
    for column, head in enumerate(heads, start=2):
        _put(values, 1, column, head)
    for row, rule in enumerate(rules, start=2):
        label = f"{rule.category}: {rule.label}"
        _put(matrix, row, 1, label)
        _put(matrix, row, 2, "match" if rule.mode == "match" else "presence")
        _put(values, row, 1, label)
        for column, name in enumerate(controllers):
            cell = result.cells.get((name, rule.key))
            if cell is None:
                continue
            target = _put(matrix, row, column + 3, cell.status)
            target.fill = _fill(cell.status)
            text = cell.value if cell.status in (PASS, FAIL) else cell.reason
            _put(values, row, column + 2, text)
    _finish(matrix)
    _finish(values)

    failures = workbook.create_sheet("Failures")
    headers = ["Setting", "Controller", "Status", "Release", "Rule", "Reason", "Found", "Expected"]
    for column, header in enumerate(headers, start=1):
        _put(failures, 1, column, header)
    for row, values_row in enumerate(compare_failure_rows(result), start=2):
        for column, value in enumerate(values_row, start=1):
            target = _put(failures, row, column, value)
            if column == 3:
                target.fill = _fill(value)
    _finish(failures)

    rules_sheet = workbook.create_sheet("Rules")
    headers = ["Key", "Category", "Setting", "Mode", "Expected", "Response paths"]
    for column, header in enumerate(headers, start=1):
        _put(rules_sheet, 1, column, header)
    for row, values_row in enumerate(describe_rules(rules), start=2):
        for column, value in enumerate(values_row, start=1):
            _put(rules_sheet, row, column, value)
    _finish(rules_sheet)

    return workbook


if __name__ == "__main__":
    raise SystemExit(audit_rules.library_notice("audit_report.py"))
