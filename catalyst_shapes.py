"""
Response and request shape adapters for alternate Catalyst Center endpoints.

The tools work on the shapes the primary paths return (see the "default"
shape). When catalyst_endpoints falls back to an alternate path, these helpers
convert its bodies to that shape, so callers do not branch on version.
"""

import re

TASK_DONE_STATUSES = {"SUCCESS", "SUCCEEDED", "COMPLETED", "COMPLETE"}
TASK_FAILED_STATUSES = {"FAILURE", "FAILED", "ERROR"}

_FILE_PATH = re.compile(r"/file/([^/\s\"'?]+)")


def unwrap(body):
    """The 'response' member of an Intent body, or the body itself."""
    if isinstance(body, dict) and "response" in body:
        return body["response"]
    return body


def token_from_body(body):
    """Auth token from a login response. Accepts 'Token' or 'token'."""
    if not isinstance(body, dict):
        raise KeyError("Token")
    for key in ("Token", "token"):
        if body.get(key):
            return body[key]
    raise KeyError("Token")


def normalize_task(task, shape="default"):
    """
    Task object in the legacy shape the pollers read.

    Legacy task: endTime appears when finished, isError, failureReason, and a
    progress string (a JSON object with fileId for command-runner tasks).
    The tasks-service shape reports a status string instead.
    """
    if shape != "tasks_v1" or not isinstance(task, dict):
        return task
    out = dict(task)
    status = str(task.get("status") or "").upper()
    failed = status in TASK_FAILED_STATUSES or bool(task.get("isError"))
    finished = failed or status in TASK_DONE_STATUSES or task.get("endTime") not in (None, "")
    out["isError"] = failed
    if finished:
        out["endTime"] = task.get("endTime") or task.get("lastUpdate") or 0
    else:
        out.pop("endTime", None)
    if failed and not out.get("failureReason"):
        out["failureReason"] = task.get("errorMessage") or task.get("errorCode") or ""
    if not out.get("progress"):
        out["progress"] = task.get("resultLocation") or ""
    return out


def file_id_from_text(text):
    """File id from a '/file/<id>' style location, or None."""
    match = _FILE_PATH.search(str(text or ""))
    return match.group(1) if match else None


def normalize_site(site, shape="default"):
    """Site record in the v1 /site shape (siteNameHierarchy, additionalInfo)."""
    if shape != "sites_v1" or not isinstance(site, dict):
        return site
    out = dict(site)
    if not out.get("siteNameHierarchy"):
        out["siteNameHierarchy"] = site.get("nameHierarchy") or ""
    return out


def location_info(building):
    """additionalInfo block (v1 shape) from a building-v2 record."""
    attrs = {"type": "building"}
    for key in ("address", "latitude", "longitude", "country"):
        value = building.get(key)
        if value is not None:
            attrs[key] = value
    return [{"nameSpace": "Location", "attributes": attrs}]


def building_v2_body(payload, parent_id):
    """
    Building-v2 update body from a v1 updateSite payload.

    v1 names the parent by hierarchy; v2 takes the parent's id, so the caller
    supplies the building's current parent id.
    """
    building = ((payload or {}).get("site") or {}).get("building") or {}
    body = {"name": building.get("name")}
    if parent_id:
        body["parentId"] = parent_id
    for key in ("latitude", "longitude", "address", "country"):
        if building.get(key) not in (None, ""):
            body[key] = building[key]
    return body
