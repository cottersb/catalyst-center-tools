"""
PoE report plus switch model and PSU identity from Catalyst Center.

Read-only Intent API (same paths on 2.3.7.9 through 3.2.3):

  POST /dna/intent/api/v1/data/reports
      Built-in Network Devices / PoE report, downloaded as CSV.
  GET  /dna/intent/api/v1/network-device
      platformId is the switch model. Joined onto the report by IP or hostname.
  GET  /dna/intent/api/v1/network-device/{deviceUuid}/equipment?type=PowerSupply
      PSU name, PID (productId), serial, and operational state.
  GET  /dna/intent/api/v1/network-device/module?deviceId=
      Fallback when the equipment call fails. A row is a PSU when its type,
      name, or description contains "power", or its part / product id contains "PWR".

The per-device /poe endpoint is not used. Power Remaining is budget minus
consumed, inserted after the report's Power Usage(%) column. When the report
has no consumed column, remaining is the budget times the unused percent.
"""

import csv
import io
import re
import threading
import time

import requests

import config
from devices import _device_uuid, get_all_devices

# Same page cap and 1-based offset as device inventory.
max_limit = 500

# Poll interval while a report execution is queued or running.
report_poll_seconds = 5

USAGE_HEADERS = ("power usage(%)", "power usage (%)")
REMAINING_HEADER = "Power Remaining"
EXTRA_HEADERS = ("platformId", "psu_slots", "psu_count", "psu_pid", "psus", "psu_error")
SWITCH_FAMILY = "Switches and Hubs"

_DONE_STATUS = {"completed", "complete", "success", "successful"}
_FAIL_STATUS = {"failure", "failed", "error", "fail"}

# "Switch 1", "Switch-2", "sw 3". Member number only; slot is separate.
_SWITCH_NUMBER = re.compile(r"\b(?:switch|sw)\s*[- ]*(\d+)\b", re.IGNORECASE)
# "Power Supply A", "Power Supply Module 1", "PSU-B", "PS 2".
_PSU_SLOT = re.compile(
    r"\b(?:power\s*supply(?:\s*module)?|psu|ps)\s*[- ]*([A-Za-z]|\d+)\b",
    re.IGNORECASE,
)
_IP_IN_CELL = re.compile(r"\d+\.\d+\.\d+")
_DATE_IN_CELL = re.compile(r"\d{4}-\d{2}-\d{2}")
_BUDGET_WORDS = ("budget", "allocated", "allocation")
_CONSUMED_WORDS = ("consumed", "consumption")


def _auth_headers(token):
    return {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Auth-Token": token,
    }


def _response_error(response):
    """Short HTTP failure text. Caps body size."""
    text = ""
    try:
        text = (response.text or "").strip()
    except Exception:
        text = ""
    if len(text) > 180:
        text = text[:180] + "..."
    if text:
        return f"HTTP {response.status_code} {text}"
    return f"HTTP {response.status_code}"


def _as_text(value):
    if value is None:
        return ""
    return str(value)


def _header_key(header):
    return "".join(ch.lower() for ch in str(header) if ch.isalnum())


def _request(method, url, token, **kwargs):
    controller = config.resolve_controller(kwargs.pop("controller", None))
    headers = _auth_headers(token)
    extra = kwargs.pop("headers", None)
    if extra:
        for key, value in extra.items():
            if value is None:
                headers.pop(key, None)
            else:
                headers[key] = value
    try:
        return requests.request(
            method,
            url,
            headers=headers,
            verify=controller.verify_ssl,
            **kwargs,
        )
    except requests.exceptions.RequestException as e:
        raise Exception(f"{method} {url} failed: {e}")


def _json_body(response, what):
    if response.status_code < 200 or response.status_code >= 300:
        raise Exception(f"Failed to {what}: {_response_error(response)}")
    if not (response.text or "").strip():
        return {}
    try:
        data = response.json()
    except ValueError as e:
        raise Exception(f"Failed to parse {what}: {e}")
    return data


def _unwrap(data):
    """Return the response object when the API wraps a dict in 'response'."""
    if isinstance(data, dict) and isinstance(data.get("response"), dict):
        return data["response"]
    return data if isinstance(data, dict) else {}


def _as_list(data):
    """Pull the first list out of a report/view payload."""
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return []
    for key in ("response", "viewGroups", "views", "executions"):
        value = data.get(key)
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            nested = _as_list(value)
            if nested:
                return nested
    return []


def _named(items, name):
    target = name.strip().lower()
    for item in items or []:
        if not isinstance(item, dict):
            continue
        for key in ("name", "viewGroupName", "viewName", "groupName"):
            if _as_text(item.get(key)).strip().lower() == target:
                return item
    return None


def _first(data, key):
    if isinstance(data, dict):
        if data.get(key):
            return data[key]
        for value in data.values():
            found = _first(value, key)
            if found:
                return found
    elif isinstance(data, list):
        for item in data:
            found = _first(item, key)
            if found:
                return found
    return None


