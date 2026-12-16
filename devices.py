"""
Device management module for Cisco Catalyst Center API.
Handles device discovery and retrieval operations.
"""

import json

import requests

import catalyst_endpoints
import config
from auth import auth_headers


def device_uuid(device):
    """Best-available UUID from a device record (REST uses id; some payloads use instanceUuid)."""
    return device.get("id") or device.get("instanceUuid")


def device_index(devices):
    """({uuid: device}, [uuid, ...]) for the devices that have a UUID, in list order."""
    uuid_to_device = {}
    device_uuids = []
    for device in devices:
        uid = device_uuid(device)
        if not uid:
            continue
        uuid_to_device[uid] = device
        device_uuids.append(uid)
    return uuid_to_device, device_uuids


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
    headers = auth_headers(token)

    def fetch_page(offset, limit):
        response = requests.get(
            controller.devices_url,
            headers=headers,
            params={"offset": offset, "limit": limit},
            verify=controller.verify_ssl,
        )
        response.raise_for_status()
        items = response.json().get("response", [])
        print(f"Fetched {len(items)} device(s) (offset={offset})")
        return items

    try:
        devices = catalyst_endpoints.paginate(fetch_page)
        if not devices:
            raise Exception("No devices found in Catalyst Center")
        return devices
    except requests.exceptions.RequestException as e:
        raise Exception(f"Failed to fetch devices: {str(e)}")
    except (ValueError, KeyError) as e:
        raise Exception(f"Failed to parse device response: {str(e)}")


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

    headers = auth_headers(token)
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
