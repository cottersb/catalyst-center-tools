"""
Read-only audit of Catalyst Center settings across deployments. Entry point:
cct-settings-audit (this script). audit_rules.py, audit_engine.py,
audit_compare.py and audit_report.py are libraries and print nothing when run on
their own.

The Global-level settings of each controller in controllers.env are checked
against one baseline controller (--baseline-controller NAME, the controller's
NAME= label). Site names and hierarchies are not used. To audit the sites of one
controller use cct-site-audit (site_audit.py) instead.

Each setting has one of two kinds of check, set in audit_rules.py and
adjustable with --config:

  presence  deployment specific values (NTP, AAA, DNS, DHCP servers, banner,
            time zone, ...). Values may differ. The setting only has to be set.
  match     settings with no variable value (telemetry switches, ...). Must
            equal the baseline controller's value.

Writes an Excel report and prints progress and a summary.

Exit status: 0 the audit completed and wrote its report (findings are results,
never a reason for a non-zero status), 1 it could not run or produce a report.

Examples:
  python settings_audit.py --baseline-controller controller_a --all
  python settings_audit.py --baseline-controller controller_a --controller controller_b -o controller_audit
  python settings_audit.py --list-settings

With --templates the run also audits the CLI templates (Template Programmer) of a
project on each controller against the baseline controller: naming standard,
missing and extra templates, and content differences. The controller's NAME= is
its 4-letter site code. It is off by default; --templates-only skips the settings.
The project comes from TEMPLATE_PROJECT in controllers.env or --project.

  python settings_audit.py --templates --baseline-controller ABCD --all --project "Example Project"
"""

import argparse
import re
import sys
from pathlib import Path

import app_version
import audit_console
import audit_rules
from audit_console import say
from excel_util import HAS_OPENPYXL, MISSING_MESSAGE

try:
    import audit_cli
    import audit_compare
    import audit_engine
    import audit_report
    import audit_template_content
    import audit_template_engine
    import audit_template_report
    import audit_template_rules
    import config
    from auth import get_token
except Exception as _exc:  # config.py reads controllers.env while importing
    _IMPORT_ERROR = _exc
    get_token = None
else:
    _IMPORT_ERROR = None