def is_power_supply(module):
    """
    True for a PSU module.

    vendorEquipmentType often does not contain "power" (fixed supplies and
    some chassis inventories use a MIB name or leave it blank). Name,
    description, and a PWR part / product id count as well.
    """
    if not isinstance(module, dict):
        return False
    for key in ("vendorEquipmentType", "name", "description"):
        if "power" in _as_text(module.get(key)).lower():
            return True
    for key in ("partNumber", "productId"):
        if "PWR" in _as_text(module.get(key)).upper():
            return True
    return False


def power_supplies(modules):
    """PSU modules, in API order. Other equipment (fans, line cards) is dropped."""
    return [module for module in (modules or []) if is_power_supply(module)]


def psu_pid(module):
    """
    Cisco PID for one supply.

    Equipment records put the PID in productId. partNumber is the
    manufacturing number there, and the only id on the module fallback.
    """
    if not isinstance(module, dict):
        return ""
    product_id = _as_text(module.get("productId")).strip()
    if product_id:
        return product_id
    return _as_text(module.get("partNumber")).strip()


def psu_state(module):
    """Operational state. Equipment uses operationalStateCode."""
    if not isinstance(module, dict):
        return ""
    for key in ("operationalStateCode", "operationalState"):
        state = _as_text(module.get(key)).strip()
        if state:
            return state
    return ""


def psu_is_present(module):
    """False for an empty bay. notPresent, 'not present', and NOT_PRESENT match."""
    folded = "".join(ch.lower() for ch in psu_state(module) if ch.isalnum())
    return folded != "notpresent"


def format_counted(labels):
    """
    '2 x C9300-48P' per distinct value, in first-seen order, one per line.
    """
    counts = {}
    order = []
    for label in labels:
        text = _as_text(label).strip()
        if not text:
            continue
        if text not in counts:
            order.append(text)
            counts[text] = 0
        counts[text] += 1
    return "\n".join(f"{counts[text]} x {text}" for text in order)


def _supply_label(module):
    if not isinstance(module, dict):
        return ""
    return f"{_as_text(module.get('name'))} {_as_text(module.get('description'))}"


def _switch_number(module):
    """Stack member from the supply name or description. None when absent."""
    match = _SWITCH_NUMBER.search(_supply_label(module))
    if not match:
        return None
    return int(match.group(1))


def _psu_slot(module):
    """
    Sort key for the bay: letters (A, B), then numbers, then unknown.

    Returns:
        tuple[int, int, str]
    """
    match = _PSU_SLOT.search(_supply_label(module))
    if not match:
        return (2, 0, "")
    token = match.group(1)
    if token.isdigit():
        return (1, int(token), "")
    return (0, 0, token.upper())


def sort_power_supplies(modules):
    """
    Switch 1, then switch 2, and within a switch slot A before B.

    Supplies with no switch number sort last. When none of them have a
    number, the API order is kept.
    """
    items = list(modules or [])
    if not any(_switch_number(item) is not None for item in items):
        return items
    decorated = []
    for index, module in enumerate(items):
        number = _switch_number(module)
        switch_key = 9999 if number is None else number
        kind, slot_number, slot_letter = _psu_slot(module)
        decorated.append((switch_key, kind, slot_number, slot_letter, index, module))
    decorated.sort(key=lambda item: item[:5])
    return [item[-1] for item in decorated]


def format_psu_pids(modules):
    """Grouped PIDs of installed supplies: '2 x PWR-C1-715WAC', one PID per line."""
    installed = [module for module in (modules or []) if psu_is_present(module)]
    ordered = sort_power_supplies(installed)
    return format_counted(psu_pid(module) for module in ordered)


def format_psus(modules):
    """Compact PSU list: name|pid|serial|state, one bay per line, switch order."""
    parts = []
    for module in sort_power_supplies(modules):
        parts.append("|".join([
            _as_text(module.get("name")),
            psu_pid(module),
            _as_text(module.get("serialNumber")),
            psu_state(module),
        ]))
    return "\n".join(parts)


def get_modules(token, device_id, controller=None):
    """
    Paginated modules for one device.

    GET /dna/intent/api/v1/network-device/module?deviceId=

    Raises:
        Exception: If the request fails or the body is not JSON.
    """
    controller = config.resolve_controller(controller)
    if not device_id:
        raise Exception("device_id is required to list modules")

    offset = 1
    modules = []

    while True:
        response = _request(
            "GET",
            controller.modules_url,
            token,
            controller=controller,
            params={"deviceId": device_id, "offset": offset, "limit": max_limit},
        )
        data = _json_body(response, f"fetch modules for {device_id}")
        items = data.get("response") if isinstance(data, dict) else None
        if items is None:
            items = []
        elif not isinstance(items, list):
            items = [items]

        modules.extend(item for item in items if isinstance(item, dict))
        if len(items) < max_limit:
            break
        offset += max_limit

    return modules


