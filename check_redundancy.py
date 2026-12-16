"""
Fabric uplink / interconnect redundancy audit via CDP.

Scope (devices audited)
-----------------------
Inventory hostnames containing role markers (case-insensitive), with dashes:
  -EN-  -IN-  -CP-  -BN-  -DS-

Peer roles (seen on CDP; not necessarily audited as locals)
----------------------------------------------------------
  -DP-  -FR-  (plus the same fabric markers above)

Topology rules (what counts as an uplink vs interconnect)
---------------------------------------------------------
  EN  uplinks → EN (daisy-chain), IN (normal), DP, or DS
  IN  uplinks → BN ; interconnects → IN
  BN  uplinks → FR ; interconnects → BN
  DS  uplinks → IN or BN
  CP  uplinks → BN or IN

Default check: each audited device should have at least --min-uplinks (2)
qualifying uplink CDP adjacencies. Interconnect counts are reported but do
not satisfy the uplink minimum.

Method
------
1. Fetch devices; filter by audit role markers.
2. Command-runner: show cdp neighbors detail (via run_commands).
3. Classify each CDP peer by hostname role marker.
4. Count uplinks / interconnects; flag devices under min-uplinks.
5. Write CSV review lists + stdout summary.

Examples
--------
  python check_redundancy.py
  python check_redundancy.py -o fabric_redundancy
  python check_redundancy.py --min-uplinks 2 --no-retry
"""

from __future__ import annotations

import argparse
import csv
import sys
from datetime import datetime
from pathlib import Path

import config
from auth import get_token
from check_cdp_isis import (
    command_output_map,
    filter_scoped_devices,
    find_command_output,
    parse_cdp_neighbors_detail,
    parse_markers,
)
from devices import _device_uuid, get_all_devices
from run_commands import (
    BATCH_SIZE,
    DEFAULT_RESYNC_WAIT,
    run_commands,
)

# Roles we run commands against and score for redundancy
AUDIT_ROLES = ("EN", "IN", "CP", "BN", "DS")

# Marker substring used in hostnames (always with dashes)
ROLE_MARKERS = {
    "EN": "-EN-",
    "IN": "-IN-",
    "CP": "-CP-",
    "BN": "-BN-",
    "DS": "-DS-",
    "DP": "-DP-",
    "FR": "-FR-",
}

# Per local role: peer roles that count as uplinks
UPLINK_PEER_ROLES = {
    "EN": frozenset({"EN", "IN", "DP", "DS"}),
    "IN": frozenset({"BN"}),
    "BN": frozenset({"FR"}),
    "DS": frozenset({"IN", "BN"}),
    "CP": frozenset({"BN", "IN"}),
}

# Per local role: peer roles that count as same-tier interconnects
INTERCONNECT_PEER_ROLES = {
    "EN": frozenset(),  # EN–EN is treated as uplink (daisy-chain)
    "IN": frozenset({"IN"}),
    "BN": frozenset({"BN"}),
    "DS": frozenset(),
    "CP": frozenset(),
}

COMMANDS = ["show cdp neighbors detail"]
DEFAULT_MIN_UPLINKS = 2


def classify_role(hostname, role_markers=None):
    """
    Return fabric role code (EN, IN, ...) if hostname contains a known marker.

    Markers are matched case-insensitively. If multiple markers match (rare),
    the first in ROLE_MARKERS insertion order wins.
    """
    if not hostname:
        return None
    markers = role_markers if role_markers is not None else ROLE_MARKERS
    upper = str(hostname).upper()
    for role, marker in markers.items():
        if marker.upper() in upper:
            return role
    return None


def classify_cdp_links(cdp_neighbors, local_role):
    """
    Split CDP neighbors into uplinks, interconnects, other known-role, unknown.

    Returns dict with lists of link dicts (neighbor, local_interface,
    remote_interface, peer_role).
    """
    uplinks = []
    interconnects = []
    other_role = []
    unknown = []

    uplink_roles = UPLINK_PEER_ROLES.get(local_role, frozenset())
    interconnect_roles = INTERCONNECT_PEER_ROLES.get(local_role, frozenset())

    for nbr in cdp_neighbors or []:
        peer = nbr.get("neighbor") or ""
        peer_role = classify_role(peer)
        link = {
            "neighbor": peer,
            "local_interface": nbr.get("local_interface") or "",
            "remote_interface": nbr.get("remote_interface") or "",
            "peer_role": peer_role or "",
        }
        if peer_role is None:
            unknown.append(link)
            continue
        if peer_role in uplink_roles:
            uplinks.append(link)
        elif peer_role in interconnect_roles:
            interconnects.append(link)
        else:
            other_role.append(link)

    return {
        "uplinks": uplinks,
        "interconnects": interconnects,
        "other_role": other_role,
        "unknown": unknown,
    }


