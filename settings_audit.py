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

Exit status: 0 all checks passed, 2 a check failed or a setting could not be
read, 1 the audit could not run.

Examples:
  python settings_audit.py --baseline-controller controller_a --all
  python settings_audit.py --baseline-controller controller_a --controller controller_b -o controller_audit
  python settings_audit.py --list-settings
"""

import argparse
import sys
from datetime import datetime
from pathlib import Path

import audit_console
import audit_rules
from audit_console import say

try:
    import audit_cli
    import audit_compare
    import audit_engine
    import audit_report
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
            "Read-only. To audit the sites of one controller use cct-site-audit."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  %(prog)s --baseline-controller controller_a --all\n"
            "  %(prog)s --baseline-controller controller_a --controller controller_b -o controller_audit\n"
            "  %(prog)s --list-settings\n"
            "\n"
            "Run this script (cct-settings-audit / settings_audit.py). The audit_*.py files\n"
            "are libraries. The sites of one controller are audited by cct-site-audit."
        ),
    )
    compare = parser.add_argument_group("controllers")
    compare.add_argument(
        "--baseline-controller",
        metavar="NAME",
        help="The controller (NAME= label in controllers.env) that is the reference. "
        "Required. It is always included; the others come from --controller / --all.",
    )
    compare.add_argument(
        "--compare-controllers",
        action="store_true",
        help="Accepted for compatibility; comparing controllers is all this command does.",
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
    config.add_controller_arguments(parser)
    return parser


def print_compare_summary(result, report_path, limit=25):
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


def _compare_controllers(args):
    parser = args._parser
    cfg = args._config
    name = args.baseline_controller or cfg.get("baseline_controller")
    if not name:
        return audit_console.fail(
            parser,
            "--baseline-controller NAME is required (the NAME= label of the reference "
            "controller in controllers.env).",
            audit_cli.known_controllers(),
            "To audit the sites of one controller instead, run cct-site-audit.",
        )

    delay = args.delay if args.delay is not None else cfg.get("delay", audit_engine.DEFAULT_DELAY)
    retries = args.retries if args.retries is not None else cfg.get("retries", audit_engine.DEFAULT_RETRIES)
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
        say(f"Comparing {len(others)} controller(s) with baseline {name}")
        result = audit_compare.run_compare(
            by_name[name],
            others,
            args._rules,
            login=get_token,
            delay=delay,
            retries=retries,
            timeout=args.timeout,
            log=say,
        )
    except (audit_engine.AuditError, config.ControllerConfigError, config.ControllerSelectionError) as exc:
        return audit_console.fail(parser, str(exc))

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = Path(f"{args.output or f'controller_audit_{ts}'}.xlsx")
    if not audit_report.write_compare_workbook(result, path):
        print("Error: openpyxl is required to write the Excel report", file=sys.stderr)
        return 1
    print_compare_summary(result, path)
    return result.exit_status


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
            "Run cct-site-audit (site_audit.py) to audit the sites of one controller; "
            "cct-settings-audit only compares controllers.",
        )
    try:
        audit_cli.load_rules(args)
    except audit_rules.RulesError as exc:
        return audit_console.fail(parser, str(exc))
    if args.list_settings:
        audit_cli.print_settings(args._rules)
        return 0
    if not audit_report.HAS_OPENPYXL:
        print("Error: openpyxl is required to write the Excel report", file=sys.stderr)
        return 1
    return _compare_controllers(args)


if __name__ == "__main__":
    sys.exit(main())
