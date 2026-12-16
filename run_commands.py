"""
Script to run CLI commands on network devices via Cisco Catalyst Center API.

End-to-end flow (same as run_commands-catcsdk.py, without the SDK):
  1. Authenticate
  2. Fetch all devices (paginated)
  3. Submit read-only commands in batches of 20 (do not wait between batches)
  4. After all batches are submitted, poll each task, extract fileId, download results
  5. On command-runner failures (reachability / missing output), optionally force
     inventory resync, wait, and retry those devices
  6. Aggregate device metadata + command output
  7. Export to Excel (openpyxl) or CSV (stdlib fallback)

Examples:
  python run_commands.py "show version" "show inventory"
  python run_commands.py -c "show version" -c "show ip interface brief"
  python run_commands.py -f commands.txt -o my_export
  python run_commands.py --no-retry
  python run_commands.py   # defaults: show version, show inventory
"""

import argparse
import csv
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

from auth import get_token
import config
from devices import _device_uuid, get_all_devices, resync_devices
from task_status import (
    download_and_parse_file,
    extract_file_id,
    wait_for_task,
)

# Used when the user does not pass any commands on the CLI
DEFAULT_COMMANDS = [
    "show version",
    "show inventory",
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

try:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment

    HAS_OPENPYXL = True
except ImportError:
    HAS_OPENPYXL = False

# Metadata columns always written first; command columns follow dynamically.
_PREFERRED_COLUMNS = [
    "deviceUuid",
    "hostname",
    "platformId",
    "serialNumber",
    "softwareVersion",
    "managementIpAddress",
]


def _auth_headers(token):
    return {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Auth-Token": token,
    }


def _failure_text(record):
    """Flatten FAILURE/ERROR maps into one lowercase string for matching."""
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


def _success_has_command(success, command):
    """True if SUCCESS map appears to contain output for the requested command."""
    if not isinstance(success, dict) or not command:
        return False
    needle = command.lower()
    for key in success:
        key_l = (key or "").lower()
        if needle == key_l or needle in key_l or key_l in needle:
            return True
    return False


def record_needs_retry(record, expected_commands=None):
    """
    True if a command-runner device record should be retried after resync.

    Pure helper (no HTTP). Retries when:
      - FAILURE text looks like reachability / accessibility issues, or
      - any FAILURE block has content, or
      - expected CLI outputs are missing from SUCCESS (when expected_commands given)
    """
    if not isinstance(record, dict):
        return True

    fail_text = _failure_text(record)
    if fail_text and any(hint in fail_text for hint in RETRYABLE_FAILURE_HINTS):
        return True

    responses = record.get("commandResponses") or {}
    failures = responses.get("FAILURE") or {}
    if isinstance(failures, dict) and failures:
        return True

    if expected_commands:
        success = responses.get("SUCCESS") or {}
        for cmd in expected_commands:
            if not _success_has_command(success, cmd):
                return True
    return False


def find_retry_uuids(records, requested_uuids, expected_commands=None):
    """
    Device UUIDs that need resync + re-run (pure helper, no HTTP).

    Includes failed records and UUIDs that never returned a result row.
    """
    by_uuid = {}
    for record in records or []:
        uid = record.get("deviceUuid")
        if uid:
            by_uuid[uid] = record

    ordered = []
    seen = set()
    for uid in requested_uuids or []:
        if uid in seen:
            continue
        if uid not in by_uuid or record_needs_retry(
            by_uuid[uid], expected_commands=expected_commands
        ):
            seen.add(uid)
            ordered.append(uid)
    return ordered


def merge_records(base_records, retry_records):
    """Replace base rows with retry rows for the same deviceUuid (pure helper)."""
    by_uuid = {}
    for record in base_records or []:
        uid = record.get("deviceUuid")
        if uid:
            by_uuid[uid] = record
    for record in retry_records or []:
        uid = record.get("deviceUuid")
        if uid:
            by_uuid[uid] = record
    return list(by_uuid.values())


def _post_command_runner(commands, device_uuids, token, controller=None):
    """
    Single HTTP call: POST command-runner read-request for one UUID list.

    Returns parsed JSON (includes response.taskId). Raises on request failure.
    """
    controller = config.resolve_controller(controller)
    response = requests.request(
        "POST",
        controller.commands_url,
        headers=_auth_headers(token),
        data=json.dumps({
            "commands": commands,
            "deviceUuids": list(device_uuids),
        }),
        verify=controller.verify_ssl,
    )
    response.raise_for_status()
    return json.loads(response.text)


def _collect_task_file_records(task_id, token, timeout, poll_interval, controller=None):
    """Poll one task and download/parse its result file into device records."""
    controller = config.resolve_controller(controller)
    progress = wait_for_task(
        task_id, token, timeout=timeout, poll_interval=poll_interval, controller=controller
    )
    if not progress:
        return None
    file_id = extract_file_id(progress)
    if not file_id:
        return None
    return download_and_parse_file(file_id, token, controller=controller)


def _resync_devices(token, device_uuids, force_sync, timeout, uuid_to_device, controller=None):
    """
    Call inventory resync API (devices.resync_devices) and wait for its task.

    Non-fatal on failure: prints a warning and returns so callers can still retry.
    """
    uuid_to_device = uuid_to_device or {}
    names = [
        (uuid_to_device.get(uid) or {}).get("hostname") or uid
        for uid in device_uuids
    ]
    print(f"\n=== Inventory resync for {len(device_uuids)} device(s) ===")
    for name in names:
        print(f"  - {name}")

    try:
        sync_resp = resync_devices(
            token, device_uuids, force_sync=force_sync, controller=controller
        )
        task_id = None
        if isinstance(sync_resp, dict):
            resp = sync_resp.get("response") or {}
            if isinstance(resp, dict):
                task_id = resp.get("taskId")
        if task_id:
            print(f"Resync taskId={task_id}; waiting for task...")
            wait_for_task(
                task_id, token, timeout=timeout, poll_interval=2.0, controller=controller
            )
        else:
            print("Resync accepted (no taskId in response)")
    except Exception as e:
        print(f"WARNING: resync request failed: {e}")
        print("Continuing with wait + command-runner retry anyway...")


def run_commands(
    commands,
    device_uuids,
    token,
    batch_size=BATCH_SIZE,
    timeout=180.0,
    poll_interval=5.0,
    max_retries=1,
    resync_wait=DEFAULT_RESYNC_WAIT,
    uuid_to_device=None,
    force_sync=True,
    controller=None,
):
    """
    Run CLI commands via Catalyst Center command-runner (only entry for this API).

    Flow:
      1. Split device_uuids into batches of batch_size (API limit is typically 20)
      2. Submit every batch without waiting (parallel work on the controller)
      3. Poll each task, download/parse result files into per-device records
      4. Optionally resync + re-run for devices that failed (max_retries rounds)

    Args:
        commands: CLI command strings
        device_uuids: Device UUIDs to target
        token: X-Auth-Token
        batch_size: Max UUIDs per command-runner submit (default 20)
        timeout: Per-task wait timeout (seconds)
        poll_interval: Seconds between task polls while collecting results
        max_retries: Resync+retry rounds after the first pass (0 disables)
        resync_wait: Seconds to sleep after inventory resync before re-run
        uuid_to_device: Optional {uuid: device_dict} for hostname logging
        force_sync: forceSync query param on inventory resync

    Returns:
        list[dict]: Merged per-device command-runner records
    """
    controller = config.resolve_controller(controller)
    if not device_uuids:
        return []
    if not commands:
        raise ValueError("commands is required")

    uuid_to_device = uuid_to_device or {}
    pending = list(device_uuids)
    records = []
    pass_label = "initial"

    for attempt in range(0, max_retries + 1):
        if attempt > 0:
            retry_uuids = find_retry_uuids(
                records, device_uuids, expected_commands=commands
            )
            if not retry_uuids:
                print("\nNo devices need command-runner retry.")
                break
            print(
                f"\n=== Retry round {attempt}/{max_retries} "
                f"({len(retry_uuids)} device(s)) ==="
            )
            _resync_devices(
                token,
                retry_uuids,
                force_sync=force_sync,
                timeout=timeout,
                uuid_to_device=uuid_to_device,
                controller=controller,
            )
            print(
                f"Waiting {resync_wait:.0f}s after resync "
                "before re-running commands..."
            )
            time.sleep(resync_wait)
            pending = retry_uuids
            pass_label = f"retry {attempt}/{max_retries}"

        total = (len(pending) + batch_size - 1) // batch_size
        print(
            f"\n=== Command-runner ({pass_label}): submitting {total} batch(es) "
            f"({len(pending)} device(s)) ==="
        )

        submitted = []
        for batch_num in range(total):
            start = batch_num * batch_size
            end = min(start + batch_size, len(pending))
            batch = pending[start:end]
            label = f"{batch_num + 1}/{total}"
            print(f"Submitting batch {label} ({len(batch)} device(s))...")
            try:
                result = _post_command_runner(commands, batch, token, controller=controller)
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
                "device_count": len(batch),
            })

        if not submitted:
            print("No batches were submitted successfully")
            if attempt == 0:
                return []
            continue

        print(
            f"\n=== Collecting results for {len(submitted)} "
            f"submitted batch(es) ==="
        )
        pass_records = []
        for job in submitted:
            label = f"{job['batch_num']}/{job['total']}"
            task_id = job["task_id"]
            print(
                f"\nCollecting batch {label} "
                f"({job['device_count']} device(s), taskId={task_id})..."
            )
            parsed = _collect_task_file_records(
                task_id,
                token,
                timeout=timeout,
                poll_interval=poll_interval,
                controller=controller,
            )
            if not parsed:
                print(f"Batch {label}: task failed, timed out, or no file")
                continue
            if isinstance(parsed, list):
                pass_records.extend(parsed)
                print(f"Batch {label}: got {len(parsed)} device record(s)")
            else:
                pass_records.append(parsed)
                print(f"Batch {label}: got 1 device record")

        if attempt == 0:
            records = pass_records
        else:
            records = merge_records(records, pass_records)
            still_bad = find_retry_uuids(
                pass_records, pending, expected_commands=commands
            )
            if still_bad:
                print(
                    f"Still failing after retry round {attempt}: "
                    f"{len(still_bad)} device(s)"
                )
            else:
                print(f"All retried devices succeeded after round {attempt}.")
                break

        if max_retries <= 0:
            break

    return records


