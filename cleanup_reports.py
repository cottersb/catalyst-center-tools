"""
Remove locally generated report files older than a retention window.

Finds Excel and CSV reports written by the tools (timestamped names such as
controller_audit_YYYYMMDD_HHMMSS.xlsx), groups them by family (basename with
the timestamp removed), and deletes files older than the retention window
while always keeping at least one copy of each family.

Default is a dry run. Pass --apply to delete.

Examples:
  python cleanup_reports.py
  python cleanup_reports.py --days 14
  python cleanup_reports.py --dir /path/to/reports --apply
"""

import argparse
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

import app_version

# Matches the local timestamp config.timestamp() embeds in default output names.
_TIMESTAMP = re.compile(r"_\d{8}_\d{6}")
_REPORT_SUFFIXES = {".xlsx", ".csv"}
DEFAULT_DAYS = 30


def report_family(path):
    """
    Family key for a report path: stem with YYYYMMDD_HHMMSS removed, plus suffix.

    Only the run timestamp is stripped. A location / site-code prefix from a
    multi-controller run stays in the family, so reports for different
    locations are never collapsed together when pruning.

    Examples:
      controller_audit_20260101_120000.xlsx -> controller_audit.xlsx
      site_a_controller_audit_20260101_120000.xlsx -> site_a_controller_audit.xlsx
      site_b_controller_audit_20260101_120000.xlsx -> site_b_controller_audit.xlsx
      site_a_redundancy_20260101_120000_summary.csv -> site_a_redundancy_summary.csv
    """
    path = Path(path)
    stem = _TIMESTAMP.sub("", path.stem)
    return f"{stem}{path.suffix.lower()}"


def is_report_artifact(path):
    """True for a timestamped .xlsx / .csv the tools write."""
    path = Path(path)
    if not path.is_file():
        return False
    if path.suffix.lower() not in _REPORT_SUFFIXES:
        return False
    return bool(_TIMESTAMP.search(path.stem))


def list_report_files(directory):
    """Report artifacts directly under directory (not recursive)."""
    root = Path(directory)
    if not root.is_dir():
        raise FileNotFoundError(f"Not a directory: {root}")
    return sorted(path for path in root.iterdir() if is_report_artifact(path))


def plan_deletions(paths, *, days=DEFAULT_DAYS, now=None):
    """
    Return (to_delete, kept) path lists.

    A file is eligible when its modification time is older than days.
    Within each family, never delete the last remaining file: if every copy is
    old, keep the newest. Families keep location / site-code prefixes, so each
    location is retained independently.
    """
    if days < 0:
        raise ValueError("days must be 0 or greater")
    if now is None:
        now = time.time()
    cutoff = now - (days * 86400)

    by_family = defaultdict(list)
    for path in paths:
        path = Path(path)
        by_family[report_family(path)].append(path)

    to_delete = []
    kept = []
    for family in sorted(by_family):
        members = sorted(by_family[family], key=lambda p: (p.stat().st_mtime, p.name))
        old = [path for path in members if path.stat().st_mtime < cutoff]
        recent = [path for path in members if path.stat().st_mtime >= cutoff]
        if recent:
            # Safe to remove every old copy; at least one recent remains.
            to_delete.extend(old)
            kept.extend(recent)
            continue
        if not old:
            kept.extend(members)
            continue
        # All copies are old: keep the newest, delete the rest.
        survivors = members[-1:]
        victims = members[:-1]
        kept.extend(survivors)
        to_delete.extend(victims)

    to_delete.sort(key=lambda p: p.name)
    kept.sort(key=lambda p: p.name)
    return to_delete, kept


def format_age_days(path, now):
    age = max(0.0, now - path.stat().st_mtime)
    return age / 86400.0


def delete_files(paths):
    """
    Unlink each path. Returns (deleted_count, error_messages).

    Continues after individual failures so a locked file does not skip the rest.
    """
    deleted = 0
    errors = []
    for path in paths:
        path = Path(path)
        try:
            path.unlink()
            deleted += 1
        except OSError as exc:
            errors.append(f"Error deleting {path.name}: {exc}")
    return deleted, errors


def build_parser():
    parser = argparse.ArgumentParser(
        description=(
            "List or delete locally generated report files older than a retention "
            "window, keeping at least one copy of each report family."
        ),
    )
    app_version.add_version_argument(parser)
    parser.add_argument(
        "--days",
        type=int,
        default=DEFAULT_DAYS,
        metavar="N",
        help=f"Delete files older than N days (default: {DEFAULT_DAYS})",
    )
    parser.add_argument(
        "--dir",
        dest="directory",
        default=".",
        metavar="PATH",
        help="Directory to scan (default: current working directory)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Delete eligible files. Without this flag, only list what would be removed.",
    )
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.days < 0:
        print("Error: --days must be 0 or greater.", file=sys.stderr)
        return 1

    try:
        files = list_report_files(args.directory)
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    now = time.time()
    to_delete, _kept = plan_deletions(files, days=args.days, now=now)

    root = Path(args.directory).resolve()
    print(f"Directory: {root}")
    print(f"Retention: {args.days} day(s)")
    print(f"Report files found: {len(files)}")

    if not to_delete:
        print("Nothing to delete.")
        return 0

    mode = "Deleting" if args.apply else "Would delete"
    print(f"{mode} {len(to_delete)} file(s):")
    for path in to_delete:
        age = format_age_days(path, now)
        family = report_family(path)
        print(f"  {path.name}  (family {family}, {age:.1f} days old)")

    if not args.apply:
        print("Dry run only. Pass --apply to delete.")
        return 0

    deleted, error_messages = delete_files(to_delete)
    for message in error_messages:
        print(message, file=sys.stderr)
    if error_messages:
        print(f"Deleted {deleted} file(s); {len(error_messages)} failed.")
        return 1
    print(f"Deleted {deleted} file(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
