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


def run_status(parts):
    """
    Exit status of a completed run. `parts` have .unusable.

    Exit codes are about producing the report: 1 when a part could not be read
    at all, else 0. What the report contains never changes the status.
    """
    return 1 if any(part.unusable for part in parts) else 0


def _plural(count, word):
    return f"{count} {word}" + ("" if count == 1 else "s")


def exit_line(status, report_sheets="the Failures sheet of the report", *, findings=0, errors=0):
    """The closing line: what the run reported and the exit status."""
    if status == 1:
        return "Exit status 1: could not run"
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
