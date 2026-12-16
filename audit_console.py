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


EXIT_MEANING = {
    0: "no findings",
    1: "could not run",
}


def exit_line(status, report_sheets="the Failures sheet of the report"):
    """The closing line that says what the exit status means."""
    if status == 2:
        return f"Exit status 2: findings reported (see {report_sheets})"
    return f"Exit status {status}: {EXIT_MEANING.get(status, 'see above')}"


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
