"""
Read-only audit: are Catalyst Center settings in sync across locations (sites)?

Compares every selected site with a baseline site and writes an Excel report
(Summary, Matrix, Values, Failures, Rules sheets) plus a console summary.

Each setting has one of two kinds of check, set in audit_rules.py and
adjustable with --config:

  presence  site specific values (NTP, AAA, DNS, DHCP servers, banner, time
            zone, ...). Values may differ per site. The setting only has to be
            set; a value inherited from a parent site counts as set.
  match     settings with no site specific value (telemetry switches, ...).
            Must equal the baseline site's value.

With --compare-controllers it instead compares the Global-level settings of
separate Catalyst Center deployments (the controllers in controllers.env) with
one baseline controller. Site names are not used; only the Global site is read.

Exit status: 0 all checks passed, 2 a check failed or a setting could not be
read, 1 the audit could not run.

Examples:
  python settings_audit.py --baseline "Global/Area/site_a"
  python settings_audit.py --baseline "Global/Area/site_a" --site "Global/Area/*" --type building
  python settings_audit.py --config audit.json --all -o settings_audit
  python settings_audit.py --compare-controllers --baseline-controller controller_a --all
  python settings_audit.py --list-settings
"""

import argparse
import sys
from datetime import datetime
from pathlib import Path

import audit_compare
import audit_engine
import audit_report
import audit_rules
import config
from auth import get_token


