"""Excel report for the CLI template audit: Summary, Templates, Content diffs, Failures, Rules."""

from datetime import datetime
from pathlib import Path

import audit_report
import audit_rules
import audit_template_content as content
import audit_template_rules as rules_mod
from audit_template_engine import (
    DIFFERS, ERROR, EXTRA, KINDS, LOW, MISSING, NA, PRESENT, SAME, FAIL,
)
from excel_util import (
    HAS_OPENPYXL,
    Font,
    Workbook,
    finish_sheet,
    put_cell,
    solid_fill,
    write_table,
)

_COLORS = {
    PRESENT: "C6EFCE", SAME: "C6EFCE",
    MISSING: "FFC7CE", EXTRA: "FFEB9C", DIFFERS: "FFC7CE", FAIL: "FFC7CE",
    ERROR: "FFEB9C", LOW: "DDEBF7", NA: "D9D9D9",
}

VERSION_NOTE = (
    "Template content is read for the latest committed version of each template "
    "(latestVersion=true). A template with no committed version is compared as saved."
)
def normalization_note(result):
    ignore = result.ignore
    note = (
        f"Before comparing, hashing and diffing, template bodies and parameter defaults have "
        f"these masked: {ignore.describe()}. "
    ) + (
        f"Addresses are shown as {rules_mod.IP_PLACEHOLDER}, so differences in IP addresses alone are not reported."
        if ignore.ip_addresses else "IP addresses are compared as written."
    )
    if ignore.acl_entries:
        note += (
            " ACLs are reduced to their header and whether they have entries: a missing or empty ACL is "
            "a difference, different entries are not."
        )
    if ignore.secrets:
        note += (
            " Passwords, keys and communities are reduced to a presence token: a missing one is a "
            "difference, a different value is not. Secret values are never written to this report."
        )
    return note


KEY_NOTE = (
    "Match key: the template name without the controller's own site code (its NAME), "
    "compared ignoring case and the separators - _ . and space."
)
RENAME_NOTE = (
    "Possible renames: a template only the baseline has and a template only a controller has are "
    "listed as a possible rename when their normalized bodies are identical (high confidence) or "
    "their names are the same words or nearly the same text once every site code of the run and a "
    "trailing date/version suffix are removed (medium). One to one only; a template with several "
    "candidates is left unpaired. They stay counted as missing and extra."
)
LEGEND = (
    (PRESENT, "the template exists in the project (and, on the baseline, is the reference)."),
    (MISSING, "on the baseline but not on this controller."),
    (EXTRA, "on this controller but not on the baseline."),
    (DIFFERS, "content differs from the baseline (see the Content diffs sheet)."),
    (LOW, "only default values differ. Reported; not counted as a finding."),
    (ERROR, "could not be read or is ambiguous; see the Failures sheet."),
    (NA, "not compared because the release does not serve the field or endpoint."),
)
KIND_LABELS = {
    "naming": "Naming standard",
    "missing": "Missing",
    "extra": "Extra",
    "content": "Content differs",
    "error": "Could not read",
}


def _fill(status):
    color = _COLORS.get(str(status))
    return solid_fill(color) if color else None


def _paint(sheet, row, column, value):
    cell = put_cell(sheet, row, column, value)
    fill = _fill(value)
    if fill is not None:
        cell.fill = fill
    return cell


def _heads(result):
    return [f"{name} (baseline)" if name == result.baseline else name for name in result.controllers]


def rename_cells(result):
    """match key -> (possible rename, confidence, reason) as text, one line per controller."""
    found = {}
    for p in result.renames:
        content_note = f"; content {p.content}" if p.content else ""
        for key, other in ((p.base_key, p.name), (p.key, f"{p.base_name} (baseline)")):
            names, confidence, reason = found.setdefault(key, ([], [], []))
            names.append(f"{p.controller}: {other}")
            confidence.append(f"{p.controller}: {p.confidence}")
            reason.append(f"{p.controller}: {p.reason}{content_note}")
    return {key: tuple("\n".join(part) for part in parts) for key, parts in found.items()}


