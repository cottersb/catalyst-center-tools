"""
Console output shared by the audit commands. Depends on nothing else, so it
still works when controllers.env fails to load. Library module: prints nothing
on its own.
"""

import sys


def line_buffered():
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


STRICT_HELP = (
    "Exit with status 2 when the run reports findings or errors (for automation and CI). "
    "By default a completed run exits 0: findings are results, not failures."
)


def add_strict_argument(parser):
    """--fail-on-findings (alias --strict): the opt-in that restores exit status 2."""
    parser.add_argument(
        "--fail-on-findings", "--strict", dest="fail_on_findings", action="store_true", help=STRICT_HELP,
    )


def run_status(parts, strict=False):
    """
    Exit status of a completed run. `parts` have .unusable, .has_findings.

    1 when a part could not be read at all, else 2 when strict and anything was
    reported, else 0.
    """
    if any(part.unusable for part in parts):
        return 1
    if strict and any(part.has_findings for part in parts):
        return 2
    return 0


def findings_status(found, strict=False):
    """Exit status of a completed run of a tool with no unreadable parts."""
    return 2 if found and strict else 0


def _plural(count, word):
    return f"{count} {word}" + ("" if count == 1 else "s")


def exit_line(status, report_sheets="the Failures sheet of the report", *, findings=0, errors=0,
              strict=False):
    """
    The closing line that says what the exit status means.

    Without --fail-on-findings a completed run is "Audit complete" with exit
    status 0, whatever it reports. With it, the status says whether anything
    was reported.
    """
    if status == 1:
        return "Exit status 1: could not run"
    if status == 2:
        return f"Exit status 2: findings reported (see {report_sheets})"
    if strict:
        return "Exit status 0: no findings"
    reported = []
    if findings:
        reported.append(_plural(findings, "finding"))
    if errors:
        reported.append(_plural(errors, "error"))
    if not reported:
        return "Audit complete: no findings. Exit status 0."
    return f"Audit complete: {' and '.join(reported)} reported (see {report_sheets}). Exit status 0."


def fail(parser, message, *hints):
    """Usage, the error, and optional hints on stderr. Returns 1."""
    parser.print_usage(sys.stderr)
    print(f"Error: {message}", file=sys.stderr)
    for hint in hints:
        print(hint, file=sys.stderr)
    print(exit_line(1), file=sys.stderr)
    return 1


def cannot_start(error):
    """The one message for a controllers.env / .env that does not load. Returns 1."""
    print(f"Error: cannot start: {error}", file=sys.stderr)
    print(
        "Check controllers.env and .env (see controllers.env.example and .env.example).",
        file=sys.stderr,
    )
    print(exit_line(1), file=sys.stderr)
    return 1


if __name__ == "__main__":
    import audit_rules

    raise SystemExit(audit_rules.library_notice("audit_console.py"))
