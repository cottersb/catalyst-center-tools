"""
Read-only audit of Catalyst Center settings. Entry point: cct-settings-audit
(this script). audit_rules.py, audit_engine.py, audit_compare.py and
audit_report.py are libraries and print nothing when run on their own.

Default: compare separate Catalyst Center deployments (the controllers in
controllers.env). The Global-level settings of each controller are checked
against one baseline controller (--baseline-controller NAME). Site names and
hierarchies are not used.

--per-site (or the cct-site-audit command): audit the sites of one controller
against a baseline site (--baseline SITE) instead.

Each setting has one of two kinds of check, set in audit_rules.py and
adjustable with --config:

  presence  deployment or site specific values (NTP, AAA, DNS, DHCP servers,
            banner, time zone, ...). Values may differ. The setting only has
            to be set; in the per-site audit a value inherited from a parent
            site counts as set.
  match     settings with no variable value (telemetry switches, ...). Must
            equal the baseline controller's (or baseline site's) value.

Both modes write an Excel report and print progress and a summary.

Exit status: 0 all checks passed, 2 a check failed or a setting could not be
read, 1 the audit could not run.

Examples:
  python settings_audit.py --baseline-controller controller_a --all
  python settings_audit.py --baseline-controller controller_a --controller controller_b -o controller_audit
  python settings_audit.py --per-site --baseline "Global/Area/site_a" --type building
  python settings_audit.py --list-settings
"""

import argparse
import sys
from datetime import datetime
from pathlib import Path

try:
    import audit_compare
    import audit_engine
    import audit_report
    import audit_rules
    import config
    from auth import get_token
except Exception as _exc:  # config.py reads controllers.env while importing
    _IMPORT_ERROR = _exc
    get_token = None
else:
    _IMPORT_ERROR = None

CONTROLLER_HELP = "controller comparison (default)"
SITE_HELP = "per-site audit (--per-site)"


def build_parser(prog=None):
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Compare Catalyst Center settings and write an Excel report. Read-only. "
            "By default, compares the Global-level settings of separate controllers "
            "(controllers.env) with a baseline controller. With --per-site, compares the "
            "sites of one controller with a baseline site."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  %(prog)s --baseline-controller controller_a --all\n"
            "  %(prog)s --baseline-controller controller_a --controller controller_b -o controller_audit\n"
            "  %(prog)s --per-site --baseline \"Global/Area/site_a\" --type building\n"
            "  %(prog)s --list-settings\n"
            "\n"
            "Run this script (cct-settings-audit / settings_audit.py). The audit_*.py files\n"
            "are libraries. cct-site-audit is the same tool with --per-site preselected."
        ),
    )
    modes = parser.add_argument_group("mode")
    modes.add_argument(
        "--per-site",
        action="store_true",
        help="Audit the sites of one controller against a baseline site instead of "
        "comparing controllers. Same as the cct-site-audit command.",
    )
    modes.add_argument(
        "--compare-controllers",
        action="store_true",
        help="Compare controllers. This is the default; the flag is accepted for compatibility.",
    )

    compare = parser.add_argument_group(CONTROLLER_HELP)
    compare.add_argument(
        "--baseline-controller",
        metavar="NAME",
        help="The controller (NAME= label in controllers.env) that is the reference. "
        "Required. It is always included; the others come from --controller / --all.",
    )

    site = parser.add_argument_group(SITE_HELP)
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

    common = parser.add_argument_group("both modes")
    common.add_argument(
        "--config",
        metavar="FILE",
        help="JSON file with baseline_controller / baseline, sites, types, rules and "
        "per-controller overrides.",
    )
    common.add_argument(
        "-o",
        "--output",
        default=None,
        metavar="NAME",
        help="Output base name without extension "
        "(default: controller_audit_TIMESTAMP, or settings_audit_TIMESTAMP with --per-site)",
    )
    common.add_argument(
        "--delay",
        type=float,
        default=None,
        help="Minimum seconds between requests (default: 0.1)",
    )
    common.add_argument(
        "--retries",
        type=int,
        default=None,
        help="Retries per request on 429, gateway errors and connection errors (default: 3)",
    )
    common.add_argument(
        "--timeout",
        type=float,
        default=60,
        help="Seconds to wait for each request (default: 60)",
    )
    common.add_argument(
        "--list-settings",
        action="store_true",
        help="Print the checks and how each is classified, then exit.",
    )
    config.add_controller_arguments(parser)
    return parser