def get_equipment(token, device_id, equipment_type="PowerSupply", controller=None):
    """
    Equipment of one type for one device.

    GET /dna/intent/api/v1/network-device/{deviceUuid}/equipment?type=PowerSupply

    Raises:
        Exception: If the request fails or the body is not JSON.
    """
    controller = config.resolve_controller(controller)
    if not device_id:
        raise Exception("device_id is required to list equipment")

    url = controller.endpoint("device_equipment", device_id=device_id)
    response = _request(
        "GET",
        url,
        token,
        controller=controller,
        params={"type": equipment_type},
    )
    data = _json_body(response, f"fetch {equipment_type} for {device_id}")
    items = data.get("response") if isinstance(data, dict) else None
    if items is None:
        return []
    if not isinstance(items, list):
        items = [items]
    return [item for item in items if isinstance(item, dict)]


def load_psus(token, device_id, controller=None):
    """
    PSU rows for one device.

    Uses the equipment API. An empty 200 is an error string, not a silent zero.
    A failed equipment call falls back to the module list.

    Returns:
        tuple[list[dict], str]: supplies, error (empty on success)
    """
    controller = config.resolve_controller(controller)
    try:
        supplies = get_equipment(token, device_id, "PowerSupply", controller=controller)
    except Exception as equip_error:
        try:
            modules = get_modules(token, device_id, controller=controller)
        except Exception as module_error:
            return [], f"{equip_error}; modules {module_error}"
        supplies = power_supplies(modules)
        if not supplies:
            return [], f"{equip_error}; no PSU modules"
        return supplies, ""

    if not supplies:
        return [], "no PowerSupply equipment"
    return supplies, ""


def _get_json(url, token, what, controller=None):
    response = _request("GET", url, token, controller=controller)
    return _json_body(response, what)


def find_poe_view(token, controller=None):
    """
    Locate the Network Devices / PoE report view and its detail payload.

    Returns:
        tuple[dict, dict, dict]: view group, view summary, view details
    """
    controller = config.resolve_controller(controller)
    groups = _as_list(_get_json(
        controller.view_groups_url, token, "list report view groups", controller
    ))
    group = _named(groups, "Network Devices")
    if not group:
        names = ", ".join(_named_labels(groups)) or "(none)"
        raise Exception(f"Report view group 'Network Devices' not found. Groups: {names}")

    group_id = group.get("viewGroupId") or group.get("id")
    if not group_id:
        raise Exception("Network Devices view group has no id")

    views_payload = _get_json(
        controller.endpoint("report_view_group", group_id=group_id),
        token,
        "list views in Network Devices",
        controller,
    )
    views = _as_list(views_payload)
    view = _named(views, "PoE")
    if not view:
        names = ", ".join(_named_labels(views)) or "(none)"
        raise Exception(f"PoE view not found under Network Devices. Views: {names}")

    view_id = view.get("viewId") or view.get("id")
    if not view_id:
        raise Exception("PoE view has no id")

    details = _unwrap(_get_json(
        controller.endpoint("report_view", group_id=group_id, view_id=view_id),
        token,
        "get PoE view details",
        controller,
    ))
    if not details:
        details = view
    details.setdefault("viewId", view_id)
    details.setdefault("name", view.get("name") or view.get("viewName") or "PoE")
    return group, view, details


def _named_labels(items):
    labels = []
    for item in items or []:
        if isinstance(item, dict):
            label = ""
            for key in ("name", "viewGroupName", "viewName", "groupName"):
                if item.get(key):
                    label = _as_text(item.get(key))
                    break
            if label:
                labels.append(label)
    return labels


def _filter_required(item):
    return bool(item.get("required") or item.get("mandatory") or item.get("isRequired"))


def _location_filters(view, site):
    """Location scope plus a check that no other filter is marked required."""
    filters = view.get("filters") or []
    location = None
    for item in filters:
        if not isinstance(item, dict):
            continue
        if _as_text(item.get("name")).strip().lower() == "location":
            location = item
            continue
        if _filter_required(item):
            raise Exception(
                "PoE view requires filter "
                f"'{item.get('name') or item.get('displayName')}', which this script does not set"
            )

    name = (location or {}).get("name") or "Location"
    display = (location or {}).get("displayName") or "Location"
    filter_type = (
        (location or {}).get("type")
        or (location or {}).get("filterType")
        or "MULTI_SELECT_TREE"
    )
    return [{
        "name": name,
        "displayName": display,
        "type": filter_type,
        "value": [{"value": site, "displayValue": site}],
    }]


def _csv_format(view):
    for item in view.get("formats") or []:
        if not isinstance(item, dict):
            continue
        label = _as_text(item.get("formatType") or item.get("name")).upper()
        if label == "CSV":
            return {"formatType": "CSV", "name": item.get("name") or "CSV"}
    return {"formatType": "CSV", "name": "CSV"}


def usage_display_name(view):
    """Display name of powerConsumedPercentage, when the view metadata has it."""
    groups = view.get("fieldGroups") or []
    for group in groups:
        if not isinstance(group, dict):
            continue
        for field in group.get("fields") or []:
            if not isinstance(field, dict):
                continue
            if field.get("name") == "powerConsumedPercentage":
                return field.get("displayName") or ""
    return ""