def aggregate_device_data(records, all_devices):
    """
    Join command-runner records with inventory metadata.

    Args:
        records: Flat list of per-device command-runner records, or a list of
            batch payloads (each a list of records) for backward compatibility
        all_devices: Full device dicts from the inventory API

    Returns:
        list[dict]: Flat rows suitable for Excel/CSV export
    """
    device_lookup = {}
    for device in all_devices:
        uuid = _device_uuid(device)
        if uuid:
            device_lookup[uuid] = device

    # Normalize: accept flat [record, ...] or nested [[record, ...], ...]
    flat = []
    if records and isinstance(records[0], dict) and "deviceUuid" in records[0]:
        flat = records
    else:
        for batch_data in records or []:
            if isinstance(batch_data, list):
                flat.extend(batch_data)
            elif isinstance(batch_data, dict):
                flat.append(batch_data)

    rows = []
    for record in flat:
        if not isinstance(record, dict) or "deviceUuid" not in record:
            continue

        uuid = record["deviceUuid"]
        dev = device_lookup.get(uuid)
        row = {"deviceUuid": uuid}

        if dev:
            row.update({
                "hostname": dev.get("hostname") or "",
                "platformId": dev.get("platformId") or "",
                "serialNumber": dev.get("serialNumber") or "",
                "softwareVersion": dev.get("softwareVersion") or "",
                "managementIpAddress": dev.get("managementIpAddress") or "",
            })

        success = record.get("commandResponses", {}).get("SUCCESS", {}) or {}
        for cmd, output in success.items():
            col = f"{cmd}_response"
            row[col] = output if isinstance(output, str) else str(output)

        rows.append(row)

    return rows


