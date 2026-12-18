"""
Version-aware endpoint registry for the Catalyst Center API.

Each operation has an ordered list of Variants. A variant is a path template
plus the release range where it is documented:

  since  first release that has the path (inclusive; default: MIN_SUPPORTED)
  until  first release that no longer has it (exclusive, default: never)
  shape  name of the response/request shape the path uses (see catalyst_shapes)

Identical paths across releases are registered once with a minimum version
(and optionally until), not copied per patch. Callers ask for an operation by
name. The registry drops variants outside the controller's release and orders
the rest. call_variants() also retries the next variant when a path answers
404/405/410/501, and remembers the one that worked for that host, so a release
outside the documented ranges still ends up on a path it supports.

To support a new release, extend since/until only when the path truly changes.
To add an endpoint (for example for a new audit), add an Operation to OPERATIONS.
"""

from dataclasses import dataclass
from urllib.parse import quote

from catalyst_versions import compare, get_api_version, host_key, min_supported_tuple

# HTTP statuses that mean "this path does not exist here" rather than "the call failed".
MISSING_STATUSES = (404, 405, 410, 501)

# Both bases are 1-based and capped at 500 on the paged list endpoints used here.
PAGE_LIMIT = 500
PAGE_START = 1

# Default lower bound for paths that are the same from the support floor upward.
_MIN = min_supported_tuple()


class EndpointUnavailable(Exception):
    """The operation has no path for the controller's release."""


@dataclass(frozen=True)
class Variant:
    path: str
    since: tuple = ()
    until: tuple = ()
    shape: str = "default"

    def available(self, version):
        lower = self.since or _MIN
        if compare(version, lower) < 0:
            return False
        if self.until and compare(version, self.until) >= 0:
            return False
        return True


def _single(path, since=_MIN, shape="default"):
    """One path that applies from since (default: minimum supported) upward."""
    return (Variant(path, since=since, shape=shape),)


_INTENT = "/dna/intent/api/v1"
_INTENT_V2 = "/dna/intent/api/v2"

OPERATIONS = {
    # Authentication. Release lookup paths live in catalyst_versions because
    # they run before the release is known.
    "auth_token": _single("/dna/system/api/v1/auth/token"),

    # Inventory
    "network_devices": _single(f"{_INTENT}/network-device"),
    "network_device_sync": _single(f"{_INTENT}/network-device/sync"),
    "device_modules": _single(f"{_INTENT}/network-device/module"),
    "device_equipment": _single(f"{_INTENT}/network-device/{{device_id}}/equipment"),

    # Command runner
    "command_runner_read": _single(f"{_INTENT}/network-device-poller/cli/read-request"),

    # Site hierarchy. The v1 site API is the documented path from the support
    # floor upward; the site-design list and building-v2 paths are alternates.
    "sites": (
        Variant(f"{_INTENT}/site", since=_MIN),
        Variant(f"{_INTENT}/sites", since=_MIN, shape="sites_v1"),
    ),
    # Network Settings endpoints (`/sites/{id}/...Settings`) document the site
    # id as coming from GET /sites. Prefer that list for settings audits so the
    # id matches what telemetrySettings and siblings expect.
    "sites_for_settings": (
        Variant(f"{_INTENT}/sites", since=_MIN, shape="sites_v1"),
        Variant(f"{_INTENT}/site", since=_MIN),
    ),
    "site_update": (
        Variant(f"{_INTENT}/site/{{site_id}}", since=_MIN),
        Variant("/dna/intent/api/v2/buildings/{site_id}", since=_MIN, shape="buildings_v2"),
    ),
    "building": _single("/dna/intent/api/v2/buildings/{site_id}"),

    # Task and file services. Preference order differs by major line: the
    # /api/v1 gateway paths are what 2.3.7.x returns in its own task URLs;
    # 3.x documents /dna/intent first. The same path is listed twice only to
    # change order, not as a per-patch copy. The tasks-service path is a last
    # resort with a different body (shape tasks_v1).
    "task": (
        Variant("/api/v1/task/{task_id}", since=_MIN, until=(3, 0)),
        Variant(f"{_INTENT}/task/{{task_id}}", since=_MIN),
        Variant("/api/v1/task/{task_id}", since=(3, 0)),
        Variant(f"{_INTENT}/tasks/{{task_id}}", since=_MIN, shape="tasks_v1"),
    ),
    "file": (
        Variant("/api/v1/file/{file_id}", since=_MIN, until=(3, 0)),
        Variant(f"{_INTENT}/file/{{file_id}}", since=_MIN),
        Variant("/api/v1/file/{file_id}", since=(3, 0)),
    ),

    # Reports (PoE report flow)
    "report_view_groups": _single(f"{_INTENT}/data/view-groups"),
    "report_view_group": _single(f"{_INTENT}/data/view-groups/{{group_id}}"),
    "report_view": _single(f"{_INTENT}/data/view-groups/{{group_id}}/views/{{view_id}}"),
    "reports": _single(f"{_INTENT}/data/reports"),
    "report": _single(f"{_INTENT}/data/reports/{{report_id}}"),
    "report_executions": _single(f"{_INTENT}/data/reports/{{report_id}}/executions"),
    "report_execution": _single(
        f"{_INTENT}/data/reports/{{report_id}}/executions/{{execution_id}}"
    ),

    # Per-site settings, for cross-site audits. Same path from the support
    # floor upward unless a range says otherwise. Each takes the site UUID as
    # {site_id}.
    "site_aaa_settings": _single(f"{_INTENT}/sites/{{site_id}}/aaaSettings"),
    "site_banner_settings": _single(f"{_INTENT}/sites/{{site_id}}/bannerSettings"),
    "site_dhcp_settings": _single(f"{_INTENT}/sites/{{site_id}}/dhcpSettings"),
    "site_dns_settings": _single(f"{_INTENT}/sites/{{site_id}}/dnsSettings"),
    "site_ntp_settings": _single(f"{_INTENT}/sites/{{site_id}}/ntpSettings"),
    "site_telemetry_settings": _single(f"{_INTENT}/sites/{{site_id}}/telemetrySettings"),
    "site_time_zone_settings": _single(f"{_INTENT}/sites/{{site_id}}/timeZoneSettings"),
    "site_image_distribution_settings": _single(
        f"{_INTENT}/sites/{{site_id}}/imageDistributionSettings"
    ),
    "site_device_credentials": _single(f"{_INTENT}/sites/{{site_id}}/deviceCredentials"),
    # Absent before 3.2; present from 3.2 upward (checked on 3.2.3).
    "site_location_server_settings": (
        Variant(f"{_INTENT}/sites/{{site_id}}/locationServerSettings", since=(3, 2)),
    ),

    # Template Programmer (CLI templates), for the template audit. Same paths
    # from the support floor upward. The v2 reads are listed first: they page
    # (offset/limit, max 500) and the v2 template list can carry version
    # details. The v1 reads are the fallback; they return the whole list in
    # one reply.
    "template_projects": (
        Variant(f"{_INTENT_V2}/template-programmer/project", since=_MIN, shape="template_v2"),
        Variant(f"{_INTENT}/template-programmer/project", since=_MIN, shape="template_v1"),
    ),
    "template_list": (
        Variant(f"{_INTENT_V2}/template-programmer/template", since=_MIN, shape="template_v2"),
        Variant(f"{_INTENT}/template-programmer/template", since=_MIN, shape="template_v1"),
    ),
    # Full template (body, parameters, device types). latestVersion=true reads
    # the latest committed version.
    "template_details": _single(f"{_INTENT}/template-programmer/template/{{template_id}}"),
}