def build_parser(prog=None):
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Compare the Global-level settings of separate Catalyst Center controllers "
            "(controllers.env) with a baseline controller and write an Excel report. "
            "Read-only. To audit the sites of one controller use site_audit.py (cct-site-audit)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  %(prog)s --baseline-controller controller_a --all\n"
            "  %(prog)s --baseline-controller controller_a --controller controller_b -o controller_audit\n"
            "  %(prog)s --templates --baseline-controller ABCD --all --project \"Example Project\"\n"
            "  %(prog)s --list-settings\n"
            "\n"
            "Run this script (settings_audit.py, or cct-settings-audit when installed). The audit_*.py files\n"
            "are libraries. The sites of one controller are audited by site_audit.py (cct-site-audit)."
        ),
    )
    compare = parser.add_argument_group("controllers")
    compare.add_argument(
        "--baseline-controller",
        metavar="NAME",
        help="The controller (NAME= label in controllers.env) that is the reference. "
        "Required. It is always included; the others come from --controller / --all.",
    )
    templates = parser.add_argument_group("template audit (off unless --templates)")
    templates.add_argument(
        "--templates",
        action="store_true",
        help="Also audit the CLI templates (Template Programmer) of a project on each "
        "controller against the baseline controller, in the same run and workbook.",
    )
    templates.add_argument(
        "--templates-only",
        action="store_true",
        help="Audit only the CLI templates and skip the settings checks (implies --templates).",
    )
    templates.add_argument(
        "--project",
        action="append",
        default=None,
        metavar="NAME",
        dest="projects",
        help="Valid Template Programmer project name. Repeat for more than one; each "
        "controller is audited in the one that exists on it. Overrides TEMPLATE_PROJECT in "
        "controllers.env. Required unless every controller sets TEMPLATE_PROJECT or the config "
        'file sets "template_projects".',
    )
    templates.add_argument(
        "--pair-renames",
        action="store_true",
        help="Also compare the content of templates reported as possible renames (a missing and "
        "an extra template that look like the same template). Without it they are only listed.",
    )
    templates.add_argument(
        "--max-diff-lines",
        type=int,
        default=None,
        metavar="N",
        help="Longest unified diff kept per template in the report (default: "
        f"{audit_template_content.DEFAULT_MAX_DIFF_LINES})",
    )
    templates.add_argument(
        "--list-naming-rules",
        action="store_true",
        help="Print the template naming standards and their modes, then exit.",
    )
    # Site-audit options, accepted only to point at cct-site-audit.
    parser.add_argument("--per-site", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--baseline", help=argparse.SUPPRESS)
    parser.add_argument("--site", action="append", help=argparse.SUPPRESS)
    parser.add_argument("--type", action="append", dest="types", help=argparse.SUPPRESS)
    audit_cli.add_common_arguments(
        parser,
        "Output base name without extension (default: controller_audit_TIMESTAMP)",
    )
    app_version.add_version_argument(parser)
    config.add_controller_arguments(parser)
    return parser


def print_compare_summary(result, report_path=None, limit=25):
    say()
    say(f"Baseline controller {result.baseline['id']}; controllers compared: {len(result.sites)}")
    for entry in result.entries:
        note = f" - {entry.note}" if entry.note else ""
        say(f"  {entry.name} ({entry.role}): release {entry.release or 'unknown'}{note}")
    say(
        f"Settings per controller: {len(result.rules)}; "
        f"requests: {result.requests_made} ({result.retried} retried)"
    )
    say(audit_cli.counts_line(result))
    for line in audit_cli.problem_lines(result.problems(), limit):
        say(line)
    if report_path:
        say(f"Report: {report_path}")


def _site_flags_used(args):
    flags = (
        ("--per-site", args.per_site),
        ("--baseline", args.baseline),
        ("--site", args.site),
        ("--type", args.types),
    )
    return [flag for flag, value in flags if value]


def _template_flags_used(args):
    flags = (
        ("--project", args.projects),
        ("--max-diff-lines", args.max_diff_lines),
        ("--pair-renames", args.pair_renames),
    )
    return [flag for flag, value in flags if value]


def print_naming_rules(rules):
    say(f"{'Naming rule':<22} {'Mode':<8} Description")
    for key, label, mode, description in audit_template_rules.describe_naming_rules(rules):
        say(f"{key:<22} {mode:<8} {label}: {description}")


def template_problem_lines(problems, limit=25):
    """One line per finding. Errors with the same controller and reason are listed once with a count."""
    lines = []
    grouped = {}
    for finding in problems:
        if finding.kind == "error":
            grouped.setdefault((finding.controller, finding.detail), []).append(finding)
            continue
        suggestion = f" -> {finding.suggestion}" if finding.suggestion else ""
        label = finding.template or finding.key
        lines.append(f"  {finding.kind.upper():<7} {finding.controller}: {label}: {finding.detail}{suggestion}")
    for (controller, detail), found in grouped.items():
        count = "" if len(found) == 1 else f" ({len(found)} templates)"
        lines.append(f"  {'ERROR':<7} {controller}{count}: {detail[:200]}")
    shown = lines[:limit]
    if len(lines) > limit:
        shown.append(f"  ... and {len(lines) - limit} more (see the template failures sheet)")
    return shown


def rename_lines(result, limit=25):
    """One line per possible rename, and one per candidate left unpaired."""
    lines = [
        f"  RENAME  {p.controller}: {p.base_name!r} (baseline) -> {p.name!r} "
        f"({p.confidence} confidence: {p.reason})"
        + (f"; content {p.content}" if p.content else "")
        for p in result.renames
    ]
    lines += [f"  RENAME? {controller}: {text}" for controller, text in result.rename_notes]
    if len(lines) > limit:
        lines = lines[:limit] + [f"  ... and {len(lines) - limit} more (see the Templates sheet)"]
    return lines


def print_template_summary(result, limit=25):
    counts = result.counts()
    say()
    say(f"CLI templates: baseline controller {result.baseline}; controllers compared: {len(result.entries)}")
    for entry in result.entries:
        project = f", project {entry.project}" if entry.project else ""
        note = f" - {entry.note}" if entry.note else ""
        say(
            f"  {entry.name} ({entry.role}): release {entry.release or 'unknown'}"
            f"{project}, {entry.templates} template(s){note}"
        )
    say(f"Match keys: {len(result.keys)}; matched templates compared: {counts['matched']}")
    say(f"Possible renames: {counts['renames']} (still counted as missing and extra)")
    for line in rename_lines(result):
        say(line)
    say(f"Template requests: {result.requests_made} ({result.retried} retried)")
    say(f"Compared after masking: {result.ignore.describe()}")
    say(
        f"Naming {counts['naming']}  Missing {counts['missing']}  Extra {counts['extra']}  "
        f"Content {counts['content']}  Errors {counts['error']}  "
        f"(default-value differences, not counted: {counts['low']})"
    )
    for line in template_problem_lines(result.problems(), limit):
        say(line)


def overall_lines(settings_result, template_result, status):
    """What the run reported (counts per category) and what the exit status means."""
    parts = []
    errors = 0
    if template_result is not None:
        counts = template_result.counts()
        parts += [
            f"naming findings {counts['naming']}",
            f"missing templates {counts['missing']}",
            f"extra templates {counts['extra']}",
            f"content diffs {counts['content']}",
        ]
        errors += counts["error"]
    if settings_result is not None:
        counts = settings_result.counts()
        parts.append(f"settings failures {counts[audit_engine.FAIL]}")
        errors += counts[audit_engine.ERROR]
    parts.append(f"errors {errors}")
    sheets = "the Failures sheet of the report"
    if settings_result is not None and template_result is not None:
        sheets = "the Failures and Template failures sheets of the report"
    findings = sum(p.finding_count for p in (settings_result, template_result) if p is not None)
    lines = ["", "Findings: " + ", ".join(parts)]
    if status == 1:
        lines.append("No controller could be read; see the errors above and the Controllers sheet.")
    lines.append(
        audit_console.exit_line(status, sheets, findings=findings, errors=errors),
    )
    return lines


def _compare_controllers(args):
    parser = args._parser
    cfg = args._config
    templates = args.templates or args.templates_only
    name = args.baseline_controller or cfg.get("baseline_controller")
    if not name:
        return audit_console.fail(
            parser,
            "--baseline-controller NAME is required (the NAME= label of the reference "
            "controller in controllers.env).",
            audit_cli.known_controllers(),
            "To audit the sites of one controller instead, run site_audit.py (cct-site-audit).",
        )
    if args.max_diff_lines is not None and args.max_diff_lines < 1:
        return audit_console.fail(parser, "--max-diff-lines must be 1 or more.")

    delay, retries = audit_cli.pacing(args, cfg)
    settings_result = template_result = None
    try:
        configured = config.load_controllers()
        by_name = {c.name: c for c in configured}
        if name not in by_name:
            hints = [f"Configured controllers: {', '.join(by_name) or '(none)'}"]
            if not config.controllers_file_path().is_file():
                hints.append(
                    "No controllers.env was found. Comparing controllers needs one block per "
                    "controller (see controllers.env.example)."
                )
            return audit_console.fail(parser, f"baseline controller {name!r} is not configured.", *hints)
        selected = config.select_controllers(
            configured,
            names=args.controller,
            all_controllers=bool(args.all),
        )
        others = [c for c in selected if c.name != name]
        if templates:
            if not others:
                return audit_console.fail(
                    parser,
                    "select at least one controller besides the baseline (--controller NAME or --all).",
                )
            ordered = [by_name[name]] + others
            projects = audit_template_rules.resolve_projects(ordered, args.projects, cfg)
            for controller in ordered:
                if not re.fullmatch(r"[A-Za-z]{4}", controller.name):
                    say(
                        f"Note: controller NAME {controller.name!r} is not a 4-letter site code; "
                        "it is used as-is as the site code."
                    )
        sessions = audit_engine.Sessions(get_token)
        if not args.templates_only:
            say(f"Comparing {len(others)} controller(s) with baseline {name}")
            settings_result = audit_compare.run_compare(
                by_name[name],
                others,
                args._rules,
                login=sessions,
                delay=delay,
                retries=retries,
                timeout=args.timeout,
                log=say,
            )
        if templates:
            say(f"Comparing templates of {len(others)} controller(s) with baseline {name}")
            for controller in ordered:
                say(f"  {controller.name}: project {' / '.join(projects[controller.name])}")
            for rule in args._naming:
                say(f"  naming rule {rule.key}: {rule.mode}")
            say(f"  template content compared after masking: {args._ignore.describe()}")
            template_result = audit_template_engine.run_template_audit(
                by_name[name],
                others,
                projects,
                args._naming,
                login=sessions,
                delay=delay,
                retries=retries,
                timeout=args.timeout,
                max_diff_lines=args.max_diff_lines or audit_template_content.DEFAULT_MAX_DIFF_LINES,
                ignore=args._ignore,
                pair_renames=args.pair_renames,
                log=say,
            )
    except (
        audit_engine.AuditError,
        audit_rules.RulesError,
        config.ControllerConfigError,
        config.ControllerSelectionError,
    ) as exc:
        return audit_console.fail(parser, str(exc))

    path = Path(f"{args.output or f'controller_audit_{config.timestamp()}'}.xlsx")
    if template_result is None:
        written = audit_report.write_compare_workbook(settings_result, path)
    elif settings_result is None:
        written = audit_template_report.write_template_workbook(template_result, path)
    else:
        written = audit_template_report.write_combined_workbook(settings_result, template_result, path)
    if not written:
        print(f"Error: {MISSING_MESSAGE}", file=sys.stderr)
        return 1
    if settings_result is not None:
        print_compare_summary(settings_result, None)
    if template_result is not None:
        print_template_summary(template_result)
    say(f"Report: {path}")
    parts = [p for p in (settings_result, template_result) if p is not None]
    status = audit_console.run_status(parts)
    for line in overall_lines(settings_result, template_result, status):
        say(line)
    return status


def main(argv=None, *, prog=None):
    audit_console.line_buffered()
    if _IMPORT_ERROR is not None:
        return audit_console.cannot_start(_IMPORT_ERROR)

    parser = build_parser(prog)
    args = parser.parse_args(argv)
    args._parser = parser
    moved = _site_flags_used(args)
    if moved:
        return audit_console.fail(
            parser,
            f"{', '.join(moved)} belong to the site audit, which is now a separate command. "
            "Run site_audit.py (cct-site-audit) to audit the sites of one controller; "
            "settings_audit.py (cct-settings-audit) only compares controllers.",
        )
    try:
        audit_cli.load_rules(args)
        args._naming = audit_template_rules.apply_naming_overrides(args._config.get("template_naming"))
        args._ignore = audit_template_rules.apply_ignore_overrides(args._config.get("template_ignore"))
    except audit_rules.RulesError as exc:
        return audit_console.fail(parser, str(exc))
    if args.list_settings:
        audit_cli.print_settings(args._rules)
        return 0
    if args.list_naming_rules:
        print_naming_rules(args._naming)
        return 0
    wrong = _template_flags_used(args)
    if wrong and not (args.templates or args.templates_only):
        return audit_console.fail(
            parser,
            f"{', '.join(wrong)} apply to the template audit. Add --templates "
            "(or --templates-only) to run it.",
        )
    if not HAS_OPENPYXL:
        print(f"Error: {MISSING_MESSAGE}", file=sys.stderr)
        return 1
    return _compare_controllers(args)


if __name__ == "__main__":
    sys.exit(main())