# Published PoE view fields. Used when the view details omit field groups.
# An empty fieldGroups list makes this cluster emit a Filters-only file.
_POE_FIELDS = (
    ("managementIpAddr", "IP Address"),
    ("nwDeviceName", "Device Name"),
    ("date", "Date"),
    ("site", "Site"),
    ("powerBudget", "Power Budget"),
    ("powerConsumed", "Power Consumed"),
    ("powerConsumedPercentage", "Power Usage(%)"),
    ("poeUsedPortCount", "PoE Port Count"),
    ("fastPoeEnabledCount", "Fast PoE Count"),
    ("perpetualPoeEnabledCount", "Perpetual PoE Count"),
    ("PolicePoeEnabledCount", "PoE Police Count"),
    ("poeOperPriorityHighCount", "PoE Priority High Count"),
)


def _column_role(field_name):
    """Map a PoE view field name to usage, budget, or consumed."""
    key = _header_key(field_name)
    if not key:
        return None
    if "percent" in key or "usage" in key:
        return "usage"
    if "budget" in key or "allocat" in key:
        return "budget"
    if "consum" in key:
        return "consumed"
    return None


def _report_watt_columns(field_groups):
    """Display names the report was asked to use for the watt columns."""
    found = {"usage": "", "budget": "", "consumed": ""}
    for group in field_groups or []:
        if not isinstance(group, dict):
            continue
        for field in group.get("fields") or []:
            if not isinstance(field, dict):
                continue
            role = _column_role(field.get("name") or field.get("fieldName"))
            if role and not found[role]:
                found[role] = _as_text(field.get("displayName") or field.get("name")).strip()
    return found


def _report_field_groups(view):
    """Field groups to request. Copies the view, or the published PoE list."""
    groups = []
    for group in view.get("fieldGroups") or []:
        if not isinstance(group, dict):
            continue
        fields = []
        for field in group.get("fields") or []:
            if not isinstance(field, dict):
                continue
            name = field.get("name") or field.get("fieldName")
            if not name:
                continue
            fields.append({
                "name": name,
                "displayName": field.get("displayName") or name,
            })
        if not fields:
            continue
        group_name = group.get("fieldGroupName") or group.get("groupName") or "response"
        groups.append({
            "fieldGroupName": group_name,
            "fieldGroupDisplayName": group.get("fieldGroupDisplayName") or group_name,
            "fields": fields,
        })
    if groups:
        return groups
    return [{
        "fieldGroupName": "response",
        "fieldGroupDisplayName": "response",
        "fields": [{"name": name, "displayName": label} for name, label in _POE_FIELDS],
    }]


def build_report_request(group, view, site, name):
    """POST body for a one-shot CSV download of the PoE view."""
    group_id = group.get("viewGroupId") or group.get("id")
    view_id = view.get("viewId") or view.get("id")
    version = (
        group.get("viewGroupVersion")
        or group.get("version")
        or view.get("viewGroupVersion")
        or "2.0.0"
    )
    category = group.get("dataCategory") or group.get("category") or _named_label(group)
    body = {
        "name": name,
        "viewGroupId": group_id,
        "viewGroupVersion": version,
        "deliveries": [{"type": "DOWNLOAD"}],
        "schedule": {"type": "SCHEDULE_NOW"},
        "view": {
            "name": view.get("name") or view.get("viewName") or "PoE",
            "viewId": view_id,
            "format": _csv_format(view),
            "fieldGroups": _report_field_groups(view),
            "filters": _location_filters(view, site),
        },
    }
    if category:
        body["dataCategory"] = category
    return body


def _named_label(item):
    for key in ("name", "viewGroupName", "viewName", "groupName"):
        if isinstance(item, dict) and item.get(key):
            return _as_text(item.get(key))
    return ""


def create_report(token, body, controller=None):
    controller = config.resolve_controller(controller)
    response = _request("POST", controller.reports_url, token, controller=controller, json=body)
    data = _json_body(response, "create PoE report")
    report_id = _first(data, "reportId")
    if not report_id:
        raise Exception(f"PoE report response had no reportId: {_as_text(data)[:180]}")
    return report_id


def _execution_list(data):
    if isinstance(data, dict):
        if isinstance(data.get("executions"), list):
            return data["executions"]
        inner = data.get("response")
        if isinstance(inner, dict) and isinstance(inner.get("executions"), list):
            return inner["executions"]
        if isinstance(inner, list):
            return inner
    if isinstance(data, list):
        return data
    return []


def _execution_status(execution):
    if not isinstance(execution, dict):
        return ""
    return _as_text(
        execution.get("processStatus") or execution.get("requestStatus") or execution.get("status")
    )


