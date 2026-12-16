"""
Mass-update Catalyst Center buildings (address + GPS) via the Intent API (2.3.7.9 through 3.2.3).

Workflow
--------
1. Export current buildings to a CSV template (optional but recommended):
       python update_buildings.py export -o buildings_current.csv

2. Edit the CSV: fix address, latitude, longitude, country as needed.
   Identify rows by site_id (preferred) or site_name_hierarchy.

3. Dry-run (default — no API writes):
       python update_buildings.py apply -i buildings_corrected.csv

4. Apply for real:
       python update_buildings.py apply -i buildings_corrected.csv --commit

API
---
  GET  /dna/intent/api/v1/site?type=building
  PUT  /dna/intent/api/v1/site/{siteId}
  Doc: https://developer.cisco.com/docs/catalyst-center/2-3-7-9/update-site/

Safety
------
  - Default is dry-run; --commit is required to write.
  - Only type=building is updated (areas/floors are ignored).
  - Missing CSV fields are filled from the live building so required API
    fields (name, parentName, latitude, longitude) are always sent.
"""

import argparse
import csv
import sys
from pathlib import Path

import config
from auth import get_token
from sites import (
    build_update_payload,
    extract_task_id,
    get_buildings,
    update_building,
)
from task_status import wait_for_task

# CSV columns written by export and accepted on apply
CSV_FIELDS = [
    "site_id",
    "name",
    "parent_name",
    "site_name_hierarchy",
    "address",
    "latitude",
    "longitude",
    "country",
]


def export_buildings(path, token, controller=None):
    """Write all buildings currently in Catalyst Center to CSV."""
    buildings = get_buildings(token, controller=controller)
    path = Path(path)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for b in buildings:
            writer.writerow({
                "site_id": b.get("site_id") or "",
                "name": b.get("name") or "",
                "parent_name": b.get("parent_name") or "",
                "site_name_hierarchy": b.get("site_name_hierarchy") or "",
                "address": b.get("address") or "",
                "latitude": "" if b.get("latitude") is None else b.get("latitude"),
                "longitude": "" if b.get("longitude") is None else b.get("longitude"),
                "country": b.get("country") or "",
            })
    print(f"Exported {len(buildings)} building(s) to {path}")
    return len(buildings)


