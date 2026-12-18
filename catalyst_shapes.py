"""
Response and request shape adapters for alternate Catalyst Center endpoints.

The tools work on the shapes the primary paths return (see the "default"
shape). When catalyst_endpoints falls back to an alternate path, these helpers
convert its bodies to that shape, so callers do not branch on version.

Adapters are keyed by shape name, not by release. A shape that is identical
from the minimum supported release upward is defined once; release gates live
in catalyst_endpoints (since/until), not here.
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


# --- per-site settings bodies -------------------------------------------------

# Keys that describe where a setting came from, not the setting itself.
INHERITANCE_KEYS = ("inheritedSiteId", "inheritedSiteName")

# The value of a field whose name contains one of these words is never copied into
# a report, whatever the endpoint returns: a configured one is shown as SECRET_PRESENT.
SECRET_PRESENT = "<secret configured>"
_SECRET_HINTS = ("secret", "password", "passphrase", "community", "token", "privatekey")


def get_path(data, path):
    """(found, value) for a dotted path through nested dicts."""
    current = data
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return False, None
        current = current[part]
    return True, current


def is_empty(value):
    """True for None, blank text, and empty containers (also containers of only those)."""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, dict):
        return all(is_empty(v) for v in value.values())
    if isinstance(value, (list, tuple, set)):
        return all(is_empty(v) for v in value)
    return False


def _is_secret_key(key):
    lowered = str(key).lower()
    return any(hint in lowered for hint in _SECRET_HINTS)


def clean_value(value, pick=None):
    """
    Setting value without inheritance markers or empty members.

    The value of a secret-looking field (AAA shared secret, SNMP community or
    password, ...) is replaced by SECRET_PRESENT when it is set and left out when
    it is empty, so two settings differ when a secret is set on one side only,
    never because the secret values differ.

    pick limits a dict to the named keys. Lists keep their order.
    """
    if isinstance(value, dict):
        out = {}
        for key, member in value.items():
            if key in INHERITANCE_KEYS:
                continue
            if pick is not None and key not in pick:
                continue
            member = clean_value(member)
            if _is_secret_key(key) and not is_empty(member):
                member = SECRET_PRESENT
            if not is_empty(member):
                out[key] = member
        return out
    if isinstance(value, (list, tuple)):
        return [member for member in (clean_value(m) for m in value) if not is_empty(member)]
    return value


def setting_value(body, paths, pick=None):
    """
    Value of a setting from a settings response.

    Tries each dotted path in order and returns the first non-empty one as
    (value, section), where section is the dict that carries the inheritance
    markers for it. When every path is empty or absent the result is
    (None, None). The path "*" means the whole response. The body may or may
    not still be wrapped in 'response'.
    """
    data = unwrap(body)
    if not isinstance(data, dict):
        return None, None
    for path in paths:
        found, raw = (True, data) if path == "*" else get_path(data, path)
        if not found:
            continue
        value = clean_value(raw, pick)
        if is_empty(value):
            continue
        if isinstance(raw, dict):
            return value, raw
        parent = path.rsplit(".", 1)[0] if "." in path else None
        section = get_path(data, parent)[1] if parent else data
        return value, section if isinstance(section, dict) else {}
    return None, None


def field_present(body, paths):
    """True when the response carries at least one of the paths (even if empty)."""
    data = unwrap(body)
    if not isinstance(data, dict):
        return False
    return any(path == "*" or get_path(data, path)[0] for path in paths)


def inherited_from(section, site_id=None):
    """
    (site_id, site_name) a setting is inherited from, or None when the response
    carries no marker or the marker names the site itself.
    """
    if not isinstance(section, dict):
        return None
    source_id = section.get("inheritedSiteId")
    source_name = section.get("inheritedSiteName")
    if not source_id and not source_name:
        return None
    if source_id and source_id == site_id:
        return None
    return (source_id or "", source_name or "")


# --- Template Programmer bodies -----------------------------------------------

def is_secret_name(name):
    """True when a variable or field name looks like it holds a secret."""
    return _is_secret_key(name)


def listing(body):
    """
    Records of a list reply. The template-programmer reads answer with a bare
    list on v1 and may wrap the list in 'response' on v2; a single record
    (the v2 description shows one object) counts as a list of one.
    """
    data = unwrap(body)
    if isinstance(data, dict):
        for key in ("items", "templates"):
            if isinstance(data.get(key), list) and not data.get("id"):
                data = data[key]
                break
    if isinstance(data, dict):
        data = [data] if data else []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def normalize_project(item):
    """Project record reduced to id and name."""
    return {"id": str(item.get("id") or ""), "name": str(item.get("name") or "")}


def normalize_template_summary(item):
    """
    Template list record in one shape: id, name, project, composite and the
    committed state.

    v1 names the id 'templateId'; v2 names it 'id'. 'committed' is None when the
    record carries no version list (v2 only returns it on request), else whether
    at least one committed version exists.
    """
    template_id = item.get("id") or item.get("templateId") or ""
    versions = item.get("versionsInfo")
    committed = None if versions is None else bool(versions)
    return {
        "id": str(template_id),
        "name": str(item.get("name") or ""),
        "projectName": str(item.get("projectName") or ""),
        "projectId": str(item.get("projectId") or ""),
        "composite": bool(item.get("composite")),
        "committed": committed,
    }


def template_detail(body):
    """The template object of a details reply, or None."""
    data = unwrap(body)
    return data if isinstance(data, dict) and data else None