def failure_rows(result):
    """One row per FAIL or ERROR finding, grouped by kind and controller."""
    order = {kind: index for index, kind in enumerate(KINDS)}
    controllers = {name: index for index, name in enumerate(result.controllers)}
    rows = []
    for f in sorted(result.problems(), key=lambda f: (order[f.kind], controllers[f.controller], f.key.casefold())):
        rows.append([
            f.controller, KIND_LABELS[f.kind], f.severity, f.key, f.template, f.release,
            f.detail, f.suggestion,
        ])
    return rows


def diff_rows(result):
    """Rows of the Content diffs sheet: differences, then notes about aspects not compared."""
    display = dict(result.keys)
    rows = []
    for d in result.diffs:
        diff = d.difference
        rows.append([
            display.get(d.key, d.key), d.controller, d.release, d.template, diff.aspect,
            diff.severity, diff.detail, diff.baseline_value, diff.value,
            d.baseline_hash if diff.aspect == "body" else "", d.hash if diff.aspect == "body" else "",
            diff.diff,
        ])
    for (key, controller), cell in result.cells.items():
        if cell.content_note and controller != result.baseline:
            rows.append([
                display.get(key, key), controller, "", cell.name, "note", NA,
                cell.content_note, "", "", "", "", "",
            ])
    return rows