def wait_for_execution(token, report_id, timeout, controller=None):
    """
    Poll report executions until one completes.

    Returns:
        str: executionId

    Raises:
        Exception: On failure status or timeout.
    """
    controller = config.resolve_controller(controller)
    deadline = time.monotonic() + timeout
    url = controller.endpoint("report_executions", report_id=report_id)
    last = "not started"
    while True:
        data = _get_json(url, token, "list PoE report executions", controller)
        executions = [item for item in _execution_list(data) if isinstance(item, dict)]
        if executions:
            current = executions[-1]
            last = _execution_status(current) or last
            status = last.lower()
            execution_id = current.get("executionId") or current.get("id")
            print(f"PoE report {report_id}: {last}")
            if status in _DONE_STATUS and execution_id:
                return execution_id
            if status in _FAIL_STATUS:
                errors = current.get("errors") or []
                detail = "; ".join(_as_text(item) for item in errors) if errors else last
                raise Exception(f"PoE report failed: {detail}")
        else:
            print(f"PoE report {report_id}: waiting for an execution")

        if time.monotonic() >= deadline:
            raise Exception(f"PoE report timed out after {timeout:.0f}s (last status: {last})")
        time.sleep(report_poll_seconds)


def _looks_like_csv(text):
    return "," in text and ("\n" in text or "\r" in text)


def _csv_from_download(token, response, controller=None):
    """CSV text from a download body. The gateway may label a CSV file as JSON."""
    content_type = _as_text(response.headers.get("Content-Type")).lower()
    try:
        text = response.content.decode("utf-8-sig")
    except Exception:
        text = response.text or ""
    stripped = text.lstrip()
    if "json" not in content_type and not stripped.startswith("{") and not stripped.startswith("["):
        return text

    try:
        data = response.json()
    except ValueError:
        data = None
    if isinstance(data, str):
        return data
    if isinstance(data, dict):
        for key in ("data", "file", "content", "csv"):
            if isinstance(data.get(key), str) and "," in data[key]:
                return data[key]
        embedded = _first(data, "downloadUrl") or _first(data, "url")
        if isinstance(embedded, str) and embedded.startswith("http"):
            follow = _request("GET", embedded, token, controller=controller)
            if 200 <= follow.status_code < 300:
                return follow.content.decode("utf-8-sig")
    if data is None and _looks_like_csv(text):
        return text
    raise Exception(
        "PoE report download was JSON rather than CSV: "
        + _as_text(text)[:180]
    )


def download_report_csv(token, report_id, execution_id, controller=None):
    """
    Download a completed execution. Returns CSV text.

    The report route produces application/json. Accept text/csv is rejected
    with HTTP 406. One retry uses */* and drops Content-Type.
    """
    controller = config.resolve_controller(controller)
    url = controller.endpoint(
        "report_execution", report_id=report_id, execution_id=execution_id
    )
    response = _request(
        "GET", url, token, controller=controller, headers={"Accept": "application/json"}
    )
    if response.status_code == 406:
        response = _request(
            "GET",
            url,
            token,
            controller=controller,
            headers={"Accept": "*/*", "Content-Type": None},
        )
    if response.status_code < 200 or response.status_code >= 300:
        raise Exception(f"Failed to download PoE report: {_response_error(response)}")
    return _csv_from_download(token, response, controller)


def delete_report(token, report_id, controller=None):
    """Delete a one-shot report configuration. Raises on HTTP failure."""
    controller = config.resolve_controller(controller)
    url = controller.endpoint("report", report_id=report_id)
    response = _request("DELETE", url, token, controller=controller)
    if response.status_code in (200, 202, 204):
        return
    if response.status_code < 200 or response.status_code >= 300:
        raise Exception(f"Failed to delete PoE report {report_id}: {_response_error(response)}")


def _submit_poe_report(token, site, name, controller=None):
    """Create the PoE report. Returns (report_id, watt column display names)."""
    controller = config.resolve_controller(controller)
    site = (site or "Global").strip() or "Global"
    group, _view, details = find_poe_view(token, controller=controller)
    report_name = name or f"switch-power-{time.strftime('%Y%m%d%H%M%S')}"
    body = build_report_request(group, details, site, report_name)
    columns = _report_watt_columns(body["view"].get("fieldGroups"))
    if not columns["usage"]:
        columns["usage"] = usage_display_name(details)
    print(f"Submitting PoE report for site {site}...")
    report_id = create_report(token, body, controller=controller)
    print(f"PoE report id {report_id}")
    return report_id, columns


def _delete_finished_report(token, report_id, controller=None):
    """Delete a report whose CSV is already in hand. Failure is a warning."""
    try:
        delete_report(token, report_id, controller=controller)
        print(f"Deleted PoE report {report_id}")
    except Exception as e:
        print(f"Warning: could not delete PoE report {report_id}: {e}")