# Preferred variant per host and operation, set by the first path that answers.
_preferred = {}


def reset_preferences():
    _preferred.clear()


def variants_for(controller, operation):
    """Variants documented for the controller's release, in order."""
    try:
        variants = OPERATIONS[operation]
    except KeyError:
        raise KeyError(f"unknown API operation {operation!r}") from None
    version = get_api_version(controller).number
    available = [v for v in variants if v.available(version)]
    if not available:
        raise EndpointUnavailable(
            f"{operation} is not available on Catalyst Center "
            f"{get_api_version(controller).text}"
        )
    chosen = _preferred.get(host_key(controller) + (operation,))
    if chosen in available:
        available.remove(chosen)
        available.insert(0, chosen)
    return available


def _fill(path, path_params):
    return path.format(**{k: quote(str(v), safe="") for k, v in path_params.items()})


def endpoint_url(controller, operation, **path_params):
    """Full URL of the first variant for the controller's release."""
    variant = variants_for(controller, operation)[0]
    return f"{controller.base_url}{_fill(variant.path, path_params)}"


def is_missing(response):
    return getattr(response, "status_code", 200) in MISSING_STATUSES


def call_variants(controller, operation, call, **path_params):
    """
    Run call(url, variant) against each variant until one exists.

    call performs the HTTP request and returns the response. A response with a
    "path missing" status moves on to the next variant. Connection errors raise.
    When every variant is missing, the first variant's response comes back so
    the caller reports the primary path.

    Returns:
        tuple: (response, variant)
    """
    first = None
    for variant in variants_for(controller, operation):
        url = f"{controller.base_url}{_fill(variant.path, path_params)}"
        response = call(url, variant)
        if not is_missing(response):
            _preferred[host_key(controller) + (operation,)] = variant
            return response, variant
        if first is None:
            first = (response, variant)
    return first


def paginate(fetch, limit=None, start=PAGE_START):
    """
    Collect every item from a paged list.

    fetch(offset, limit) returns one page as a list. Paging stops on a short
    page. Offsets are 1-based record numbers, as on the Intent list APIs.
    """
    limit = PAGE_LIMIT if limit is None else limit
    items = []
    offset = start
    while True:
        page = fetch(offset, limit)
        items.extend(page)
        if len(page) < limit:
            return items
        offset += limit
