"""
Script to run CLI commands on network devices via Cisco Catalyst Center API.

End-to-end flow (same as run_commands-catcsdk.py, without the SDK):
  1. Authenticate
  2. Fetch all devices (paginated)
  3. Submit read-only commands in batches of 20 (do not wait between batches)
  4. After all batches are submitted, poll each task, extract fileId, download results
  5. Aggregate device metadata + command output
  6. Export to Excel (openpyxl) or CSV (stdlib fallback)

Examples:
  python run_commands.py "show version" "show inventory"
  python run_commands.py -c "show version" -c "show ip interface brief"
  python run_commands.py -f commands.txt -o my_export
  python run_commands.py   # defaults: show version, show inventory
"""

import argparse
import csv
import json
import sys
from datetime import datetime
from pathlib import Path

import requests

from auth import get_token
from config import commands_url, verify_ssl
from devices import _device_uuid, get_all_devices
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


def run_commands(commands, device_uuids, token):
    """
    Submit CLI commands to Catalyst Center command-runner (async task).

    Returns:
        dict: API response including response.taskId
    """
    payload = json.dumps({
        "commands": commands,
        "deviceUuids": device_uuids,
    })

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Auth-Token": token,
    }

    try:
        response = requests.request(
            "POST",
            commands_url,
            headers=headers,
            data=payload,
            verify=verify_ssl,
        )
        response.raise_for_status()
        return json.loads(response.text)
    except requests.exceptions.RequestException as e:
        raise Exception(f"Failed to execute commands: {str(e)}")


def aggregate_device_data(all_parsed_data, all_devices):
    """
    Join command-runner file records with inventory metadata.

    Args:
        all_parsed_data: List of parsed file payloads (each a list of records)
        all_devices: Full device dicts from the inventory API

    Returns:
        list[dict]: Flat rows suitable for Excel/CSV export
    """
    device_lookup = {}
    for device in all_devices:
        uuid = _device_uuid(device)
        if uuid:
            device_lookup[uuid] = device

    rows = []
    for batch_data in all_parsed_data:
        if not isinstance(batch_data, list):
            continue

        for record in batch_data:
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


def main(argv=None):
    """Authenticate, run commands in batches, collect file results, export."""
    parser = build_parser()
    args = parser.parse_args(argv)
    commands = resolve_commands(args)

    try:
        token = get_token()
    except Exception as e:
        print(f"Error: Failed to obtain authentication token: {e}", file=sys.stderr)
        return 1

    try:
        print(f"Commands to run ({len(commands)}):")
        for cmd in commands:
            print(f"  - {cmd}")

        print("\nFetching devices from Catalyst Center...")
        devices = get_all_devices(token)
        print(f"Found {len(devices)} device(s)")

        batch_size = 20
        total_batches = (len(devices) + batch_size - 1) // batch_size

        # Phase 1: submit every batch without waiting for task completion.
        # Catalyst Center runs command-runner jobs asynchronously; waiting
        # per batch serializes work that can run in parallel on the controller.
        submitted = []
        print(f"\n=== Phase 1: submitting {total_batches} batch(es) ===")
        for batch_num in range(total_batches):
            start_idx = batch_num * batch_size
            end_idx = min(start_idx + batch_size, len(devices))
            device_batch = devices[start_idx:end_idx]
            device_uuids = [u for u in (_device_uuid(d) for d in device_batch) if u]
            batch_label = f"{batch_num + 1}/{total_batches}"

            print(
                f"Submitting batch {batch_label} "
                f"({len(device_uuids)} device(s))..."
            )

            try:
                result = run_commands(commands, device_uuids, token)
            except Exception as e:
                print(f"Batch {batch_label}: submit failed: {e}")
                continue

            task_id = (
                (result.get("response") or {}).get("taskId")
                if isinstance(result, dict)
                else None
            )
            if not task_id:
                print(f"Batch {batch_label}: no taskId in response, skipping")
                continue

            print(f"Batch {batch_label}: submitted taskId={task_id}")
            submitted.append({
                "batch_num": batch_num + 1,
                "total_batches": total_batches,
                "task_id": task_id,
                "device_count": len(device_uuids),
            })

        if not submitted:
            print("No batches were submitted successfully")
            return 1

        # Phase 2: poll each submitted task, then download its result file.
        print(
            f"\n=== Phase 2: collecting results for {len(submitted)} "
            f"submitted batch(es) ==="
        )
        all_parsed = []
        for job in submitted:
            batch_label = f"{job['batch_num']}/{job['total_batches']}"
            task_id = job["task_id"]
            print(
                f"\nCollecting batch {batch_label} "
                f"({job['device_count']} device(s), taskId={task_id})..."
            )

            progress = wait_for_task(task_id, token, timeout=120.0, poll_interval=5.0)
            if not progress:
                print(f"Batch {batch_label}: task failed or timed out, skipping")
                continue

            file_id = extract_file_id(progress)
            if not file_id:
                print(f"Batch {batch_label}: no fileId in task progress, skipping")
                continue

            parsed = download_and_parse_file(file_id, token)
            if parsed:
                all_parsed.append(parsed)
                print(f"Batch {batch_label}: results collected successfully")
            else:
                print(f"Batch {batch_label}: failed to download/parse results")

        all_rows = aggregate_device_data(all_parsed, devices)
        print(f"\nAggregated {len(all_rows)} device result row(s)")

        if not all_rows:
            print("No result rows to export")
            return 1

        out_path = export_results(all_rows, base_name=args.output_base)
        if not out_path:
            print("Failed to export results")
            return 1

        print(f"Results written to {out_path}")
        return 0
    except Exception as e:
        print(f"Error: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