def build_parser():
    parser = argparse.ArgumentParser(
        description=(
            "Audit per-site settings against a baseline site and write an Excel report. "
            "Read-only."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  %(prog)s --baseline \"Global/Area/site_a\"\n"
            "  %(prog)s --baseline \"Global/Area/site_a\" --site \"Global/Area/*\" --type building\n"
            "  %(prog)s --config audit.json --all -o settings_audit\n"
            "  %(prog)s --list-settings\n"
        ),
    )
    parser.add_argument(
        "--baseline",
        metavar="SITE",
        help="Baseline site: full name (Global/Area/Site), unique name, or id. "
        "Required when any setting must match the baseline.",
    )
    parser.add_argument(
        "--site",
        action="append",
        default=None,
        metavar="PATTERN",
        help="Site to audit: full name, id, or glob such as 'Global/Area/*'. "
        "Repeat for more than one. Default: every site.",
    )
    parser.add_argument(
        "--type",
        action="append",
        default=None,
        choices=("area", "building", "floor"),
        dest="types",
        help="Only audit sites of this type. Repeat for more than one. Default: all types.",
    )
    parser.add_argument(
        "--config",
        metavar="FILE",
        help="JSON file with baseline, sites, types, rules and per-controller overrides.",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        metavar="NAME",
        help="Output base name without extension (default: settings_audit_TIMESTAMP)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=None,
        help=f"Minimum seconds between requests (default: {audit_engine.DEFAULT_DELAY})",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=None,
        help="Retries per request on 429, gateway errors and connection errors "
        f"(default: {audit_engine.DEFAULT_RETRIES})",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=audit_engine.DEFAULT_TIMEOUT,
        help=f"Seconds to wait for each request (default: {audit_engine.DEFAULT_TIMEOUT})",
    )
    parser.add_argument(
        "--compare-controllers",
        action="store_true",
        help="Compare the Global-level settings of separate controllers instead of the sites "
        "of one controller. Needs --baseline-controller; other controllers come from "
        "--controller / --all.",
    )
    parser.add_argument(
        "--baseline-controller",
        metavar="NAME",
        help="With --compare-controllers: the NAME= label in controllers.env of the controller "
        "that is the reference. It is always included.",
    )
    parser.add_argument(
        "--list-settings",
        action="store_true",
        help="Print the checks and how each is classified, then exit.",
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

    return {
        "baseline": pick("baseline", args.baseline),
        "sites": _as_list(pick("sites", args.site), "sites"),
        "types": _as_list(pick("types", args.types), "types"),
        "delay": args.delay if args.delay is not None else cfg.get("delay", audit_engine.DEFAULT_DELAY),
        "retries": (
            args.retries if args.retries is not None else cfg.get("retries", audit_engine.DEFAULT_RETRIES)
        ),
    }


def print_settings(rules):
    print(f"{'Setting':<36} {'Mode':<9} {'Expected':<10} Description")
    for key, category, label, mode, expected, _paths in audit_rules.describe_rules(rules):
        print(f"{key:<36} {mode:<9} {expected:<10} {category}: {label}")


def print_summary(result, report_path, limit=25):
    counts = result.counts()
    baseline = audit_engine.site_name(result.baseline) if result.baseline else "(none)"
    print()
    print(f"Release {result.release}; baseline {baseline}")
    print(
        f"Sites audited: {len(result.sites)}; settings per site: {len(result.rules)}; "
        f"requests: {result.requests_made} ({result.retried} retried)"
    )
    print(
        f"PASS {counts[audit_engine.PASS]}  FAIL {counts[audit_engine.FAIL]}  "
        f"ERROR {counts[audit_engine.ERROR]}  N/A {counts[audit_engine.NA]}"
    )
    problems = result.problems()
    for cell in problems[:limit]:
        detail = cell.reason
        if cell.status == audit_engine.FAIL and cell.mode == "match":
            detail = f"{cell.reason}: found {cell.value}, expected {cell.expected}"
        print(f"  {cell.status:<5} {cell.site_name}: {cell.key}: {detail}")
    if len(problems) > limit:
        print(f"  ... and {len(problems) - limit} more (see the Failures sheet)")
    if report_path:
        print(f"Report: {report_path}")


def print_compare_summary(result, report_path, limit=25):
    counts = result.counts()
    print()
    print(f"Baseline controller {result.baseline['id']}; controllers compared: {len(result.sites)}")
    for entry in result.entries:
        note = f" - {entry.note}" if entry.note else ""
        print(f"  {entry.name} ({entry.role}): release {entry.release or 'unknown'}{note}")
    print(f"Settings per controller: {len(result.rules)}; requests: {result.requests_made} ({result.retried} retried)")
    print(
        f"PASS {counts[audit_engine.PASS]}  FAIL {counts[audit_engine.FAIL]}  "
        f"ERROR {counts[audit_engine.ERROR]}  N/A {counts[audit_engine.NA]}"
    )
    problems = result.problems()
    for cell in problems[:limit]:
        detail = cell.reason
        if cell.status == audit_engine.FAIL and cell.mode == "match":
            detail = f"{cell.reason}: found {cell.value}, expected {cell.expected}"
        print(f"  {cell.status:<5} {cell.site_name}: {cell.key}: {detail}")
    if len(problems) > limit:
        print(f"  ... and {len(problems) - limit} more (see the Failures sheet)")
    if report_path:
        print(f"Report: {report_path}")


def _compare_options(args, cfg):
    name = args.baseline_controller or cfg.get("baseline_controller")
    if not name:
        raise audit_engine.AuditError("--compare-controllers needs --baseline-controller NAME")
    used = [flag for flag, value in (("--baseline", args.baseline), ("--site", args.site),
                                      ("--type", args.types)) if value]
    if used:
        raise audit_engine.AuditError(
            f"{', '.join(used)} apply to site audits, not --compare-controllers "
            "(only the Global site is compared)"
        )
    delay = args.delay if args.delay is not None else cfg.get("delay", audit_engine.DEFAULT_DELAY)
    retries = args.retries if args.retries is not None else cfg.get("retries", audit_engine.DEFAULT_RETRIES)
    return name, delay, retries


def _compare_controllers(args):
    try:
        name, delay, retries = _compare_options(args, args._config)
        configured = config.load_controllers()
        by_name = {c.name: c for c in configured}
        if name not in by_name:
            raise audit_engine.AuditError(
                f"baseline controller {name!r} is not configured. "
                f"Known controllers: {', '.join(by_name) or '(none)'}"
            )
        selected = config.select_controllers(
            configured,
            names=args.controller,
            all_controllers=bool(args.all),
        )
        others = [c for c in selected if c.name != name]
        result = audit_compare.run_compare(
            by_name[name],
            others,
            args._rules,
            login=get_token,
            delay=delay,
            retries=retries,
            timeout=args.timeout,
        )
    except (audit_engine.AuditError, config.ControllerConfigError, config.ControllerSelectionError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = Path(f"{args.output or f'controller_audit_{ts}'}.xlsx")
    if not audit_report.write_compare_workbook(result, path):
        print("openpyxl is required to write the Excel report", file=sys.stderr)
        return 1
    print_compare_summary(result, path)
    return result.exit_status


def _run_one(args, controller, multiple):
    cfg = args._config
    try:
        options = resolve_options(args, cfg, controller)
    except audit_rules.RulesError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    try:
        token = get_token(controller)
    except Exception as e:
        print(f"Error obtaining token: {e}", file=sys.stderr)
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
        )
    except audit_engine.AuditError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = config.location_output_base(args.output or f"settings_audit_{ts}", controller, multiple)
    path = Path(f"{base}.xlsx")
    if not audit_report.write_workbook(result, path):
        print("openpyxl is required to write the Excel report", file=sys.stderr)
        return 1
    print_summary(result, path)
    return result.exit_status


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        args._config = audit_rules.load_config(args.config) if args.config else {}
        args._rules = audit_rules.apply_overrides(args._config.get("rules"))
    except audit_rules.RulesError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if args.list_settings:
        print_settings(args._rules)
        return 0
    if not audit_report.HAS_OPENPYXL:
        print("openpyxl is required to write the Excel report", file=sys.stderr)
        return 1
    if args.baseline_controller and not args.compare_controllers:
        print("Error: --baseline-controller needs --compare-controllers", file=sys.stderr)
        return 1
    if args.compare_controllers:
        return _compare_controllers(args)
    return config.run_for_controllers(args, _run_one)


if __name__ == "__main__":
    sys.exit(main())