def _summary_rows(result, standalone):
    counts = result.counts()
    rows = []
    if standalone:
        rows += [
            ("Mode", "CLI template audit (Template Programmer), controller comparison"),
            ("Baseline controller", result.baseline),
            ("Controllers", len(result.controllers)),
        ]
    rows += [
        ("Match keys", len(result.keys)),
        ("Matched templates compared", counts["matched"]),
    ]
    if standalone:
        rows.append(("Generated", datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    rows += [
        ("Naming-standard findings", counts["naming"]),
        ("Missing on a controller", counts["missing"]),
        ("Extra on a controller", counts["extra"]),
        ("Possible renames", counts["renames"]),
        ("Content differences", counts["content"]),
        ("Default-value differences (low)", counts["low"]),
        ("Errors", counts["error"]),
        ("Template requests", result.requests_made),
        ("Template retries", result.retried),
        ("Template version compared", VERSION_NOTE),
        ("Matching", KEY_NOTE),
        ("Rename pairing", RENAME_NOTE),
        ("Content normalization", normalization_note(result)),
    ]
    return rows


def fill_summary(summary, result, start, standalone):
    """Write the template part of the Summary sheet from row `start`. Returns the next free row."""
    row = start
    for label, value in _summary_rows(result, standalone):
        put_cell(summary, row, 1, label).font = Font(bold=True)
        put_cell(summary, row, 2, value)
        row += 1
    row += 1
    for column, header in enumerate(("Controller", "Role", "Release", "Project", "Templates", "Note"), start=1):
        put_cell(summary, row, column, header).font = Font(bold=True)
    for entry in result.entries:
        row += 1
        values = (entry.name, entry.role, entry.release or "unknown", entry.project,
                  entry.templates, entry.note)
        for column, value in enumerate(values, start=1):
            put_cell(summary, row, column, value)
    row += 2
    for status, text in LEGEND:
        _paint(summary, row, 1, status)
        put_cell(summary, row, 2, text)
        row += 1
    return row


def write_template_workbook(result, path):
    """Write the template-only workbook. Returns False when openpyxl is missing."""
    if not HAS_OPENPYXL:
        return False
    workbook = Workbook()
    summary = workbook.active
    summary.title = "Summary"
    fill_summary(summary, result, 1, standalone=True)
    for letter, width in zip("ABCDEF", (30, 60, 26, 30, 12, 60)):
        summary.column_dimensions[letter].width = width
    add_template_sheets(workbook, result, failures_title="Failures", rules_title="Rules")
    workbook.save(Path(path))
    return True


def write_combined_workbook(settings_result, result, path):
    """
    The controller settings workbook with the template audit added: the template
    figures go below the settings figures on Summary, and the template sheets are
    Templates, Content diffs, Template failures and Template rules.
    """
    if not HAS_OPENPYXL:
        return False
    workbook = audit_report.build_compare_workbook(settings_result)
    summary = workbook["Summary"]
    row = summary.max_row + 2
    put_cell(summary, row, 1, "CLI templates").font = Font(bold=True, size=12)
    fill_summary(summary, result, row + 1, standalone=False)
    add_template_sheets(workbook, result, failures_title="Template failures", rules_title="Template rules")
    workbook.save(Path(path))
    return True


def add_template_sheets(workbook, result, *, failures_title, rules_title):
    controllers = result.controllers
    heads = _heads(result)
    matrix = workbook.create_sheet("Templates")
    column = 1
    put_cell(matrix, 1, column, "Match key")
    for head in heads:
        column += 1
        put_cell(matrix, 1, column, head)
    for name in controllers:
        column += 1
        put_cell(matrix, 1, column, f"{name} template name")
    compared = [n for n in controllers if n != result.baseline]
    for name in compared:
        column += 1
        put_cell(matrix, 1, column, f"{name} content")
    column += 1
    put_cell(matrix, 1, column, "Naming findings")
    for offset, title in enumerate(("Possible rename", "Rename confidence", "Rename reason"), start=1):
        put_cell(matrix, 1, column + offset, title)
    renames = rename_cells(result)
    naming = {}
    for f in result.problems():
        if f.kind == "naming":
            naming.setdefault((f.match_key, f.controller), []).append(f"{f.template} -> {f.suggestion}")
    for row, (key, display) in enumerate(result.keys, start=2):
        put_cell(matrix, row, 1, display)
        column = 1
        for name in controllers:
            column += 1
            cell = result.cells.get((key, name))
            if cell is not None:
                _paint(matrix, row, column, cell.status)
        for name in controllers:
            column += 1
            cell = result.cells.get((key, name))
            if cell is not None:
                put_cell(matrix, row, column, cell.name or cell.note)
        for name in compared:
            column += 1
            cell = result.cells.get((key, name))
            if cell is not None and cell.content:
                _paint(matrix, row, column, cell.content)
        notes = []
        for name in controllers:
            for text in naming.get((key, name), []):
                notes.append(f"{name}: {text}")
        put_cell(matrix, row, column + 1, "\n".join(notes))
        for offset, text in enumerate(renames.get(key, ("", "", "")), start=2):
            put_cell(matrix, row, column + offset, text)
    finish_sheet(matrix)

    diffs = workbook.create_sheet("Content diffs")
    write_table(
        diffs,
        ["Match key", "Controller", "Release", "Template", "Aspect", "Severity", "Detail",
         "Baseline value", "Value", f"Baseline hash (sha256, first {content.HASH_LENGTH})",
         f"Hash (sha256, first {content.HASH_LENGTH})",
         f"Unified diff (up to {result.max_diff_lines} lines)"],
        diff_rows(result),
        fills={6: _fill},
    )
    finish_sheet(diffs)

    failures = workbook.create_sheet(failures_title)
    write_table(
        failures,
        ["Controller", "Finding", "Severity", "Match key", "Template", "Release", "Detail",
         "Suggested name"],
        failure_rows(result),
        fills={3: _fill},
    )
    finish_sheet(failures)

    rules_sheet = workbook.create_sheet(rules_title)
    write_table(
        rules_sheet,
        ["Rule", "Description", "Mode"],
        [
            (key, f"{label}: {description}", mode)
            for key, label, mode, description in rules_mod.describe_naming_rules(result.naming_rules)
        ] + [
            (f"content: {name}", description, value)
            for name, value, description in rules_mod.describe_ignore_rules(result.ignore)
        ],
    )
    finish_sheet(rules_sheet)


if __name__ == "__main__":
    raise SystemExit(audit_rules.library_notice("audit_template_report.py"))