def load_csv_rows(path):
    """Load correction rows from CSV; skip blank lines."""
    path = Path(path)
    if not path.is_file():
        raise Exception(f"Input CSV not found: {path}")

    with path.open("r", newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            raise Exception("CSV has no header row")

        # Normalize headers (strip whitespace / BOM already handled by utf-8-sig)
        field_map = {h: h.strip() for h in reader.fieldnames if h}
        rows = []
        for raw in reader:
            row = {field_map.get(k, k): (v.strip() if isinstance(v, str) else v) for k, v in raw.items() if k}
            # Skip completely empty rows
            if not any(row.get(f) for f in CSV_FIELDS if row.get(f)):
                continue
            rows.append(row)
    return rows


def index_buildings(buildings):
    """Build lookup maps: by site_id and by site_name_hierarchy (case-sensitive)."""
    by_id = {}
    by_hierarchy = {}
    by_name_parent = {}
    for b in buildings:
        sid = b.get("site_id")
        if sid:
            by_id[sid] = b
        hier = b.get("site_name_hierarchy")
        if hier:
            by_hierarchy[hier] = b
        key = (b.get("name") or "", b.get("parent_name") or "")
        if key[0]:
            by_name_parent[key] = b
    return by_id, by_hierarchy, by_name_parent


def match_building(row, by_id, by_hierarchy, by_name_parent):
    """Resolve a CSV row to a live building record."""
    site_id = (row.get("site_id") or "").strip()
    if site_id and site_id in by_id:
        return by_id[site_id]

    hier = (row.get("site_name_hierarchy") or "").strip()
    if hier and hier in by_hierarchy:
        return by_hierarchy[hier]

    name = (row.get("name") or "").strip()
    parent = (row.get("parent_name") or "").strip()
    if name and parent and (name, parent) in by_name_parent:
        return by_name_parent[(name, parent)]

    return None


def _csv_float(row, key):
    value = row.get(key)
    if value is None or value == "":
        return None
    return float(value)


def merge_update_fields(row, building):
    """
    Merge CSV corrections onto the live building.

    CSV wins when non-empty; otherwise keep live values so the PUT always
    has the required name/parentName/latitude/longitude.
    """
    name = (row.get("name") or "").strip() or building.get("name")
    parent_name = (row.get("parent_name") or "").strip() or building.get("parent_name")

    lat = _csv_float(row, "latitude")
    if lat is None:
        lat = building.get("latitude")

    lon = _csv_float(row, "longitude")
    if lon is None:
        lon = building.get("longitude")

    address = row.get("address")
    if address is None or address == "":
        address = building.get("address") or ""

    country = row.get("country")
    if country is None or country == "":
        country = building.get("country") or ""

    missing = []
    if not name:
        missing.append("name")
    if not parent_name:
        missing.append("parent_name")
    if lat is None:
        missing.append("latitude")
    if lon is None:
        missing.append("longitude")
    if missing:
        raise ValueError(f"missing required field(s): {', '.join(missing)}")

    return {
        "name": name,
        "parent_name": parent_name,
        "latitude": lat,
        "longitude": lon,
        "address": address,
        "country": country,
    }


def fields_changed(building, fields):
    """Return dict of fields that differ from the live building (for dry-run output)."""
    changes = {}
    checks = (
        ("address", fields.get("address") or "", building.get("address") or ""),
        ("latitude", fields.get("latitude"), building.get("latitude")),
        ("longitude", fields.get("longitude"), building.get("longitude")),
        ("country", fields.get("country") or "", building.get("country") or ""),
        ("name", fields.get("name") or "", building.get("name") or ""),
        ("parent_name", fields.get("parent_name") or "", building.get("parent_name") or ""),
    )
    for key, new, old in checks:
        # Numeric compare for coords
        if key in ("latitude", "longitude"):
            try:
                if old is None or abs(float(new) - float(old)) > 1e-7:
                    changes[key] = {"from": old, "to": new}
            except (TypeError, ValueError):
                changes[key] = {"from": old, "to": new}
        elif str(new) != str(old):
            changes[key] = {"from": old, "to": new}
    return changes


def apply_updates(path, token, commit=False, skip_unchanged=True, wait_tasks=True, controller=None):
    """
    Apply CSV corrections. Dry-run unless commit=True.

    Returns summary dict: matched, updated, skipped, failed, unmatched.
    """
    rows = load_csv_rows(path)
    buildings = get_buildings(token, controller=controller)
    by_id, by_hierarchy, by_name_parent = index_buildings(buildings)

    summary = {
        "matched": 0,
        "updated": 0,
        "skipped": 0,
        "failed": 0,
        "unmatched": 0,
    }

    print(f"Loaded {len(rows)} CSV row(s); {len(buildings)} building(s) in Catalyst Center")
    print(f"Mode: {'COMMIT (writes enabled)' if commit else 'DRY-RUN (no writes)'}")

    for idx, row in enumerate(rows, start=1):
        label = (
            row.get("site_id")
            or row.get("site_name_hierarchy")
            or f"{row.get('name')}/{row.get('parent_name')}"
            or f"row {idx}"
        )
        building = match_building(row, by_id, by_hierarchy, by_name_parent)
        if not building:
            print(f"[{idx}] UNMATCHED: {label}")
            summary["unmatched"] += 1
            continue

        summary["matched"] += 1
        try:
            fields = merge_update_fields(row, building)
        except ValueError as e:
            print(f"[{idx}] FAIL {building.get('site_name_hierarchy') or label}: {e}")
            summary["failed"] += 1
            continue

        changes = fields_changed(building, fields)
        if skip_unchanged and not changes:
            print(f"[{idx}] SKIP (unchanged): {building.get('site_name_hierarchy')}")
            summary["skipped"] += 1
            continue

        change_desc = ", ".join(
            f"{k}: {v['from']!r} -> {v['to']!r}" for k, v in changes.items()
        )
        site_id = building["site_id"]
        payload = build_update_payload(
            name=fields["name"],
            parent_name=fields["parent_name"],
            latitude=fields["latitude"],
            longitude=fields["longitude"],
            address=fields["address"],
            country=fields["country"],
        )

        if not commit:
            print(f"[{idx}] DRY-RUN would update {site_id} ({building.get('site_name_hierarchy')}): {change_desc}")
            summary["updated"] += 1
            continue

        try:
            print(f"[{idx}] UPDATING {site_id} ({building.get('site_name_hierarchy')}): {change_desc}")
            resp = update_building(token, site_id, payload, controller=controller)
            task_id = extract_task_id(resp)
            if task_id and wait_tasks:
                progress = wait_for_task(
                    task_id, token, timeout=120.0, poll_interval=2.0, controller=controller
                )
                if progress is None:
                    print(f"[{idx}] WARN task {task_id} failed or timed out")
                    summary["failed"] += 1
                    continue
            print(f"[{idx}] OK {site_id}")
            summary["updated"] += 1
        except Exception as e:
            print(f"[{idx}] FAIL {site_id}: {e}")
            summary["failed"] += 1

    print(
        "\nSummary: "
        f"matched={summary['matched']} updated={summary['updated']} "
        f"skipped={summary['skipped']} unmatched={summary['unmatched']} "
        f"failed={summary['failed']}"
    )
    return summary


def build_parser():
    parser = argparse.ArgumentParser(
        description="Export or mass-update Catalyst Center building address/GPS (Catalyst Center 2.3.7.9 through 3.2.3).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    export_p = sub.add_parser("export", help="Export current buildings to CSV")
    export_p.add_argument(
        "-o", "--output",
        default="buildings_current.csv",
        help="Output CSV path (default: buildings_current.csv)",
    )
    config.add_controller_arguments(export_p, allow_all=False)

    apply_p = sub.add_parser(
        "apply",
        help="Apply building corrections from CSV (dry-run unless --commit)",
    )
    apply_p.add_argument(
        "-i", "--input",
        required=True,
        help="Input CSV with corrections",
    )
    apply_p.add_argument(
        "--commit",
        action="store_true",
        help="Actually call Update Site (without this flag, dry-run only)",
    )
    apply_p.add_argument(
        "--force",
        action="store_true",
        help="Send updates even when no field changes are detected",
    )
    apply_p.add_argument(
        "--no-wait",
        action="store_true",
        help="Do not poll task completion after each update",
    )
    config.add_controller_arguments(apply_p, allow_all=False)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        selected = config.select_controllers(names=args.controller, allow_all=False)
    except (config.ControllerConfigError, config.ControllerSelectionError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    controller = selected[0]
    print(f"Controller {controller.name} ({controller.ip})")

    try:
        token = get_token(controller)
    except Exception as e:
        print(f"Error obtaining token: {e}", file=sys.stderr)
        return 1

    try:
        if args.command == "export":
            export_buildings(args.output, token, controller=controller)
            return 0

        if args.command == "apply":
            summary = apply_updates(
                args.input,
                token,
                commit=args.commit,
                skip_unchanged=not args.force,
                wait_tasks=not args.no_wait,
                controller=controller,
            )
            # Non-zero if anything failed or was unmatched (so automation can catch it)
            if summary["failed"] or summary["unmatched"]:
                return 2
            return 0

        parser.error(f"Unknown command: {args.command}")
        return 1
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