def evaluate_device(hostname, cdp_neighbors, min_uplinks=DEFAULT_MIN_UPLINKS):
    """
    Score one device for uplink redundancy.

    Returns a summary dict suitable for CSV export.
    """
    local_role = classify_role(hostname)
    buckets = classify_cdp_links(cdp_neighbors, local_role)
    uplink_count = len(buckets["uplinks"])
    interconnect_count = len(buckets["interconnects"])

    if local_role is None:
        status = "SKIP"
        reason = "hostname has no audit role marker"
    elif uplink_count < min_uplinks:
        status = "FAIL"
        expected = ",".join(sorted(UPLINK_PEER_ROLES.get(local_role, ())))
        reason = (
            f"uplink_count={uplink_count} < min_uplinks={min_uplinks} "
            f"(expected peer roles for {local_role}: {expected or 'none'})"
        )
    else:
        status = "PASS"
        reason = ""

    def _fmt_links(links):
        parts = []
        for link in links:
            peer = link.get("neighbor") or ""
            iface = link.get("local_interface") or ""
            role = link.get("peer_role") or "?"
            if iface:
                parts.append(f"{peer}({role})@{iface}")
            else:
                parts.append(f"{peer}({role})")
        return "; ".join(parts)

    return {
        "hostname": hostname,
        "role": local_role or "",
        "status": status,
        "reason": reason,
        "uplink_count": uplink_count,
        "interconnect_count": interconnect_count,
        "other_role_count": len(buckets["other_role"]),
        "unknown_cdp_count": len(buckets["unknown"]),
        "cdp_total": len(cdp_neighbors or []),
        "min_uplinks": min_uplinks,
        "uplink_peers": _fmt_links(buckets["uplinks"]),
        "interconnect_peers": _fmt_links(buckets["interconnects"]),
        "other_role_peers": _fmt_links(buckets["other_role"]),
        "uplinks": buckets["uplinks"],
        "interconnects": buckets["interconnects"],
        "other_role": buckets["other_role"],
    }


def analyze_records(records, uuid_to_device, min_uplinks=DEFAULT_MIN_UPLINKS):
    """
    Analyze command-runner records.

    Returns (summaries, link_rows, parse_issues).
    """
    summaries = []
    link_rows = []
    parse_issues = []

    for record in records or []:
        uuid = record.get("deviceUuid")
        device = uuid_to_device.get(uuid) or {}
        hostname = device.get("hostname") or uuid or "unknown"

        outputs = command_output_map(record)
        failures = (record.get("commandResponses") or {}).get("FAILURE") or {}
        if failures:
            parse_issues.append({
                "hostname": hostname,
                "issue": (
                    f"command FAILURE: "
                    f"{list(failures.keys()) if isinstance(failures, dict) else failures}"
                ),
            })

        cdp_text = find_command_output(
            outputs,
            "show cdp neighbors detail",
            "show cdp neighbors",
            "show cdp neighbor detail",
        )
        if cdp_text is None:
            parse_issues.append({
                "hostname": hostname,
                "issue": "missing show cdp neighbors detail output",
            })
            cdp_neighbors = []
        else:
            cdp_neighbors = parse_cdp_neighbors_detail(cdp_text)

        summary = evaluate_device(hostname, cdp_neighbors, min_uplinks=min_uplinks)
        summary["uuid"] = uuid or ""
        summaries.append(summary)

        for kind in ("uplinks", "interconnects", "other_role"):
            for link in summary.get(kind) or []:
                link_rows.append({
                    "local_hostname": hostname,
                    "local_role": summary["role"],
                    "link_type": kind.rstrip("s") if kind != "other_role" else "other_role",
                    "local_interface": link.get("local_interface") or "",
                    "cdp_neighbor": link.get("neighbor") or "",
                    "peer_role": link.get("peer_role") or "",
                    "remote_interface": link.get("remote_interface") or "",
                    "device_status": summary["status"],
                })

    return summaries, link_rows, parse_issues


def write_summary_csv(path, summaries):
    fields = [
        "hostname",
        "uuid",
        "role",
        "status",
        "reason",
        "uplink_count",
        "interconnect_count",
        "other_role_count",
        "unknown_cdp_count",
        "cdp_total",
        "min_uplinks",
        "uplink_peers",
        "interconnect_peers",
        "other_role_peers",
    ]
    path = Path(path)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in summaries:
            writer.writerow(row)
    print(f"Wrote device summary ({len(summaries)} row(s)) to {path}")


def write_links_csv(path, link_rows):
    fields = [
        "local_hostname",
        "local_role",
        "link_type",
        "local_interface",
        "cdp_neighbor",
        "peer_role",
        "remote_interface",
        "device_status",
    ]
    path = Path(path)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in link_rows:
            writer.writerow(row)
    print(f"Wrote {len(link_rows)} link row(s) to {path}")