def _column_headers(data):
    extra = []
    for row in data:
        for key in row:
            if key not in _PREFERRED_COLUMNS and key not in extra:
                extra.append(key)
    return _PREFERRED_COLUMNS + extra


def export_to_excel(data, filename):
    """Export rows to .xlsx via openpyxl. Returns False if unavailable or empty."""
    if not data:
        print("No data to export")
        return False

    if not HAS_OPENPYXL:
        print("openpyxl not installed; cannot write Excel (use CSV fallback)")
        return False

    headers = _column_headers(data)
    wb = Workbook()
    ws = wb.active
    ws.title = "Inventory"
    ws.append(headers)

    for row in data:
        ws.append([row.get(h, "") for h in headers])

    ws.freeze_panes = "A2"
    for col in ws.columns:
        max_len = max(len(str(cell.value or "")) for cell in col)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 3, 90)

    for row in ws.iter_rows():
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    wb.save(filename)
    print(f"Exported {len(data)} rows to {filename}")
    return True


def export_to_csv(data, filename):
    """Export rows to CSV using the standard library (always available)."""
    if not data:
        print("No data to export")
        return False

    headers = _column_headers(data)
    with Path(filename).open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        for row in data:
            writer.writerow({h: row.get(h, "") for h in headers})

    print(f"Exported {len(data)} rows to {filename}")
    return True


def export_results(data, base_name=None):
    """Write Excel if openpyxl is present, otherwise CSV. Returns path or None."""
    if not data:
        print("No data to export")
        return None

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = base_name or f"dnac_inventory_{ts}"

    xlsx_name = f"{base}.xlsx"
    if export_to_excel(data, xlsx_name):
        return xlsx_name

    csv_name = f"{base}.csv"
    if export_to_csv(data, csv_name):
        return csv_name
    return None


