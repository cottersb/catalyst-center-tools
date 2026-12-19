"""
Invented fixtures that follow live Catalyst Center list and settings shapes.

Names, ids and addresses are placeholders. Nothing here was copied from a
controller. Paging helpers model list behaviour the published mocks omit:
GET /site can return more rows than limit and repeats Global past the end;
GET /sites uses type=global and may omit nameHierarchy on Global.
"""

from urllib.parse import urlparse

import requests

from audit_helpers import Reply, controller_for

GLOBAL_ID = "id-global"
AREA_ID = "id-area"
BUILDING_ID = "id-building"
FLOOR_ID = "id-floor"

# GET /sites: Global has id, name, type only. Children carry nameHierarchy.
# Order is not the unpaged hierarchy order.
SITES_DESIGN = [
    {"id": FLOOR_ID, "name": "floor_1", "nameHierarchy": "Global/site_a/building_b/floor_1",
     "type": "floor", "parentId": BUILDING_ID},
    {"id": GLOBAL_ID, "name": "Global", "type": "global"},
    {"id": AREA_ID, "name": "site_a", "nameHierarchy": "Global/site_a", "type": "area",
     "parentId": GLOBAL_ID},
    {"id": BUILDING_ID, "name": "building_b", "nameHierarchy": "Global/site_a/building_b",
     "type": "building", "parentId": AREA_ID},
]

BUILDING_V2 = {
    "id": BUILDING_ID,
    "parentId": AREA_ID,
    "name": "building_b",
    "nameHierarchy": "Global/site_a/building_b",
    "type": "building",
    "latitude": 10.5,
    "longitude": -20.25,
    "address": "1 Example Way",
    "country": "United States",
}

# GET /site: no top-level type. Global additionalInfo is empty. Floor has
# Location plus mapsSummary and mapGeometry.
SITES_V1 = [
    {
        "id": GLOBAL_ID,
        "name": "Global",
        "siteNameHierarchy": "Global",
        "additionalInfo": [],
    },
    {
        "id": AREA_ID,
        "name": "site_a",
        "siteNameHierarchy": "Global/site_a",
        "additionalInfo": [{"nameSpace": "Location", "attributes": {"type": "area"}}],
    },
    {
        "id": BUILDING_ID,
        "name": "building_b",
        "siteNameHierarchy": "Global/site_a/building_b",
        "additionalInfo": [{
            "nameSpace": "Location",
            "attributes": {
                "type": "building",
                "address": "1 Example Way",
                "latitude": "10.5",
                "longitude": "-20.25",
                "country": "United States",
            },
        }],
    },
    {
        "id": FLOOR_ID,
        "name": "floor_1",
        "siteNameHierarchy": "Global/site_a/building_b/floor_1",
        "additionalInfo": [
            {"nameSpace": "Location", "attributes": {"type": "floor"}},
            {"nameSpace": "mapsSummary", "attributes": {"mapCount": 1}},
            {"nameSpace": "mapGeometry", "attributes": {"width": "100"}},
        ],
    },
]


def live_site_page(records, offset, limit):
    """
    GET /site paging: the first page may return one extra row, and a request
    past the last record returns Global instead of an empty list.
    """
    global_row = records[0]
    start = max(0, offset - 1)
    if start >= len(records):
        return [global_row]
    extra = 1 if offset == 1 else 0
    page = list(records[start:start + limit + extra])
    return page or [global_row]


def live_sites_page(records, offset, limit):
    """GET /sites paging: 1-based window; past the end is an empty list."""
    start = max(0, offset - 1)
    return list(records[start:start + limit])


def many_v1_sites(total):
    """Invented /site inventory of `total` records, Global first."""
    if total < 1:
        return []
    rows = [dict(SITES_V1[0])]
    for index in range(1, total):
        rows.append({
            "id": "id-site-%d" % index,
            "name": "site_%d" % index,
            "siteNameHierarchy": "Global/site_%d" % index,
            "additionalInfo": [{"nameSpace": "Location", "attributes": {"type": "area"}}],
        })
    return rows


class HtmlReply:
    """HTTP reply whose body is HTML, not JSON."""

    def __init__(self, text, status=404):
        self.text = text
        self.status_code = status
        self.headers = {"Content-Type": "text/html"}

    def json(self):
        raise ValueError("not JSON")

    def raise_for_status(self):
        if not 200 <= self.status_code < 300:
            raise requests.exceptions.HTTPError("Status %s" % self.status_code)


LOCATION_SERVER_HTML = (
    "<html><head><title>Not Found</title></head>"
    "<body><h1>404</h1><p>The requested URL was not found.</p></body></html>"
)