def run_poe_report(token, site="Global", timeout=600, name=None, controller=None):
    """
    Create the PoE report, wait, download CSV, then delete the configuration.

    The report is left in place when the download does not succeed.

    Returns:
        tuple[str, str]: CSV text, usage-column display name from view metadata (may be empty)
    """
    controller = config.resolve_controller(controller)
    report_id, columns = _submit_poe_report(token, site, name, controller=controller)
    try:
        execution_id = wait_for_execution(token, report_id, timeout, controller=controller)
        csv_text = download_report_csv(token, report_id, execution_id, controller=controller)
    except Exception as e:
        print(f"Left PoE report {report_id} in place: {e}")
        raise
    _delete_finished_report(token, report_id, controller=controller)
    return csv_text, columns.get("usage") or ""


def load_switch_psus(token, devices, stop_event=None, controller=None):
    """
    PSU cache for inventory switches, in list order.

    Stops between devices when stop_event is set. Other families are skipped.

    Returns:
        dict[str, tuple[list, str]]: device UUID to (supplies, error)
    """
    cache = {}
    for device in devices or []:
        if stop_event is not None and stop_event.is_set():
            break
        if not isinstance(device, dict):
            continue
        if _as_text(device.get("family")).strip() != SWITCH_FAMILY:
            continue
        uuid = _device_uuid(device)
        if not uuid:
            continue
        supplies, error = load_psus(token, uuid, controller=controller)
        cache[uuid] = (supplies, error)
        label = _as_text(device.get("hostname")).strip() or uuid
        suffix = f" ({error})" if error else ""
        present = sum(1 for module in supplies if psu_is_present(module))
        print(f"{label}: {present} PSU(s), {len(supplies)} slot(s){suffix}")
    return cache


def collect_report_context(token, site="Global", timeout=600, name=None, controller=None):
    """
    Submit the PoE report, and while it runs load inventory and switch PSUs.

    The poll loop is unchanged. A failed report sets the stop event so the
    PSU walk does not continue, and the report configuration is kept.

    Returns:
        tuple[str, dict, list, dict]: CSV text, watt-column display names, devices, PSU cache.
        The names dict has keys usage, budget, and consumed (each may be empty).
    """
    controller = config.resolve_controller(controller)
    report_id, columns = _submit_poe_report(token, site, name, controller=controller)
    stop_event = threading.Event()
    holder = {"devices": [], "cache": {}, "error": None}

    def worker():
        try:
            devices = get_all_devices(token, controller=controller)
            holder["devices"] = devices
            holder["cache"] = load_switch_psus(
                token, devices, stop_event, controller=controller
            )
        except Exception as exc:
            holder["error"] = exc

    thread = threading.Thread(target=worker, name="switch-psu")
    thread.start()
    try:
        execution_id = wait_for_execution(token, report_id, timeout, controller=controller)
        csv_text = download_report_csv(
            token, report_id, execution_id, controller=controller
        )
    except Exception as e:
        stop_event.set()
        print(f"Left PoE report {report_id} in place: {e}")
        thread.join()
        raise
    _delete_finished_report(token, report_id, controller=controller)
    thread.join()
    if holder["error"] is not None:
        raise holder["error"]
    return csv_text, columns, holder["devices"], holder["cache"]


def _is_table_header(line):
    """True for the PoE table header, not a one-pair filter row like Location,Global."""
    text = line.strip()
    if not text:
        return False
    folded = text.lower()
    if "power usage" in folded:
        return True
    return text.count(",") >= 3


def _strip_filter_preamble(text):
    """
    Drop the Filters block Catalyst Center prepends to a report CSV.

    Row 1 is Filters, a later row is Location,Global, and the table header
    is the next wide row (Power Usage(%) is on that row). Blank lines sit between them.
    """
    lines = (text or "").splitlines()
    if not lines:
        return ""
    label = lines[0].strip().strip("\"'").lower().rstrip(":")
    if label not in ("filters", "filter"):
        return text or ""
    for index, line in enumerate(lines):
        if _is_table_header(line):
            return "\n".join(lines[index:])
    return text or ""


def parse_csv(text):
    """Return (headers, rows) from a report CSV, skipping a leading Filters block."""
    reader = csv.DictReader(io.StringIO(_strip_filter_preamble(text)))
    headers = list(reader.fieldnames or [])
    rows = []
    for row in reader:
        rows.append({header: _as_text(row.get(header)) for header in headers})
    return headers, rows


def _pick_header(headers, keys):
    keyed = {_header_key(header): header for header in headers}
    for key in keys:
        if key in keyed:
            return keyed[key]
    return None


def find_usage_header(headers, metadata_name=""):
    """Column to insert Power Remaining after."""
    if metadata_name:
        for header in headers:
            if header.strip().lower() == metadata_name.strip().lower():
                return header
    for header in headers:
        if header.strip().lower() in USAGE_HEADERS:
            return header
    folded = _header_key(metadata_name)
    if folded:
        for header in headers:
            if _header_key(header) == folded:
                return header
    for header in headers:
        if _header_key(header) in ("powerusage", "powerusagepercent"):
            return header
    return None


def _is_usage_column(header, usage_header):
    """True for the percent column. A watt column that also says usage is kept."""
    if usage_header and _header_key(header) == _header_key(usage_header):
        return True
    key = _header_key(header)
    if key in ("powerusage", "powerusagepercent"):
        return True
    watt_named = any(word in key for word in _BUDGET_WORDS + _CONSUMED_WORDS)
    if watt_named:
        return False
    return "%" in str(header) or "percent" in key


