"""
Read-only audit of the sites of one Catalyst Center. Entry point: cct-site-audit
(this script). audit_rules.py, audit_engine.py and audit_report.py are libraries
and print nothing when run on their own.

Each site of one controller is checked against a baseline site. To compare
separate controllers (deployments) use cct-settings-audit instead.

Each setting has one of two kinds of check, set in audit_rules.py and
adjustable with --config:

  presence  site specific values (NTP, AAA, DNS, DHCP servers, banner, time
            zone, ...). Values may differ. The setting only has to be set; a
            value inherited from a parent site counts as set.
  match     settings with no variable value (telemetry switches, ...). Must
            equal the baseline site's value.

Writes an Excel report and prints progress and a summary.

Exit status: 0 the audit completed (findings are results, not failures), 1 it
could not run or nothing could be read. With --fail-on-findings (--strict) a
completed run that reports findings or errors exits 2 instead, for automation.

Examples:
  python site_audit.py --baseline "Global/Area/site_a" --type building
  python site_audit.py --baseline "Global/Area/site_a" --site "Global/Area/*" -o site_audit
  python site_audit.py --list-settings
"""

import argparse
import sys
from pathlib import Path

import audit_console
import audit_rules
from audit_console import say
from excel_util import HAS_OPENPYXL, MISSING_MESSAGE

try:
    import audit_cli
    import audit_engine
    import audit_report
    import config
    from auth import get_token, login
except Exception as _exc:  # config.py reads controllers.env while importing
    _IMPORT_ERROR = _exc
    get_token = None
else:
    _IMPORT_ERROR = None


def build_parser(prog=None):
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Compare the sites of one Catalyst Center with a baseline site and write an "
            "Excel report. Read-only. To compare separate controllers use settings_audit.py (cct-settings-audit)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  %(prog)s --baseline \"Global/Area/site_a\" --type building\n"
            "  %(prog)s --baseline \"Global/Area/site_a\" --site \"Global/Area/*\" -o site_audit\n"
            "  %(prog)s --list-settings\n"
            "\n"
            "Run this script (site_audit.py, or cct-site-audit when installed). The audit_*.py files are\n"
            "libraries. Comparing controllers is a different command: settings_audit.py (cct-settings-audit)."
        ),
    )
    site = parser.add_argument_group("sites")
    site.add_argument(
        "--baseline",
        metavar="SITE",
        help="Baseline site: full name (Global/Area/Site), unique name, or id. "
        "Required when any setting must match the baseline.",
    )
    site.add_argument(
        "--site",
        action="append",
        default=None,
        metavar="PATTERN",
        help="Site to audit: full name, id, or glob such as 'Global/Area/*'. "
        "Repeat for more than one. Default: every site.",
    )
    site.add_argument(
        "--type",
        action="append",
        default=None,
        choices=("area", "building", "floor"),
        dest="types",
        help="Only audit sites of this type. Repeat for more than one. Default: all types.",
    )
    # Accepted only to explain that it belongs to cct-settings-audit.
    parser.add_argument("--baseline-controller", metavar="NAME", help=argparse.SUPPRESS)
    audit_cli.add_common_arguments(
        parser,
        "Output base name without extension (default: site_audit_TIMESTAMP)",
    )
    config.add_controller_arguments(parser)
    return parser


def _controller_options(cfg, controller):
    section = (cfg.get("controllers") or {}).get(controller.name) or {}
    if not isinstance(section, dict):
        raise audit_rules.RulesError(f'config "controllers.{controller.name}" must be an object')
    return section


def _as_list(value, label):
    if value is None:
        return None
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return value
    raise audit_rules.RulesError(f'config "{label}" must be a string or a list of strings')


def resolve_options(args, cfg, controller):
    """CLI value, else this controller's config entry, else the config default."""
    section = _controller_options(cfg, controller)

    def pick(name, cli):
        if cli:
            return cli
        for source in (section, cfg):
            if source.get(name) not in (None, "", []):
                return source[name]
        return None

    delay, retries = audit_cli.pacing(args, cfg)
    return {
        "baseline": pick("baseline", args.baseline),
        "sites": _as_list(pick("sites", args.site), "sites"),
        "types": _as_list(pick("types", args.types), "types"),
        "delay": delay,
        "retries": retries,
    }


def print_summary(result, report_path, limit=25, strict=False):
    baseline = audit_engine.site_name(result.baseline) if result.baseline else "(none)"
    say()
    say(f"Release {result.release}; baseline {baseline}")
    say(
        f"Sites audited: {len(result.sites)}; settings per site: {len(result.rules)}; "
        f"requests: {result.requests_made} ({result.retried} retried)"
    )
    say(audit_cli.counts_line(result))
    for line in audit_cli.problem_lines(result.problems(), limit):
        say(line)
    if report_path:
        say(f"Report: {report_path}")
    status = audit_console.run_status([result], strict)
    say(audit_console.exit_line(
        status, findings=result.finding_count, errors=result.error_count, strict=strict,
    ))
    return status


def _run_one(args, controller, multiple):
    cfg = args._config
    try:
        options = resolve_options(args, cfg, controller)
    except audit_rules.RulesError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    say(f"Logging in to {controller.name}")
    token = login(controller, get_token)
    if token is None:
        return 1

    client = audit_engine.AuditClient(
        controller,
        token,
        delay=options["delay"],
        retries=options["retries"],
        timeout=args.timeout,
        refresh=lambda: get_token(controller),
    )
    try:
        result = audit_engine.run_audit(
            client,
            args._rules,
            baseline_ref=options["baseline"],
            site_patterns=options["sites"],
            types=options["types"],
            release=controller.version.text,
            log=say,
        )
    except audit_engine.AuditError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    base = config.output_base(args.output, "site_audit", controller, multiple)
    path = Path(f"{base}.xlsx")
    if not audit_report.write_workbook(result, path):
        print(f"Error: {MISSING_MESSAGE}", file=sys.stderr)
        return 1
    return print_summary(result, path, strict=args.fail_on_findings)


def main(argv=None, *, prog=None):
    audit_console.line_buffered()
    if _IMPORT_ERROR is not None:
        return audit_console.cannot_start(_IMPORT_ERROR)
    parser = build_parser(prog)
    args = parser.parse_args(argv)
    args._parser = parser
    if args.baseline_controller:
        return audit_console.fail(
            parser,
            "--baseline-controller belongs to the controller audit. Run settings_audit.py "
            "(cct-settings-audit) to compare controllers; this command audits the sites of one.",
        )
    try:
        audit_cli.load_rules(args)
    except audit_rules.RulesError as exc:
        return audit_console.fail(parser, str(exc))
    if args.list_settings:
        audit_cli.print_settings(args._rules)
        return 0
    if not HAS_OPENPYXL:
        print(f"Error: {MISSING_MESSAGE}", file=sys.stderr)
        return 1
    return config.run_for_controllers(args, _run_one)


if __name__ == "__main__":
    sys.exit(main())
