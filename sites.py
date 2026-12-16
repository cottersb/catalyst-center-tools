"""
Site hierarchy helpers for Cisco Catalyst Center (Intent API 2.3.7.9).

Uses:
  GET  /dna/intent/api/v1/site          (getSite)
  PUT  /dna/intent/api/v1/site/{siteId} (updateSite)

Docs:
  https://developer.cisco.com/docs/catalyst-center/2-3-7-9/get-site/
  https://developer.cisco.com/docs/catalyst-center/2-3-7-9/update-site/
"""

import json

import requests

import config

# Site list pagination (offset is 1-based, same family of Intent APIs)
max_limit = 500


def _auth_headers(token, extra=None):
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Auth-Token": token,
    }
    if extra:
        headers.update(extra)
    return headers


def _location_attributes(site):
    """
    Extract Location attributes from additionalInfo.

    Live Catalyst Center returns additionalInfo as a list of objects like:
      {"nameSpace": "Location", "attributes": {"address": "...", "latitude": "...", ...}}
    The OpenAPI schema is loose; tolerate missing/odd shapes.
    """
    additional = site.get("additionalInfo") or []
    if not isinstance(additional, list):
        return {}

    for item in additional:
        if not isinstance(item, dict):
            continue
        if item.get("nameSpace") == "Location":
            attrs = item.get("attributes") or {}
            return attrs if isinstance(attrs, dict) else {}
    return {}


def parse_building(site):
    """
    Normalize a getSite building record into a flat dict for export / matching.

    Returns None if the record is not usable as a building.
    """
    if not isinstance(site, dict):
        return None

    site_id = site.get("id")
    name = site.get("name") or ""
    hierarchy = site.get("siteNameHierarchy") or ""
    parent_name = ""
    if hierarchy and "/" in hierarchy:
        parent_name = hierarchy.rsplit("/", 1)[0]
    elif site.get("parentName"):
        parent_name = site.get("parentName") or ""

    attrs = _location_attributes(site)

    def _num(value):
        if value is None or value == "":
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    return {
        "site_id": site_id,
        "name": name,
        "parent_name": parent_name,
        "site_name_hierarchy": hierarchy,
        "address": attrs.get("address") or attrs.get("addressInheritedFrom") or "",
        "latitude": _num(attrs.get("latitude")),
        "longitude": _num(attrs.get("longitude")),
        "country": attrs.get("country") or "",
        "type": (site.get("type") or attrs.get("type") or "").lower(),
        "raw": site,
    }


def get_sites(token, site_type=None, name=None, site_id=None, controller=None):
    """
    List sites with optional filters (paginated).

    Args:
        token: X-Auth-Token
        site_type: area | building | floor
        name: site name hierarchy (e.g. Global/Region/Site)
        site_id: specific site UUID

    Returns:
        list[dict]: raw site objects from the API
    """
    controller = config.resolve_controller(controller)
    headers = _auth_headers(token)
    offset = 1
    limit = max_limit
    sites = []

    while True:
        params = {"offset": offset, "limit": limit}
        if site_type:
            params["type"] = site_type
        if name:
            params["name"] = name
        if site_id:
            params["siteId"] = site_id

        try:
            response = requests.get(
                controller.sites_url,
                headers=headers,
                params=params,
                verify=controller.verify_ssl,
            )
            response.raise_for_status()
            data = response.json()
        except requests.exceptions.RequestException as e:
            raise Exception(f"Failed to list sites: {e}")
        except ValueError as e:
            raise Exception(f"Failed to parse site list response: {e}")

        items = data.get("response") or []
        if not isinstance(items, list):
            # Some responses wrap a single site
            items = [items] if items else []

        sites.extend(items)
        print(f"Fetched {len(items)} site(s) (offset={offset}, type={site_type or 'any'})")

        if site_id or len(items) < limit:
            break
        offset += limit

    return sites


def get_buildings(token, controller=None):
    """Return normalized building dicts for all buildings in the hierarchy."""
    raw = get_sites(token, site_type="building", controller=controller)
    buildings = []
    for site in raw:
        parsed = parse_building(site)
        if parsed and parsed.get("site_id"):
            buildings.append(parsed)
    return buildings


def build_update_payload(
    name,
    parent_name,
    latitude,
    longitude,
    address=None,
    country=None,
):
    """
    Build updateSite request body for type=building.

    Required by API: type, site.building.{name, parentName, latitude, longitude}
    Some Catalyst Center deployments require country on building updates.
    """
    building = {
        "name": name,
        "parentName": parent_name,
        "latitude": float(latitude),
        "longitude": float(longitude),
    }
    if address is not None and address != "":
        building["address"] = address
    if country is not None and country != "":
        building["country"] = country

    return {
        "type": "building",
        "site": {
            "building": building,
        },
    }


def update_building(token, site_id, payload, run_sync=True, timeout=60, controller=None):
    """
    PUT /dna/intent/api/v1/site/{siteId}

    Args:
        token: X-Auth-Token
        site_id: Building site UUID
        payload: Body from build_update_payload
        run_sync: Send __runsync header (wait for BAPI when possible)
        timeout: __timeout seconds when run_sync is True

    Returns:
        dict: Parsed JSON body from the API
    """
    controller = config.resolve_controller(controller)
    url = f"{controller.sites_url}/{site_id}"
    extra = {
        # Required by the OpenAPI for this operation
        "__persistbapioutput": "true",
    }
    if run_sync:
        extra["__runsync"] = "true"
        extra["__timeout"] = str(timeout)

    headers = _auth_headers(token, extra=extra)

    try:
        response = requests.put(
            url,
            headers=headers,
            data=json.dumps(payload),
            verify=controller.verify_ssl,
        )
        response.raise_for_status()
        if not response.text:
            return {"status": "accepted", "http_status": response.status_code}
        return response.json()
    except requests.exceptions.RequestException as e:
        detail = ""
        if getattr(e, "response", None) is not None:
            try:
                detail = e.response.text
            except Exception:
                detail = str(e.response.status_code)
        raise Exception(f"Failed to update site {site_id}: {e} {detail}".strip())
    except ValueError as e:
        raise Exception(f"Failed to parse update site response for {site_id}: {e}")


def extract_task_id(update_response):
    """Best-effort task id from an updateSite response (sync or async shapes)."""
    if not isinstance(update_response, dict):
        return None

    # Common Intent shapes
    resp = update_response.get("response")
    if isinstance(resp, dict):
        if resp.get("taskId"):
            return resp["taskId"]
        if resp.get("id") and resp.get("serviceType"):
            return resp["id"]

    if update_response.get("taskId"):
        return update_response["taskId"]
    return None
