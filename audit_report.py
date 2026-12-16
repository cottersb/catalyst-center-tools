"""Excel reports for the settings audit (per site, and across controllers)."""

from datetime import datetime
from pathlib import Path

import audit_rules
from audit_engine import ERROR, FAIL, NA, PASS, site_type
from audit_rules import describe_rules
from excel_util import (
    HAS_OPENPYXL,
    Font,
    Workbook,
    finish_sheet,
    put_cell,
    solid_fill,
    write_table,
)

_COLORS = {PASS: "C6EFCE", FAIL: "FFC7CE", ERROR: "FFEB9C", NA: "D9D9D9"}


def _fill(status):
    color = _COLORS.get(status)
    return solid_fill(color) if color else None


RULES_HEADERS = ["Key", "Category", "Setting", "Mode", "Expected", "Response paths"]


def _rule_kind(rule):
    return "hard check (match)" if rule.mode == "match" else "required (presence)"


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
            _rule_kind(rule),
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
        put_cell(summary, row, 1, label).font = Font(bold=True)
        put_cell(summary, row, 2, value)
    for row, (status, text) in enumerate(legend, start=len(rows) + 2):
        put_cell(summary, row, 1, status).fill = _fill(status)
        put_cell(summary, row, 2, text)
    summary.column_dimensions["A"].width = 18
    summary.column_dimensions["B"].width = 90

    matrix = workbook.create_sheet("Matrix")
    put_cell(matrix, 1, 1, "Site")
    put_cell(matrix, 1, 2, "Type")
    for column, rule in enumerate(rules, start=3):
        put_cell(matrix, 1, column, f"{rule.category}: {rule.label}")
    for row, site in enumerate(result.sites, start=2):
        label = site.get("siteNameHierarchy") or site.get("name")
        if baseline is not None and site.get("id") == baseline.get("id"):
            label = f"{label} (baseline)"
        put_cell(matrix, row, 1, label)
        put_cell(matrix, row, 2, site_type(site))
        for column, rule in enumerate(rules, start=3):
            cell = result.cell(site, rule.key)
            target = put_cell(matrix, row, column, cell.status if cell else "")
            if cell is not None:
                target.fill = _fill(cell.status)
    finish_sheet(matrix)

    values = workbook.create_sheet("Values")
    put_cell(values, 1, 1, "Site")
    for column, rule in enumerate(rules, start=2):
        put_cell(values, 1, column, f"{rule.category}: {rule.label}")
    for row, site in enumerate(result.sites, start=2):
        put_cell(values, row, 1, site.get("siteNameHierarchy") or site.get("name"))
        for column, rule in enumerate(rules, start=2):
            cell = result.cell(site, rule.key)
            if cell is None:
                continue
            text = cell.value if cell.status in (PASS, FAIL) else cell.reason
            if cell.inherited:
                text = f"{text} ({cell.inherited})"
            put_cell(values, row, column, text)
    finish_sheet(values)

    failures = workbook.create_sheet("Failures")
    write_table(
        failures,
        ["Site", "Status", "Category", "Setting", "Key", "Rule", "Reason",
         "Found", "Expected", "Inherited"],
        failure_rows(result),
        fills={2: _fill},
    )
    finish_sheet(failures)

    rules_sheet = workbook.create_sheet("Rules")
    write_table(rules_sheet, RULES_HEADERS, describe_rules(rules))
    finish_sheet(rules_sheet)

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
            _rule_kind(rule),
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
        put_cell(summary, row, 1, label).font = Font(bold=True)
        put_cell(summary, row, 2, value)
    row = len(rows) + 2
    for column, header in enumerate(("Controller", "Role", "Release", "Note"), start=1):
        put_cell(summary, row, column, header).font = Font(bold=True)
    for entry in result.entries:
        row += 1
        for column, value in enumerate((entry.name, entry.role, entry.release or "unknown", entry.note), start=1):
            put_cell(summary, row, column, value)
    legend = [
        ("PASS", "presence rule: set. match rule: equals the baseline controller's value."),
        ("FAIL", "presence rule: not set. match rule: differs from the baseline."),
        ("ERROR", "could not be read or compared; see the Failures sheet."),
        ("N/A", "the release does not serve the setting, or the field does not exist on one of the releases."),
    ]
    row += 2
    for status, text in legend:
        put_cell(summary, row, 1, status).fill = _fill(status)
        put_cell(summary, row, 2, text)
        row += 1
    summary.column_dimensions["A"].width = 22
    summary.column_dimensions["B"].width = 40
    summary.column_dimensions["C"].width = 30
    summary.column_dimensions["D"].width = 60

    matrix = workbook.create_sheet("Matrix")
    values = workbook.create_sheet("Values")
    for sheet in (matrix, values):
        put_cell(sheet, 1, 1, "Setting")
    put_cell(matrix, 1, 2, "Rule")
    for column, head in enumerate(heads, start=3):
        put_cell(matrix, 1, column, head)
    for column, head in enumerate(heads, start=2):
        put_cell(values, 1, column, head)
    for row, rule in enumerate(rules, start=2):
        label = f"{rule.category}: {rule.label}"
        put_cell(matrix, row, 1, label)
        put_cell(matrix, row, 2, "match" if rule.mode == "match" else "presence")
        put_cell(values, row, 1, label)
        for column, name in enumerate(controllers):
            cell = result.cells.get((name, rule.key))
            if cell is None:
                continue
            target = put_cell(matrix, row, column + 3, cell.status)
            target.fill = _fill(cell.status)
            text = cell.value if cell.status in (PASS, FAIL) else cell.reason
            put_cell(values, row, column + 2, text)
    finish_sheet(matrix)
    finish_sheet(values)

    failures = workbook.create_sheet("Failures")
    write_table(
        failures,
        ["Setting", "Controller", "Status", "Release", "Rule", "Reason", "Found", "Expected"],
        compare_failure_rows(result),
        fills={3: _fill},
    )
    finish_sheet(failures)

    rules_sheet = workbook.create_sheet("Rules")
    write_table(rules_sheet, RULES_HEADERS, describe_rules(rules))
    finish_sheet(rules_sheet)

    return workbook


if __name__ == "__main__":
    raise SystemExit(audit_rules.library_notice("audit_report.py"))
