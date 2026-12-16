"""
Option and report helpers shared by the audit commands (cct-settings-audit,
cct-site-audit). Library module: prints nothing on its own. The commands are
settings_audit.py (controllers) and site_audit.py (sites of one controller).
"""

import audit_console
import audit_engine
import audit_rules
import config


def known_controllers():
    try:
        names = [c.name for c in config.load_controllers()]
    except Exception:
        return ""
    return f"Configured controllers: {', '.join(names)}" if names else ""


def add_common_arguments(parser, output_help):
    """Options both audit commands share."""
    common = parser.add_argument_group("audit options")
    common.add_argument(
        "--config",
        metavar="FILE",
        help="JSON audit config (see the .example.json files and the README).",
    )
    common.add_argument("-o", "--output", default=None, metavar="NAME", help=output_help)
    common.add_argument(
        "--delay",
        type=float,
        default=None,
        help=f"Minimum seconds between requests (default: {audit_engine.DEFAULT_DELAY})",
    )
    common.add_argument(
        "--retries",
        type=int,
        default=None,
        help=(
            "Retries per request on 429, gateway errors and connection errors "
            f"(default: {audit_engine.DEFAULT_RETRIES})"
        ),
    )
    common.add_argument(
        "--timeout",
        type=float,
        default=audit_engine.DEFAULT_TIMEOUT,
        help=f"Seconds to wait for each request (default: {audit_engine.DEFAULT_TIMEOUT})",
    )
    common.add_argument(
        "--list-settings",
        action="store_true",
        help="Print the checks and how each is classified, then exit.",
    )
    audit_console.add_strict_argument(common)
    return common


def load_rules(args):
    """Read --config and apply its rule overrides: sets args._config and args._rules."""
    args._config = audit_rules.load_config(args.config) if args.config else {}
    args._rules = audit_rules.apply_overrides(args._config.get("rules"))


def pacing(args, cfg):
    """(delay, retries): the command-line value, else the config file's, else the default."""
    delay = args.delay if args.delay is not None else cfg.get("delay", audit_engine.DEFAULT_DELAY)
    retries = args.retries if args.retries is not None else cfg.get("retries", audit_engine.DEFAULT_RETRIES)
    return delay, retries


def print_settings(rules):
    audit_console.say(f"{'Setting':<36} {'Mode':<9} {'Expected':<10} Description")
    for key, category, label, mode, expected, _paths in audit_rules.describe_rules(rules):
        audit_console.say(f"{key:<36} {mode:<9} {expected:<10} {category}: {label}")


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


def counts_line(result):
    counts = result.counts()
    return (
        f"PASS {counts[audit_engine.PASS]}  FAIL {counts[audit_engine.FAIL]}  "
        f"ERROR {counts[audit_engine.ERROR]}  N/A {counts[audit_engine.NA]}"
    )


if __name__ == "__main__":
    raise SystemExit(audit_rules.library_notice("audit_cli.py"))