def live_settings_bodies(inherited=None):
    """
    Per-site settings bodies with live extras: top-level version, null
    credential members, empty objects, telemetry external server lists, AAA
    without sharedSecret, banner type only. Inheritance markers sit on
    applicationVisibility, not on the nested collector.
    """
    def wrap(inner):
        body = {"response": dict(inner), "version": "1.5.1"}
        return body

    def marked(section):
        if not inherited:
            return dict(section)
        out = dict(section)
        out["inheritedSiteId"] = inherited[0]
        out["inheritedSiteName"] = inherited[1]
        return out

    visibility = {
        "collector": {"collectorType": "Builtin"},
        "enableOnWiredAccessDevices": False,
    }
    if inherited:
        visibility["inheritedSiteId"] = inherited[0]
        visibility["inheritedSiteName"] = inherited[1]

    return {
        "site_ntp_settings": wrap({"ntp": marked({"servers": ["ntp1.example.com"]})}),
        "site_dns_settings": wrap({
            "dns": marked({"domainName": "example.com", "dnsServers": ["198.51.100.1"]}),
        }),
        "site_dhcp_settings": wrap({"dhcp": marked({"servers": ["192.0.2.10"]})}),
        "site_time_zone_settings": wrap({"timeZone": marked({"identifier": "GMT"})}),
        "site_banner_settings": wrap({"banner": marked({"type": "Builtin"})}),
        "site_aaa_settings": wrap({
            "aaaNetwork": marked({
                "serverType": "ISE",
                "protocol": "RADIUS",
                "primaryServerIp": "192.0.2.20",
            }),
            "aaaClient": {},
        }),
        "site_telemetry_settings": wrap({
            "wiredDataCollection": marked({"enableWiredDataCollection": True}),
            "wirelessTelemetry": marked({"enableWirelessTelemetry": True}),
            "snmpTraps": marked({
                "useBuiltinTrapServer": True,
                "externalTrapServers": [],
            }),
            "syslogs": marked({
                "useBuiltinSyslogServer": True,
                "externalSyslogServers": [],
            }),
            "applicationVisibility": visibility,
        }),
        "site_image_distribution_settings": wrap({"imageDistribution": {}}),
        "site_device_credentials": wrap({
            "cliCredentialsId": marked({"credentialsId": "cred-cli"}),
            "snmpv3CredentialsId": marked({"credentialsId": "cred-snmp"}),
            "snmpv2cReadCredentialsId": None,
            "snmpv2cWriteCredentialsId": None,
            "httpReadCredentialsId": None,
            "httpWriteCredentialsId": None,
        }),
        "site_location_server_settings": wrap({"locationServer": {"enabled": True}}),
    }


LIVE_RELEASE_PAYLOAD = {
    "response": {
        "installedVersion": "2.3.7.10.10001.10",
        "corePackages": [],
        "displayName": "Catalyst Center",
        "displayVersion": "2.3.7.10",
        "modified": 1,
        "name": "Catalyst Center",
        "packages": [],
        "supportedDirectUpdates": [],
        "systemPackages": [],
        "systemVersion": "2.3.7.10",
        "tenantId": "tenant-example",
    },
    "version": "1.5.1",
}


class LiveSiteServer:
    """
    Simulated controller that lists sites with live paging and shapes.

    GET /sites is served first (settings audits prefer that path). GET /site
    uses the live pager. Building records are filled from the v2 building path.
    """

    def __init__(self, monkeypatch, release="2.3.7.9", v1_sites=None, design_sites=None):
        self.controller = controller_for(release)
        self.v1_sites = list(v1_sites if v1_sites is not None else SITES_V1)
        self.design_sites = list(design_sites if design_sites is not None else SITES_DESIGN)
        self.settings = {}
        self.overrides = {}
        self.calls = []
        self.page_calls = 0
        monkeypatch.setattr(requests, "get", self.get)

    def set_settings(self, site_id, inherited=None):
        self.settings[site_id] = live_settings_bodies(inherited=inherited)

    def get(self, url, headers=None, params=None, verify=True, timeout=None):
        path = urlparse(url).path
        params = dict(params or {})
        self.calls.append((path, params))
        if path == "/dna/intent/api/v1/site":
            self.page_calls += 1
            offset = int(params.get("offset", 1))
            limit = int(params.get("limit", 500))
            return Reply({"response": live_site_page(self.v1_sites, offset, limit)})
        if path == "/dna/intent/api/v1/sites":
            self.page_calls += 1
            offset = int(params.get("offset", 1))
            limit = int(params.get("limit", 500))
            return Reply({"response": live_sites_page(self.design_sites, offset, limit)})
        if path.startswith("/dna/intent/api/v2/buildings/"):
            site_id = path.rsplit("/", 1)[-1]
            if site_id == BUILDING_ID:
                return Reply({"response": dict(BUILDING_V2)})
            return Reply({"message": "not found"}, 404)
        parts = path.strip("/").split("/")
        if parts[:5] == ["dna", "intent", "api", "v1", "sites"] and len(parts) == 7:
            site_id, endpoint = parts[5], parts[6]
            operation = {
                "aaaSettings": "site_aaa_settings",
                "bannerSettings": "site_banner_settings",
                "dhcpSettings": "site_dhcp_settings",
                "dnsSettings": "site_dns_settings",
                "ntpSettings": "site_ntp_settings",
                "telemetrySettings": "site_telemetry_settings",
                "timeZoneSettings": "site_time_zone_settings",
                "imageDistributionSettings": "site_image_distribution_settings",
                "deviceCredentials": "site_device_credentials",
                "locationServerSettings": "site_location_server_settings",
            }.get(endpoint)
            override = self.overrides.get((site_id, operation))
            if override is not None:
                return override() if callable(override) else override
            body = self.settings.get(site_id, {}).get(operation)
            if body is None:
                return Reply({"response": {}, "version": "1.5.1"})
            return Reply(body)
        return Reply({"message": "not found"}, 404)

    def live_sites_empty_past_end(self):
        page = self.get(
            "https://lab.example.test/dna/intent/api/v1/sites",
            params={"offset": len(self.design_sites) + 1, "limit": 500},
        )
        return page.json()["response"] == []
