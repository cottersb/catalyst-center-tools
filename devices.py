"""
Device management module for Cisco Catalyst Center API.
Handles device discovery and retrieval operations.
"""

import json

import requests

import config

# Maximum number of devices returned by Catalyst Center per request
max_limit = 500


def _device_uuid(device):
    """Best-available UUID from a device record (REST uses id; some payloads use instanceUuid)."""
    return device.get("id") or device.get("instanceUuid")


def get_all_devices(token, controller=None):
    """
    Retrieve all network devices from Catalyst Center (paginated).

    Returns full device records so callers can join inventory metadata
    (hostname, platform, serial, etc.) with command-runner results.

    Args:
        token (str): Authentication token
        controller: Location to query. Defaults to config.active.

    Returns:
        list[dict]: Device records from the API

    Raises:
        Exception: If fetching devices fails or none are found
    """
    controller = config.resolve_controller(controller)
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Auth-Token": token,
    }

    limit = max_limit
    offset = 1
    devices = []

    try:
        while True:
            params = {"offset": offset, "limit": limit}
            response = requests.get(
                controller.devices_url,
                headers=headers,
                params=params,
                verify=controller.verify_ssl,
            )
            response.raise_for_status()
            data = response.json()

            items = data.get("response", [])
            devices.extend(items)
            print(f"Fetched {len(items)} device(s) (offset={offset})")

            if len(items) < limit:
                break
            offset += limit

        if not devices:
            raise Exception("No devices found in Catalyst Center")

        return devices
    except requests.exceptions.RequestException as e:
        raise Exception(f"Failed to fetch devices: {str(e)}")
    except (ValueError, KeyError) as e:
        raise Exception(f"Failed to parse device response: {str(e)}")


def get_all_device_uuids(token, controller=None):
    """
    Retrieve all device UUIDs from Catalyst Center.

    Thin wrapper over get_all_devices for callers that only need IDs.

    Args:
        token (str): Authentication token
        controller: Location to query. Defaults to config.active.

    Returns:
        list: List of device UUIDs

    Raises:
        Exception: If fetching devices fails
    """
    devices = get_all_devices(token, controller=controller)
    return [uuid for uuid in (_device_uuid(d) for d in devices) if uuid]


def resync_devices(token, device_uuids, force_sync=True, controller=None):
    """
    Trigger inventory resync for the given device UUIDs.

    PUT /dna/intent/api/v1/network-device/sync?forceSync=true
    Body: ["uuid-1", "uuid-2", ...]

    forceSync=true uses a high-priority thread when available (manual
    Inventory → Resync Device equivalent).

    Args:
        token (str): Authentication token
        device_uuids (list): Device UUIDs to resync
        force_sync (bool): Query param forceSync

    Returns:
        dict: API response (typically includes response.taskId)

    Raises:
        Exception: If the request fails
    """
    controller = config.resolve_controller(controller)
    if not device_uuids:
        return {"response": None}

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Auth-Token": token,
    }
    params = {"forceSync": "true" if force_sync else "false"}

    try:
        response = requests.put(
            controller.devices_sync_url,
            headers=headers,
            params=params,
            data=json.dumps(list(device_uuids)),
            verify=controller.verify_ssl,
        )
        response.raise_for_status()
        if not response.text:
            return {"response": None, "http_status": response.status_code}
        return response.json()
    except requests.exceptions.RequestException as e:
        detail = ""
        if getattr(e, "response", None) is not None:
            try:
                detail = e.response.text
            except Exception:
                detail = str(e.response.status_code)
        raise Exception(f"Failed to resync devices: {e} {detail}".strip())