def load_commands_file(path):
    """
    Load commands from a text file: one command per line.
    Blank lines and lines starting with # are ignored.
    """
    path = Path(path)
    if not path.is_file():
        raise Exception(f"Commands file not found: {path}")

    commands = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        commands.append(line)
    return commands


def build_parser():
    parser = argparse.ArgumentParser(
        description=(
            "Run read-only CLI commands on all Catalyst Center devices "
            "(batched), collect results, and export Excel/CSV."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  %(prog)s \"show version\" \"show inventory\"\n"
            "  %(prog)s -c \"show version\" -c \"show ip interface brief\"\n"
            "  %(prog)s -f commands.txt -o site_audit\n"
            "  %(prog)s   # uses defaults: show version, show inventory\n"
        ),
    )
    parser.add_argument(
        "commands",
        nargs="*",
        metavar="COMMAND",
        help="CLI command(s) to run on each device",
    )
    parser.add_argument(
        "-c",
        "--command",
        action="append",
        dest="command_flags",
        default=[],
        metavar="COMMAND",
        help="CLI command to run (repeatable; same as positional COMMAND)",
    )
    parser.add_argument(
        "-f",
        "--file",
        dest="commands_file",
        metavar="PATH",
        help="Text file with one command per line (# comments allowed)",
    )
    parser.add_argument(
        "-o",
        "--output",
        dest="output_base",
        metavar="NAME",
        help="Output base name without extension (default: dnac_inventory_TIMESTAMP)",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=BATCH_SIZE,
        help=f"Command-runner batch size (default: {BATCH_SIZE})",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=180.0,
        help="Per-task wait timeout seconds (default: 180)",
    )
    parser.add_argument(
        "--no-retry",
        action="store_true",
        help="Do not resync/retry devices that fail command-runner",
    )
    parser.add_argument(
        "--resync-wait",
        type=float,
        default=DEFAULT_RESYNC_WAIT,
        metavar="SECONDS",
        help=(
            "Seconds to wait after inventory resync before retry "
            f"(default: {DEFAULT_RESYNC_WAIT:.0f})"
        ),
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=1,
        metavar="N",
        help="How many resync+retry rounds after the first run (default: 1)",
    )
    config.add_controller_arguments(parser)
    return parser


def resolve_commands(args):
    """
    Build the final command list from positionals, -c flags, and optional file.

    Order: file commands first (if any), then positionals, then -c flags.
    If nothing is provided, DEFAULT_COMMANDS is used.
    """
    commands = []
    if getattr(args, "commands_file", None):
        commands.extend(load_commands_file(args.commands_file))
    commands.extend(args.commands or [])
    commands.extend(args.command_flags or [])

    # Strip empties that can sneak in from awkward shell quoting
    commands = [c.strip() for c in commands if c and c.strip()]

    if not commands:
        commands = list(DEFAULT_COMMANDS)
    return commands


def _run_one(args, controller, multiple, commands):
    """Authenticate, run commands in batches, collect file results, export."""
    try:
        token = get_token(controller)
    except Exception as e:
        print(f"Error: Failed to obtain authentication token: {e}", file=sys.stderr)
        return 1

    try:
        print(f"Commands to run ({len(commands)}):")
        for cmd in commands:
            print(f"  - {cmd}")

        print("\nFetching devices from Catalyst Center...")
        devices = get_all_devices(token, controller=controller)
        print(f"Found {len(devices)} device(s)")

        uuid_to_device = {}
        device_uuids = []
        for device in devices:
            uid = _device_uuid(device)
            if not uid:
                continue
            uuid_to_device[uid] = device
            device_uuids.append(uid)

        if not device_uuids:
            print("No devices with UUIDs found")
            return 1

        max_retries = 0 if args.no_retry else args.max_retries
        records = run_commands(
            commands,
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
            print("No command results collected")
            return 1

        all_rows = aggregate_device_data(records, devices)
        print(f"\nAggregated {len(all_rows)} device result row(s)")

        if not all_rows:
            print("No result rows to export")
            return 1

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        base = config.location_output_base(
            args.output_base or f"dnac_inventory_{ts}",
            controller,
            multiple,
        )
        out_path = export_results(all_rows, base_name=base)
        if not out_path:
            print("Failed to export results")
            return 1

        print(f"Results written to {out_path}")
        return 0
    except Exception as e:
        print(f"Error: {e}")
        return 1


def main(argv=None):
    """Run the command list on each selected Catalyst Center."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        commands = resolve_commands(args)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return config.run_for_controllers(
        args,
        lambda parsed, controller, multiple: _run_one(
            parsed, controller, multiple, commands
        ),
    )


if __name__ == "__main__":
    sys.exit(main())