def build_parser():
    p = argparse.ArgumentParser(
        description=(
            "Check fabric uplink redundancy from CDP: EN/IN/CP/BN/DS should "
            "have enough role-appropriate uplinks (default min 2)."
        ),
    )
    p.add_argument(
        "-o",
        "--output",
        default=None,
        metavar="NAME",
        help="Output base name (default: redundancy_TIMESTAMP)",
    )
    p.add_argument(
        "--markers",
        default="EN,IN,CP,BN,DS",
        help=(
            "Hostname markers for devices to audit; dashes optional in CLI "
            "(default: EN,IN,CP,BN,DS → -EN-,-IN-,…)"
        ),
    )
    p.add_argument(
        "--min-uplinks",
        type=int,
        default=DEFAULT_MIN_UPLINKS,
        metavar="N",
        help=f"Minimum qualifying uplink CDP peers (default: {DEFAULT_MIN_UPLINKS})",
    )
    p.add_argument(
        "--batch-size",
        type=int,
        default=BATCH_SIZE,
        help=f"Command-runner batch size (default: {BATCH_SIZE})",
    )
    p.add_argument(
        "--timeout",
        type=float,
        default=180.0,
        help="Per-task wait timeout seconds (default: 180)",
    )
    p.add_argument(
        "--no-retry",
        action="store_true",
        help="Do not resync/retry devices that fail command-runner",
    )
    p.add_argument(
        "--resync-wait",
        type=float,
        default=DEFAULT_RESYNC_WAIT,
        metavar="SECONDS",
        help=(
            "Seconds to wait after inventory resync before retry "
            f"(default: {DEFAULT_RESYNC_WAIT:.0f})"
        ),
    )
    p.add_argument(
        "--max-retries",
        type=int,
        default=1,
        metavar="N",
        help="How many resync+retry rounds after the first run (default: 1)",
    )
    config.add_controller_arguments(p)
    return p


def _run_one(args, controller, multiple):
    markers = parse_markers(args.markers)
    # Ensure markers always include dashes (parse_markers already does)
    if not all(m.startswith("-") and m.endswith("-") for m in markers):
        print("Warning: markers should look like -EN-; got:", markers, file=sys.stderr)

    try:
        token = get_token(controller)
    except Exception as e:
        print(f"Error obtaining token: {e}", file=sys.stderr)
        return 1

    try:
        print("Fetching devices from Catalyst Center...")
        all_devices = get_all_devices(token, controller=controller)
        scoped = filter_scoped_devices(all_devices, markers)
        print(
            f"Inventory: {len(all_devices)} device(s); "
            f"hostname markers {markers}: {len(scoped)} device(s)"
        )
        if not scoped:
            print("No devices matched hostname markers; nothing to do.")
            return 0

        uuid_to_device = {}
        device_uuids = []
        for d in scoped:
            uid = _device_uuid(d)
            if not uid:
                continue
            # Only score known audit roles
            role = classify_role(d.get("hostname") or "")
            if role not in AUDIT_ROLES:
                continue
            uuid_to_device[uid] = d
            device_uuids.append(uid)

        print(f"Auditing {len(device_uuids)} device(s); commands: {COMMANDS}")
        print(f"Minimum uplinks required: {args.min_uplinks}")

        max_retries = 0 if args.no_retry else args.max_retries
        records = run_commands(
            COMMANDS,
            device_uuids,
            token,
            batch_size=args.batch_size,
            timeout=args.timeout,
            max_retries=max_retries,
            resync_wait=args.resync_wait,
            uuid_to_device=uuid_to_device,
            controller=controller,
        )

        if not records:
            print("No command results collected", file=sys.stderr)
            return 1

        summaries, link_rows, parse_issues = analyze_records(
            records,
            uuid_to_device,
            min_uplinks=args.min_uplinks,
        )

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        base = config.location_output_base(
            args.output or f"redundancy_{ts}",
            controller,
            multiple,
        )
        summary_path = f"{base}_summary.csv"
        links_path = f"{base}_links.csv"

        write_summary_csv(summary_path, summaries)
        write_links_csv(links_path, link_rows)

        if parse_issues:
            issues_path = f"{base}_issues.csv"
            with Path(issues_path).open("w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=["hostname", "issue"])
                writer.writeheader()
                writer.writerows(parse_issues)
            print(f"Wrote {len(parse_issues)} parse/command issue(s) to {issues_path}")

        fails = [s for s in summaries if s["status"] == "FAIL"]
        passes = [s for s in summaries if s["status"] == "PASS"]
        skips = [s for s in summaries if s["status"] == "SKIP"]

        print("\n========== REVIEW: uplink redundancy ==========")
        print(
            f"PASS={len(passes)}  FAIL={len(fails)}  SKIP={len(skips)}  "
            f"(min_uplinks={args.min_uplinks})"
        )
        if fails:
            print("\nDevices below minimum uplinks:")
            for s in sorted(fails, key=lambda r: r["hostname"]):
                print(
                    f"  {s['hostname']} role={s['role']} "
                    f"uplinks={s['uplink_count']} "
                    f"interconnects={s['interconnect_count']}"
                )
                if s.get("uplink_peers"):
                    print(f"    uplinks: {s['uplink_peers']}")
                if s.get("interconnect_peers"):
                    print(f"    interconnects: {s['interconnect_peers']}")
        else:
            print("All audited devices meet the minimum uplink count.")

        # Non-zero exit if any FAIL (useful for CI / wrappers)
        return 1 if fails else 0
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def main(argv=None):
    args = build_parser().parse_args(argv)
    return config.run_for_controllers(args, _run_one)


if __name__ == "__main__":
    sys.exit(main())