def _line_buffered():
    """Show progress as it happens even when output is piped or redirected."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(line_buffering=True)
            except Exception:
                pass


def say(message=""):
    print(message, flush=True)


def _fail(parser, message, *hints):
    """Usage, the error, and optional hints on stderr. Returns 1."""
    parser.print_usage(sys.stderr)
    print(f"Error: {message}", file=sys.stderr)
    for hint in hints:
        print(hint, file=sys.stderr)
    return 1


def _known_controllers():
    try:
        names = [c.name for c in config.load_controllers()]
    except Exception:
        return ""
    return f"Configured controllers: {', '.join(names)}" if names else ""


# --- per-site options -----------------------------------------------------------------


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


# --- console ---------------------------------------------------------------------------


def print_settings(rules):
    say(f"{'Setting':<36} {'Mode':<9} {'Expected':<10} Description")
    for key, category, label, mode, expected, _paths in audit_rules.describe_rules(rules):
        say(f"{key:<36} {mode:<9} {expected:<10} {category}: {label}")


def problem_lines(problems, limit=25):
    """
    One line per failed check. Errors that share a site and reason (for example a
    controller that could not be reached) are listed once with a count.
    """
    lines = []
    grouped = {}
    for cell in problems:
        if cell.status == audit_engine.ERROR:
            grouped.setdefault((cell.site_name, cell.reason), []).append(cell)
        else:
            detail = cell.reason
            if cell.mode == "match":
                detail = f"{cell.reason}: found {cell.value}, expected {cell.expected}"
            lines.append(f"  {cell.status:<5} {cell.site_name}: {cell.key}: {detail}")
    for (name, reason), cells in grouped.items():
        keys = cells[0].key if len(cells) == 1 else f"{len(cells)} settings"
        lines.append(f"  {audit_engine.ERROR:<5} {name}: {keys}: {reason[:200]}")
    shown = lines[:limit]
    if len(lines) > limit:
        shown.append(f"  ... and {len(lines) - limit} more (see the Failures sheet)")
    return shown


def _counts_line(result):
    counts = result.counts()
    return (
        f"PASS {counts[audit_engine.PASS]}  FAIL {counts[audit_engine.FAIL]}  "
        f"ERROR {counts[audit_engine.ERROR]}  N/A {counts[audit_engine.NA]}"
    )


def print_summary(result, report_path, limit=25):
    baseline = audit_engine.site_name(result.baseline) if result.baseline else "(none)"
    say()
    say(f"Release {result.release}; baseline {baseline}")
    say(
        f"Sites audited: {len(result.sites)}; settings per site: {len(result.rules)}; "
        f"requests: {result.requests_made} ({result.retried} retried)"
    )
    say(_counts_line(result))
    for line in problem_lines(result.problems(), limit):
        say(line)
    if report_path:
        say(f"Report: {report_path}")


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
    say(_counts_line(result))
    for line in problem_lines(result.problems(), limit):
        say(line)
    if report_path:
        say(f"Report: {report_path}")


# --- controller comparison (default) -------------------------------------------------


def _compare_controllers(args):
    parser = args._parser
    cfg = args._config
    name = args.baseline_controller or cfg.get("baseline_controller")
    if not name:
        return _fail(
            parser,
            "--baseline-controller NAME is required (the NAME= label of the reference "
            "controller in controllers.env).",
            _known_controllers(),
            "To compare the sites of one controller instead, add --per-site "
            "(or run cct-site-audit).",
        )
    used = [flag for flag, value in (("--baseline", args.baseline), ("--site", args.site),
                                      ("--type", args.types)) if value]
    if used:
        return _fail(
            parser,
            f"{', '.join(used)} apply to the per-site audit. Add --per-site (or run "
            "cct-site-audit); controller comparison reads only the Global site.",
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
            return _fail(parser, f"baseline controller {name!r} is not configured.", *hints)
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
        return _fail(parser, str(exc))

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = Path(f"{args.output or f'controller_audit_{ts}'}.xlsx")
    if not audit_report.write_compare_workbook(result, path):
        print("Error: openpyxl is required to write the Excel report", file=sys.stderr)
        return 1
    print_compare_summary(result, path)
    return result.exit_status


# --- per-site audit ---------------------------------------------------------------------


def _run_one(args, controller, multiple):
    cfg = args._config
    try:
        options = resolve_options(args, cfg, controller)
    except audit_rules.RulesError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    say(f"Logging in to {controller.name}")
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
            log=say,
        )
    except audit_engine.AuditError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = config.location_output_base(args.output or f"settings_audit_{ts}", controller, multiple)
    path = Path(f"{base}.xlsx")
    if not audit_report.write_workbook(result, path):
        print("Error: openpyxl is required to write the Excel report", file=sys.stderr)
        return 1
    print_summary(result, path)
    return result.exit_status


def _per_site(args):
    parser = args._parser
    if args.compare_controllers:
        return _fail(parser, "--per-site and --compare-controllers cannot be combined.")
    if args.baseline_controller:
        return _fail(
            parser,
            "--baseline-controller belongs to the controller comparison, which is the "
            "default. Remove --per-site to use it.",
        )
    return config.run_for_controllers(args, _run_one)


def main(argv=None, *, per_site=False, prog=None):
    _line_buffered()
    if _IMPORT_ERROR is not None:
        print(f"Error: cannot start: {_IMPORT_ERROR}", file=sys.stderr)
        print(
            "Check controllers.env and .env (see controllers.env.example and .env.example).",
            file=sys.stderr,
        )
        return 1

    parser = build_parser(prog)
    args = parser.parse_args(argv)
    args._parser = parser
    args.per_site = args.per_site or per_site
    try:
        args._config = audit_rules.load_config(args.config) if args.config else {}
        args._rules = audit_rules.apply_overrides(args._config.get("rules"))
    except audit_rules.RulesError as exc:
        return _fail(parser, str(exc))
    if args.list_settings:
        print_settings(args._rules)
        return 0
    if not audit_report.HAS_OPENPYXL:
        print("Error: openpyxl is required to write the Excel report", file=sys.stderr)
        return 1
    if args.per_site:
        return _per_site(args)
    return _compare_controllers(args)


def site_main(argv=None):
    """cct-site-audit: the per-site audit."""
    return main(argv, per_site=True, prog="cct-site-audit")


if __name__ == "__main__":
    sys.exit(main())