def _header_matches_name(header, display_name):
    if not display_name:
        return False
    if header.strip().lower() == display_name.strip().lower():
        return True
    folded = _header_key(display_name)
    key = _header_key(header)
    if not folded or key != folded and not (len(folded) >= 8 and key.startswith(folded)):
        return False
    return True


def _column_has_watts(header, rows):
    """True when some cell is a watt reading. IPs and dates do not count."""
    found = False
    for row in rows or []:
        text = _as_text(row.get(header)).strip()
        if not text:
            continue
        if _IP_IN_CELL.search(text) or _DATE_IN_CELL.search(text):
            return False
        if _watts(text) is not None:
            found = True
    return found


def _match_watt_column(headers, rows, kind, display_name, usage_header):
    """
    Budget or consumed column.

    Prefer the view's display name, then powerBudget / powerConsumed, then
    budget/allocated/allocation or consumed/consumption.
    """
    preferred = "powerbudget" if kind == "budget" else "powerconsumed"
    words = _BUDGET_WORDS if kind == "budget" else _CONSUMED_WORDS
    exact = None
    preferred_hit = None
    word_hit = None
    for header in headers:
        if _is_usage_column(header, usage_header):
            continue
        if exact is None and _header_matches_name(header, display_name):
            exact = header
        key = _header_key(header)
        if preferred in key and preferred_hit is None:
            preferred_hit = header
        if word_hit is None and any(word in key for word in words):
            word_hit = header
    for candidate in (exact, preferred_hit, word_hit):
        if candidate and _column_has_watts(candidate, rows):
            return candidate
    return None


def _has_word(header, word):
    return re.search(rf"\b{re.escape(word)}\b", str(header), re.IGNORECASE) is not None


def _find_remaining_column(headers, rows, usage_header):
    """A column that is already remaining or available watts."""
    found = {}
    for header in headers:
        if _is_usage_column(header, usage_header):
            continue
        if not _column_has_watts(header, rows):
            continue
        for word in ("remaining", "available"):
            if word not in found and _has_word(header, word):
                found[word] = header
    return found.get("remaining") or found.get("available")


def _positional_watt_columns(headers, rows, usage_header):
    """Up to two watt columns immediately before Power Usage(%), left to right."""
    if usage_header not in headers:
        return []
    index = headers.index(usage_header) - 1
    found = []
    while index >= 0 and len(found) < 2:
        header = headers[index]
        if _is_usage_column(header, usage_header) or not _column_has_watts(header, rows):
            break
        found.append(header)
        index -= 1
    found.reverse()
    return found


def _watts(value):
    """First number in a report cell. Units and thousands separators are ignored."""
    text = _as_text(value).replace("\xa0", " ").replace(",", "")
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    if not match:
        return None
    return float(match.group(0))


def _format_watts(delta):
    if abs(delta - round(delta)) < 1e-6:
        return str(int(round(delta)))
    return f"{delta:.1f}"


def _remaining_watts(budget, consumed):
    left = _watts(budget)
    used = _watts(consumed)
    if left is None or used is None:
        return ""
    return _format_watts(left - used)


def _remaining_from_percent(budget, usage):
    """budget * (1 - usage/100). usage is a 0-100 percent."""
    left = _watts(budget)
    pct = _watts(usage)
    if left is None or pct is None:
        return ""
    return _format_watts(left * (1 - pct / 100.0))


def _format_watt_cell(value):
    number = _watts(value)
    if number is None:
        return _as_text(value).strip()
    return _format_watts(number)


def insert_power_remaining(headers, rows, usage_name="", budget_name="", consumed_name=""):
    """
    Insert Power Remaining after the usage column.

    Uses the view display names when the CSV kept them, then header words
    (budget/allocated/allocation and consumed/consumption). Otherwise the two
    numeric columns immediately before Power Usage(%), or budget and the
    usage percent when consumed is absent.

    Returns:
        tuple[list[str], list[dict]]
    """
    usage = find_usage_header(headers, usage_name)
    if not usage:
        shown = ", ".join(headers) or "(none)"
        raise Exception(f"PoE report has no Power Usage(%) column. Headers: {shown}")

    budget = _match_watt_column(headers, rows, "budget", budget_name, usage)
    consumed = _match_watt_column(headers, rows, "consumed", consumed_name, usage)
    copied = None
    mode = "blank"
    if budget and consumed:
        mode = "diff"
        print(f"Power Remaining from {budget} minus {consumed}")
    else:
        copied = _find_remaining_column(headers, rows, usage)
        if copied:
            mode = "copy"
            print(f"Power Remaining from {copied}")
        elif budget and _column_has_watts(usage, rows):
            mode = "percent"
            print(f"Power Remaining from {budget} and {usage}")
        else:
            positional = _positional_watt_columns(headers, rows, usage)
            if len(positional) >= 2:
                budget, consumed = positional[0], positional[1]
                mode = "diff"
                print(f"Power Remaining from {budget} minus {consumed}")
            elif len(positional) == 1 and _column_has_watts(usage, rows):
                budget = positional[0]
                mode = "percent"
                print(f"Power Remaining from {budget} and {usage}")
            else:
                shown = ", ".join(headers) or "(none)"
                print(f"Power Remaining could not find watt columns. Headers: {shown}")

    index = headers.index(usage) + 1
    new_headers = list(headers)
    if REMAINING_HEADER not in new_headers:
        new_headers.insert(index, REMAINING_HEADER)

    updated = []
    for row in rows:
        item = dict(row)
        if mode == "diff":
            item[REMAINING_HEADER] = _remaining_watts(row.get(budget), row.get(consumed))
        elif mode == "percent":
            item[REMAINING_HEADER] = _remaining_from_percent(row.get(budget), row.get(usage))
        elif mode == "copy":
            item[REMAINING_HEADER] = _format_watt_cell(row.get(copied))
        else:
            item[REMAINING_HEADER] = ""
        updated.append(item)
    return new_headers, updated


