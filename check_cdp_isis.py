"""
Check that fabric-style switches with CDP adjacency to each other also have
ISIS neighborship on those links.

Scope
-----
Inventory hostnames containing any of (case-insensitive):
  -EN-  -IN-  -CP-  -BN-  -DS-

Only CDP neighbors that also match that hostname pattern (or resolve to a
scoped inventory device) are evaluated. Phones, APs, routers outside the set,
etc. are ignored.

Method
------
1. Fetch devices from Catalyst Center; filter by hostname markers.
2. Command-runner (batched, submit-all then collect):
     - show cdp neighbors detail
     - show isis neighbors
3. If command-runner fails (e.g. "not accessible" / "ping reachable"), force
   inventory resync, wait ~15s, and retry those devices once.
4. Parse outputs; for each in-scope CDP adjacency, require an ISIS neighbor
   on the same local interface whose System Id matches the CDP peer.
5. Write a review list of gaps (CSV + stdout summary).

Examples
--------
  python check_cdp_isis.py
  python check_cdp_isis.py -o isis_gaps
  python check_cdp_isis.py --markers EN,IN,CP,BN,DS
  python check_cdp_isis.py --no-retry
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import time
from datetime import datetime
from pathlib import Path

from auth import get_token
from devices import _device_uuid, get_all_devices, resync_devices
from run_commands import run_commands
from task_status import download_and_parse_file, extract_file_id, wait_for_task

DEFAULT_MARKERS = ("-EN-", "-IN-", "-CP-", "-BN-", "-DS-")
COMMANDS = [
    "show cdp neighbors detail",
    "show isis neighbors",
]
BATCH_SIZE = 20
DEFAULT_RESYNC_WAIT = 15.0

# Failure text fragments that usually clear after inventory resync + wait
RETRYABLE_FAILURE_HINTS = (
    "not accessible",
    "not accessib",  # misspellings / truncation
    "ping reachable",
    "ping unreach",
    "unreachable",
    "unable to connect",
    "connection refused",
    "timed out",
    "timeout",
    "device is busy",
    "ncclient",
    "netconf",
)

# Interface short-name map for comparing CDP vs ISIS interface fields
_IFACE_PREFIXES = (
    ("gigabitethernet", "gi"),
    ("tengigabitethernet", "te"),
    ("tenGigabitEthernet".lower(), "te"),
    ("twogigabitethernet", "tw"),
    ("twentyfivegige", "twe"),
    ("twentyfivegigabitethernet", "twe"),
    ("fortyGigabitEthernet".lower(), "fo"),
    ("fortygigabitethernet", "fo"),
    ("hundredgige", "hu"),
    ("hundredgigabitethernet", "hu"),
    ("appgigabitethernet", "ap"),
    ("ethernet", "et"),
    ("port-channel", "po"),
    ("portchannel", "po"),
    ("vlan", "vl"),
    ("loopback", "lo"),
)


def normalize_hostname(name):
    """Uppercase short hostname (strip domain / trailing junk)."""
    if not name:
        return ""
    token = str(name).strip().split()[0]
    token = token.split("(")[0]
    short = token.split(".")[0]
    return short.upper()


def hostname_in_scope(hostname, markers=DEFAULT_MARKERS):
    """True if hostname contains any marker (case-insensitive)."""
    if not hostname:
        return False
    upper = hostname.upper()
    return any(m.upper() in upper for m in markers)


def normalize_interface(iface):
    """Normalize interface strings so Gi1/0/1 == GigabitEthernet1/0/1 == Gig 1/0/1."""
    if not iface:
        return ""
    s = str(iface).strip().lower().replace(" ", "")
    # Longest-prefix first (already ordered)
    for long, short in _IFACE_PREFIXES:
        if s.startswith(long):
            s = short + s[len(long) :]
            break
    else:
        # CDP brief often uses short labels: Gig, Ten, Fas, etc.
        brief = (
            ("gig", "gi"),
            ("ten", "te"),
            ("twe", "twe"),
            ("two", "tw"),
            ("for", "fo"),
            ("hun", "hu"),
            ("fas", "fa"),
            ("eth", "et"),
            ("por", "po"),
        )
        for long, short in brief:
            if s.startswith(long):
                s = short + s[len(long) :]
                break
    return s


def filter_scoped_devices(devices, markers=DEFAULT_MARKERS):
    """Return inventory devices whose hostname matches the marker set."""
    scoped = []
    for device in devices:
        hostname = device.get("hostname") or ""
        if hostname_in_scope(hostname, markers):
            scoped.append(device)
    return scoped


def build_hostname_indexes(devices):
    """
    Maps for resolving CDP Device ID / ISIS System Id to inventory hostnames.

    - by_norm: NORMALIZED_SHORT -> list of full hostnames
    - all_norm: set of normalized hostnames in scope
    """
    by_norm = {}
    for device in devices:
        hostname = device.get("hostname") or ""
        norm = normalize_hostname(hostname)
        if not norm:
            continue
        by_norm.setdefault(norm, []).append(hostname)
    return by_norm, set(by_norm.keys())


def peer_in_scope(peer_name, markers, scoped_norms):
    """
    True if CDP/ISIS peer should be considered.

    Accept if peer hostname contains a marker, or its short name is in the
    scoped inventory set (handles CDP FQDNs vs inventory short names).
    """
    if not peer_name:
        return False
    if hostname_in_scope(peer_name, markers):
        return True
    return normalize_hostname(peer_name) in scoped_norms


def parse_cdp_neighbors_detail(text):
    """
    Parse `show cdp neighbors detail` into list of dicts:
      {neighbor, local_interface, remote_interface}
    """
    if not text or not isinstance(text, str):
        return []

    neighbors = []
    # Blocks often separated by ---- lines
    blocks = re.split(r"-{5,}", text)
    for block in blocks:
        if "Device ID" not in block and "device id" not in block.lower():
            continue

        neighbor = None
        local_if = None
        remote_if = None

        m = re.search(r"Device ID:\s*(\S+)", block, re.IGNORECASE)
        if m:
            neighbor = m.group(1).rstrip(",")

        # Interface: GigabitEthernet1/0/1,  Port ID (outgoing port): GigabitEthernet1/0/2
        m = re.search(
            r"Interface:\s*([^,\n]+?)\s*,\s*Port ID \(outgoing port\):\s*(\S+)",
            block,
            re.IGNORECASE,
        )
        if m:
            local_if = m.group(1).strip()
            remote_if = m.group(2).strip()
        else:
            m = re.search(r"Interface:\s*(\S+)", block, re.IGNORECASE)
            if m:
                local_if = m.group(1).strip().rstrip(",")
            m = re.search(
                r"Port ID \(outgoing port\):\s*(\S+)",
                block,
                re.IGNORECASE,
            )
            if m:
                remote_if = m.group(1).strip()

        if neighbor and local_if:
            neighbors.append({
                "neighbor": neighbor,
                "local_interface": local_if,
                "remote_interface": remote_if or "",
            })

    # Fallback: brief table if detail parse found nothing
    if not neighbors:
        neighbors = parse_cdp_neighbors_brief(text)
    return neighbors


def parse_cdp_neighbors_brief(text):
    """Best-effort parse of `show cdp neighbors` (brief) tables."""
    if not text:
        return []

    neighbors = []
    lines = text.splitlines()
    in_table = False
    for line in lines:
        if re.search(r"Device ID\s+Local Intrfce", line, re.IGNORECASE):
            in_table = True
            continue
        if not in_table:
            continue
        if not line.strip():
            continue
        # Skip capability legend noise
        if line.strip().startswith("Capability") or "Code" in line[:12]:
            continue

        # Device ID can have trailing '.' for truncation; local iface often "Gig 1/0/1"
        m = re.match(
            r"^(\S+)\s+"
            r"((?:Gig|Ten|Two|Twe|For|Hun|Eth|Fas|Por|Gi|Te|Tw|Fo|Hu|Ap)[a-zA-Z]*\s*\S+)\s+"
            r"(\d+)\s+"
            r"(.+)$",
            line,
        )
        if not m:
            continue
        neighbor = m.group(1).rstrip(".")
        local_if = m.group(2).strip()
        rest = m.group(4).strip().split()
        remote_if = rest[-1] if rest else ""
        neighbors.append({
            "neighbor": neighbor,
            "local_interface": local_if,
            "remote_interface": remote_if,
        })
    return neighbors


def parse_isis_neighbors(text):
    """
    Parse `show isis neighbors` into list of dicts:
      {system_id, type, interface, state, ip_address}
    """
    if not text or not isinstance(text, str):
        return []

    neighbors = []
    # Skip until header; rows look like:
    # System Id      Type Interface   IP Address      State Holdtime Circuit Id
    # SW-EN-01       L2   Gi1/0/1     10.0.0.1        UP    25       01
    header_re = re.compile(r"System\s+Id\s+Type\s+Interface", re.IGNORECASE)
    # system type iface ip state ...
    row_re = re.compile(
        r"^(\S+)\s+"
        r"(L1L2|L1|L2)\s+"
        r"(\S+)\s+"
        r"(\S+)\s+"
        r"(UP|DOWN|INIT|\S+)\s+",
        re.IGNORECASE,
    )

    in_table = False
    for raw in text.splitlines():
        line = raw.rstrip()
        if header_re.search(line):
            in_table = True
            continue
        if not in_table:
            # Some outputs repeat "Tag xxx:" between tables
            if line.strip().lower().startswith("tag "):
                continue
            continue
        if not line.strip():
            continue
        if line.strip().lower().startswith("tag "):
            continue
        if header_re.search(line):
            continue

        m = row_re.match(line.strip())
        if not m:
            continue
        neighbors.append({
            "system_id": m.group(1),
            "type": m.group(2).upper(),
            "interface": m.group(3),
            "ip_address": m.group(4),
            "state": m.group(5).upper(),
        })
    return neighbors


def command_output_map(record):
    """
    Flatten commandResponses SUCCESS (and note failures) from a file record.

    Returns dict: command_string -> output_text
    """
    responses = record.get("commandResponses") or {}
    success = responses.get("SUCCESS") or {}
    out = {}
    if isinstance(success, dict):
        for cmd, text in success.items():
            out[cmd] = text if isinstance(text, str) else str(text)
    return out


def find_command_output(outputs, *candidates):
    """Find output by exact or substring match against known command names."""
    if not outputs:
        return None
    # Exact first
    for name in candidates:
        if name in outputs:
            return outputs[name]
    # Case-insensitive / partial
    lower_map = {k.lower(): v for k, v in outputs.items()}
    for name in candidates:
        if name.lower() in lower_map:
            return lower_map[name.lower()]
    for name in candidates:
        for key, val in outputs.items():
            if name.lower() in key.lower():
                return val
    return None


def submit_batches(commands, device_uuids, token, batch_size=BATCH_SIZE):
    """Submit command-runner jobs for all UUIDs; return list of job dicts."""
    total = (len(device_uuids) + batch_size - 1) // batch_size
    submitted = []
    print(f"\n=== Phase 1: submitting {total} batch(es) ({len(device_uuids)} device(s)) ===")
    for batch_num in range(total):
        start = batch_num * batch_size
        end = min(start + batch_size, len(device_uuids))
        batch = device_uuids[start:end]
        label = f"{batch_num + 1}/{total}"
        print(f"Submitting batch {label} ({len(batch)} device(s))...")
        try:
            result = run_commands(commands, batch, token)
        except Exception as e:
            print(f"Batch {label}: submit failed: {e}")
            continue
        task_id = (
            (result.get("response") or {}).get("taskId")
            if isinstance(result, dict)
            else None
        )
        if not task_id:
            print(f"Batch {label}: no taskId, skipping")
            continue
        print(f"Batch {label}: submitted taskId={task_id}")
        submitted.append({
            "batch_num": batch_num + 1,
            "total": total,
            "task_id": task_id,
            "uuids": list(batch),
        })
    return submitted


def collect_results(submitted, token, timeout=180.0, poll_interval=5.0):
    """Poll all tasks and return list of per-device file records."""
    print(f"\n=== Collecting {len(submitted)} batch task(s) ===")
    records = []
    for job in submitted:
        label = f"{job['batch_num']}/{job['total']}"
        task_id = job["task_id"]
        print(f"\nCollecting batch {label} (taskId={task_id})...")
        progress = wait_for_task(task_id, token, timeout=timeout, poll_interval=poll_interval)
        if not progress:
            print(f"Batch {label}: task failed or timed out")
            continue
        file_id = extract_file_id(progress)
        if not file_id:
            print(f"Batch {label}: no fileId in progress")
            continue
        parsed = download_and_parse_file(file_id, token)
        if not parsed:
            print(f"Batch {label}: download/parse failed")
            continue
        if isinstance(parsed, list):
            records.extend(parsed)
            print(f"Batch {label}: got {len(parsed)} device record(s)")
        else:
            records.append(parsed)
            print(f"Batch {label}: got 1 device record")
    return records


def _failure_text(record):
    """Flatten FAILURE map (and similar) into one lowercase string for matching."""
    responses = record.get("commandResponses") or {}
    parts = []
    for key in ("FAILURE", "failure", "ERROR", "error"):
        block = responses.get(key)
        if isinstance(block, dict):
            for cmd, msg in block.items():
                parts.append(f"{cmd}: {msg}")
        elif block:
            parts.append(str(block))
    return " ".join(parts).lower()


def record_needs_retry(record):
    """
    True if command-runner results for this device should be retried after resync.

    Retries when:
      - FAILURE messages look like reachability / accessibility issues, or
      - required CLI outputs are missing (often the same underlying problem)
    """
    if not isinstance(record, dict):
        return True

    fail_text = _failure_text(record)
    if fail_text and any(hint in fail_text for hint in RETRYABLE_FAILURE_HINTS):
        return True

    # Explicit FAILURE block with any content → retry once (resync often helps)
    responses = record.get("commandResponses") or {}
    failures = responses.get("FAILURE") or {}
    if isinstance(failures, dict) and failures:
        return True

    outputs = command_output_map(record)
    cdp = find_command_output(
        outputs,
        "show cdp neighbors detail",
        "show cdp neighbors",
        "show cdp neighbor detail",
    )
    isis = find_command_output(
        outputs,
        "show isis neighbors",
        "show isis neighbor",
        "show isis neighbors detail",
    )
    if cdp is None or isis is None:
        return True
    return False


def find_retry_uuids(records, requested_uuids):
    """
    Device UUIDs that need resync + re-run.

    Includes records that failed, and UUIDs that were submitted but never
    returned a result row.
    """
    by_uuid = {}
    for record in records:
        uid = record.get("deviceUuid")
        if uid:
            by_uuid[uid] = record

    retry = []
    for uid in requested_uuids:
        if uid not in by_uuid:
            retry.append(uid)
            continue
        if record_needs_retry(by_uuid[uid]):
            retry.append(uid)
    # de-dupe preserve order
    seen = set()
    ordered = []
    for uid in retry:
        if uid not in seen:
            seen.add(uid)
            ordered.append(uid)
    return ordered


def merge_records(base_records, retry_records):
    """Replace base rows with retry rows for the same deviceUuid."""
    by_uuid = {}
    for record in base_records:
        uid = record.get("deviceUuid")
        if uid:
            by_uuid[uid] = record
    for record in retry_records:
        uid = record.get("deviceUuid")
        if uid:
            by_uuid[uid] = record
    return list(by_uuid.values())


def run_command_runner(commands, device_uuids, token, batch_size, timeout):
    """Submit all batches then collect results (no wait between submits)."""
    if not device_uuids:
        return []
    submitted = submit_batches(commands, device_uuids, token, batch_size=batch_size)
    if not submitted:
        return []
    return collect_results(submitted, token, timeout=timeout, poll_interval=5.0)


def resync_and_retry(
    device_uuids,
    token,
    uuid_to_device,
    commands=COMMANDS,
    batch_size=BATCH_SIZE,
    timeout=180.0,
    resync_wait=DEFAULT_RESYNC_WAIT,
    force_sync=True,
):
    """
    Force inventory resync, wait, re-run command-runner for the given UUIDs.

    Returns new command-runner records for the retry set.
    """
    if not device_uuids:
        return []

    names = []
    for uid in device_uuids:
        dev = uuid_to_device.get(uid) or {}
        names.append(dev.get("hostname") or uid)

    print(f"\n=== Retry: inventory resync for {len(device_uuids)} device(s) ===")
    for name in names:
        print(f"  - {name}")

    try:
        sync_resp = resync_devices(token, device_uuids, force_sync=force_sync)
        task_id = None
        if isinstance(sync_resp, dict):
            resp = sync_resp.get("response") or {}
            if isinstance(resp, dict):
                task_id = resp.get("taskId")
        if task_id:
            print(f"Resync taskId={task_id}; waiting for task...")
            wait_for_task(task_id, token, timeout=timeout, poll_interval=2.0)
        else:
            print("Resync accepted (no taskId in response)")
    except Exception as e:
        print(f"WARNING: resync request failed: {e}")
        print("Continuing with wait + command-runner retry anyway...")

    print(f"Waiting {resync_wait:.0f}s after resync before re-running commands...")
    time.sleep(resync_wait)

    print(f"\n=== Retry: command-runner for {len(device_uuids)} device(s) ===")
    return run_command_runner(
        commands,
        device_uuids,
        token,
        batch_size=batch_size,
        timeout=timeout,
    )


def isis_match_for_cdp(cdp_nbr, isis_neighbors, scoped_norms, markers):
    """
    Return matching ISIS neighbor dict if CDP peer has ISIS on same local iface.

    Match rules:
      - local interfaces normalize equal
      - ISIS system id resolves to same short name as CDP neighbor
      - ISIS state is UP (if present)
    """
    local_if = normalize_interface(cdp_nbr.get("local_interface"))
    peer_norm = normalize_hostname(cdp_nbr.get("neighbor"))

    for isis in isis_neighbors:
        if normalize_interface(isis.get("interface")) != local_if:
            continue
        state = (isis.get("state") or "UP").upper()
        if state not in ("UP", "?", ""):
            # still count non-UP as present but flag separately — treat non-UP as gap
            continue
        isis_norm = normalize_hostname(isis.get("system_id"))
        if isis_norm == peer_norm:
            return isis
        # ISIS System Id sometimes is NET-style 0000.0c12.3456 — cannot match hostname;
        # if only one ISIS neighbor on that interface, accept as weak match when peer in scope
        # (disabled by default — require name match for correctness)
    return None


def find_gaps_for_device(
    hostname,
    cdp_neighbors,
    isis_neighbors,
    markers,
    scoped_norms,
):
    """Return list of gap dicts for one device."""
    gaps = []
    for cdp in cdp_neighbors:
        peer = cdp.get("neighbor") or ""
        if not peer_in_scope(peer, markers, scoped_norms):
            continue

        match = isis_match_for_cdp(cdp, isis_neighbors, scoped_norms, markers)
        if match:
            continue

        # Any ISIS on that interface at all? (helps review)
        local_if = normalize_interface(cdp.get("local_interface"))
        isis_on_if = [
            i for i in isis_neighbors
            if normalize_interface(i.get("interface")) == local_if
        ]
        if isis_on_if:
            reason = (
                "ISIS present on interface but System Id does not match CDP peer "
                f"(isis={[i.get('system_id') for i in isis_on_if]})"
            )
        else:
            reason = "CDP neighbor in scope but no ISIS neighbor on local interface"

        gaps.append({
            "local_hostname": hostname,
            "local_interface": cdp.get("local_interface") or "",
            "cdp_neighbor": peer,
            "remote_interface": cdp.get("remote_interface") or "",
            "reason": reason,
            "isis_neighbors_on_device": len(isis_neighbors),
            "cdp_neighbors_in_scope": "",  # filled later if needed
        })
    return gaps


def analyze_records(records, uuid_to_device, markers, scoped_norms):
    """
    Analyze command-runner records; return (gaps, device_summaries, parse_issues).
    """
    gaps = []
    summaries = []
    parse_issues = []

    for record in records:
        uuid = record.get("deviceUuid")
        device = uuid_to_device.get(uuid) or {}
        hostname = device.get("hostname") or uuid or "unknown"

        outputs = command_output_map(record)
        failures = (record.get("commandResponses") or {}).get("FAILURE") or {}

        cdp_text = find_command_output(
            outputs,
            "show cdp neighbors detail",
            "show cdp neighbors",
            "show cdp neighbor detail",
        )
        isis_text = find_command_output(
            outputs,
            "show isis neighbors",
            "show isis neighbor",
            "show isis neighbors detail",
        )

        if failures:
            parse_issues.append({
                "hostname": hostname,
                "issue": f"command FAILURE: {list(failures.keys()) if isinstance(failures, dict) else failures}",
            })

        if cdp_text is None:
            parse_issues.append({
                "hostname": hostname,
                "issue": "missing show cdp neighbors detail output",
            })
            cdp_neighbors = []
        else:
            cdp_neighbors = parse_cdp_neighbors_detail(cdp_text)

        if isis_text is None:
            parse_issues.append({
                "hostname": hostname,
                "issue": "missing show isis neighbors output",
            })
            isis_neighbors = []
        else:
            isis_neighbors = parse_isis_neighbors(isis_text)

        in_scope_cdp = [
            c for c in cdp_neighbors
            if peer_in_scope(c.get("neighbor"), markers, scoped_norms)
        ]

        device_gaps = find_gaps_for_device(
            hostname,
            cdp_neighbors,
            isis_neighbors,
            markers,
            scoped_norms,
        )
        for g in device_gaps:
            g["cdp_neighbors_in_scope"] = len(in_scope_cdp)
        gaps.extend(device_gaps)

        summaries.append({
            "hostname": hostname,
            "uuid": uuid,
            "cdp_total": len(cdp_neighbors),
            "cdp_in_scope": len(in_scope_cdp),
            "isis_total": len(isis_neighbors),
            "gaps": len(device_gaps),
        })

    return gaps, summaries, parse_issues


def write_gaps_csv(path, gaps):
    fields = [
        "local_hostname",
        "local_interface",
        "cdp_neighbor",
        "remote_interface",
        "reason",
        "isis_neighbors_on_device",
        "cdp_neighbors_in_scope",
    ]
    path = Path(path)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in gaps:
            writer.writerow(row)
    print(f"Wrote {len(gaps)} gap row(s) to {path}")


def write_summary_csv(path, summaries):
    fields = [
        "hostname",
        "uuid",
        "cdp_total",
        "cdp_in_scope",
        "isis_total",
        "gaps",
    ]
    path = Path(path)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in summaries:
            writer.writerow(row)
    print(f"Wrote device summary ({len(summaries)} row(s)) to {path}")


def parse_markers(text):
    """Parse 'EN,IN,CP,BN' or '-EN-,-IN-' into marker tuple with dashes."""
    if not text:
        return DEFAULT_MARKERS
    parts = [p.strip() for p in text.replace(" ", "").split(",") if p.strip()]
    markers = []
    for p in parts:
        if not p.startswith("-"):
            p = f"-{p}"
        if not p.endswith("-"):
            p = f"{p}-"
        markers.append(p.upper() if p == p.upper() else p)
    # Store as uppercase-friendly; hostname_in_scope uppercases both sides
    return tuple(markers) if markers else DEFAULT_MARKERS


def build_parser():
    p = argparse.ArgumentParser(
        description=(
            "Find in-scope switches (-EN-/-IN-/-CP-/-BN-/-DS-) that have CDP "
            "peers to each other but no matching ISIS neighbor on that link."
        ),
    )
    p.add_argument(
        "-o",
        "--output",
        default=None,
        metavar="NAME",
        help="Output base name (default: cdp_isis_gaps_TIMESTAMP)",
    )
    p.add_argument(
        "--markers",
        default="EN,IN,CP,BN,DS",
        help="Hostname markers without requiring dashes (default: EN,IN,CP,BN,DS)",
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
        help=f"Seconds to wait after inventory resync before retry (default: {DEFAULT_RESYNC_WAIT:.0f})",
    )
    p.add_argument(
        "--max-retries",
        type=int,
        default=1,
        metavar="N",
        help="How many resync+retry rounds after the first run (default: 1)",
    )
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    markers = parse_markers(args.markers)

    try:
        token = get_token()
    except Exception as e:
        print(f"Error obtaining token: {e}", file=sys.stderr)
        return 1

    try:
        print("Fetching devices from Catalyst Center...")
        all_devices = get_all_devices(token)
        scoped = filter_scoped_devices(all_devices, markers)
        print(
            f"Inventory: {len(all_devices)} device(s); "
            f"hostname markers {markers}: {len(scoped)} device(s)"
        )
        if not scoped:
            print("No devices matched hostname markers; nothing to do.")
            return 0

        _, scoped_norms = build_hostname_indexes(scoped)
        uuid_to_device = {}
        device_uuids = []
        for d in scoped:
            uid = _device_uuid(d)
            if not uid:
                continue
            uuid_to_device[uid] = d
            device_uuids.append(uid)

        print(f"Running on {len(device_uuids)} device(s): {COMMANDS}")

        print("\n=== Phase 1: initial command-runner pass ===")
        records = run_command_runner(
            COMMANDS,
            device_uuids,
            token,
            batch_size=args.batch_size,
            timeout=args.timeout,
        )

        # Optional: resync + retry devices that failed command-runner
        if not args.no_retry and args.max_retries > 0:
            for attempt in range(1, args.max_retries + 1):
                retry_uuids = find_retry_uuids(records, device_uuids)
                if not retry_uuids:
                    print("\nNo devices need command-runner retry.")
                    break

                print(
                    f"\n=== Phase 1b: retry round {attempt}/{args.max_retries} "
                    f"({len(retry_uuids)} device(s)) ==="
                )
                retry_records = resync_and_retry(
                    retry_uuids,
                    token,
                    uuid_to_device,
                    commands=COMMANDS,
                    batch_size=args.batch_size,
                    timeout=args.timeout,
                    resync_wait=args.resync_wait,
                    force_sync=True,
                )
                records = merge_records(records, retry_records)

                still_bad = find_retry_uuids(retry_records, retry_uuids)
                if still_bad:
                    print(
                        f"Still failing after retry round {attempt}: "
                        f"{len(still_bad)} device(s)"
                    )
                else:
                    print(f"All retried devices succeeded after round {attempt}.")
                    break

        if not records:
            print("No command results collected", file=sys.stderr)
            return 1

        gaps, summaries, parse_issues = analyze_records(
            records,
            uuid_to_device,
            markers,
            scoped_norms,
        )

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        base = args.output or f"cdp_isis_gaps_{ts}"
        gaps_path = f"{base}.csv"
        summary_path = f"{base}_summary.csv"

        write_gaps_csv(gaps_path, gaps)
        write_summary_csv(summary_path, summaries)

        if parse_issues:
            issues_path = f"{base}_issues.csv"
            with Path(issues_path).open("w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=["hostname", "issue"])
                writer.writeheader()
                writer.writerows(parse_issues)
            print(f"Wrote {len(parse_issues)} parse/command issue(s) to {issues_path}")

        print("\n========== REVIEW: CDP without matching ISIS ==========")
        if not gaps:
            print("None — all in-scope CDP adjacencies have matching ISIS neighbors.")
        else:
            # Unique devices for a short list
            devices_with_gaps = sorted({g["local_hostname"] for g in gaps})
            print(f"{len(gaps)} gap link(s) on {len(devices_with_gaps)} device(s):\n")
            for host in devices_with_gaps:
                print(f"  {host}")
            print("\nDetail:")
            for g in gaps:
                print(
                    f"  {g['local_hostname']} {g['local_interface']} "
                    f"<-> CDP {g['cdp_neighbor']} ({g['remote_interface']}) "
                    f"| {g['reason']}"
                )
            print(f"\nFull list: {gaps_path}")

        print(f"\nDevice summary: {summary_path}")
        return 0 if not gaps else 2

    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