def _index_devices(devices):
    """Group every inventory record that shares a management IP or hostname."""
    by_ip = {}
    by_host = {}
    for device in devices or []:
        if not isinstance(device, dict):
            continue
        ip = _as_text(device.get("managementIpAddress")).strip()
        if ip:
            by_ip.setdefault(ip, []).append(device)
        host = _as_text(device.get("hostname")).split(".")[0].strip().lower()
        if host:
            by_host.setdefault(host, []).append(device)
    return by_ip, by_host


def _dedupe_devices(devices):
    seen = set()
    unique = []
    for device in devices or []:
        key = _device_uuid(device) or id(device)
        if key in seen:
            continue
        seen.add(key)
        unique.append(device)
    return unique


def _platform_ids(device):
    return [part.strip() for part in _as_text(device.get("platformId")).split(",") if part.strip()]


def _match_devices(row, headers, by_ip, by_host):
    ip_header = _pick_header(headers, (
        "managementipaddr",
        "managementipaddress",
        "managementip",
        "ipaddress",
        "deviceip",
    ))
    name_header = _pick_header(headers, (
        "nwdevicename",
        "devicename",
        "hostname",
    ))
    if ip_header:
        ip = _as_text(row.get(ip_header)).strip()
        if ip and ip in by_ip:
            return _dedupe_devices(by_ip[ip])
    if name_header:
        host = _as_text(row.get(name_header)).split(".")[0].strip().lower()
        if host and host in by_host:
            return _dedupe_devices(by_host[host])
    return []


def attach_inventory(headers, rows, devices, token, psu_cache=None, controller=None):
    """
    Append platformId and PSU columns.

    psu_cache maps a device UUID to (supplies, error) already loaded while
    the report ran. A miss still calls the equipment API.

    Returns:
        tuple[list[str], list[dict]]
    """
    controller = config.resolve_controller(controller)
    if psu_cache is None:
        psu_cache = {}
    by_ip, by_host = _index_devices(devices)
    new_headers = list(headers)
    for header in EXTRA_HEADERS:
        if header not in new_headers:
            new_headers.append(header)

    updated = []
    for row in rows:
        item = dict(row)
        matched = _match_devices(row, headers, by_ip, by_host)
        label = ""
        for key in ("nwDeviceName", "Device Name", "hostname"):
            if row.get(key):
                label = row[key]
                break
        if not label:
            name_header = _pick_header(headers, ("nwdevicename", "devicename", "hostname"))
            label = _as_text(row.get(name_header)) if name_header else ""

        if not matched:
            item["platformId"] = ""
            item["psu_slots"] = 0
            item["psu_count"] = 0
            item["psu_pid"] = ""
            item["psus"] = ""
            item["psu_error"] = "device not in inventory"
            print(f"{label or '(unknown)'}: device not in inventory")
            updated.append(item)
            continue

        item["platformId"] = format_counted(
            pid for device in matched for pid in _platform_ids(device)
        )
        supplies = []
        errors = []
        for device in matched:
            uuid = _device_uuid(device)
            if not uuid:
                errors.append("missing device id")
                continue
            if uuid in psu_cache:
                found, error = psu_cache[uuid]
            else:
                found, error = load_psus(token, uuid, controller=controller)
                suffix = f" ({error})" if error else ""
                present = sum(1 for module in found if psu_is_present(module))
                print(f"{label or uuid}: {present} PSU(s), {len(found)} slot(s){suffix}")
            supplies.extend(found)
            if error:
                errors.append(error)
        item["psu_slots"] = len(supplies)
        item["psu_count"] = sum(1 for module in supplies if psu_is_present(module))
        item["psu_pid"] = format_psu_pids(supplies)
        item["psus"] = format_psus(supplies)
        item["psu_error"] = "; ".join(errors)
        updated.append(item)

    return new_headers, updated
