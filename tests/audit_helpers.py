"""
Shared simulated controllers for the audit tests.

Response bodies are written from the published API descriptions; none were
captured from a live controller. Names, addresses and codes are placeholders.
"""

import copy
import json
import re
from urllib.parse import urlparse

import pytest
import requests

import audit_engine
import config
import settings_audit
from config import Controller

# API milestones (path-checked) plus one identical 2.3.7.x patch to prove
# min-version inheritance. Do not add every patch here.
RELEASES = ["2.3.7.9", "2.3.7.11", "3.1.6", "3.2.3"]
MILESTONES = ["2.3.7.9", "3.1.6", "3.2.3"]
SECRET = "placeholder-secret-value"

ENDPOINTS = {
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
}


def controller_for(release, name="lab"):
    return Controller(name, f"{name}.example.test", 443, "Basic x", False, api_version=release)


class Reply:
    def __init__(self, body=None, status=200, headers=None):
        self._body = body
        self.status_code = status
        self.text = json.dumps(body) if body is not None else ""
        self.headers = headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body

    def raise_for_status(self):
        if not 200 <= self.status_code < 300:
            raise requests.exceptions.HTTPError(f"Status {self.status_code}")


def site_record(site_id, name, hierarchy, kind):
    return {
        "id": site_id,
        "name": name,
        "siteNameHierarchy": hierarchy,
        "additionalInfo": [{"nameSpace": "Location", "attributes": {"type": kind}}],
    }


SITES = [
    site_record("id-global", "Global", "Global", "area"),
    site_record("id-a", "site_a", "Global/site_a", "area"),
    site_record("id-b", "site_b", "Global/site_a/site_b", "building"),
    site_record("id-c", "site_c", "Global/site_c", "building"),
    site_record("id-f", "floor_1", "Global/site_a/site_b/floor_1", "floor"),
]


def section(body, inherited=None):
    if inherited:
        body = dict(body, inheritedSiteId=inherited[0], inheritedSiteName=inherited[1])
    return body


def settings_for(
    ntp=("ntp1.example.com",),
    dns=("198.51.100.1",),
    dhcp=("192.0.2.10",),
    tz="GMT",
    banner="Authorized use only",
    wired=True,
    wireless=True,
    inherited=None,
    cli="cred-1",
):
    """Response bodies per operation for one site's effective settings."""
    def wrap(inner):
        return {"response": inner}

    return {
        "site_ntp_settings": wrap({"ntp": section({"servers": list(ntp)}, inherited)}),
        "site_dns_settings": wrap({
            "dns": section({"domainName": "example.com", "dnsServers": list(dns)}, inherited)
        }),
        "site_dhcp_settings": wrap({"dhcp": section({"servers": list(dhcp)}, inherited)}),
        "site_time_zone_settings": wrap({"timeZone": section({"identifier": tz}, inherited)}),
        "site_banner_settings": wrap({
            "banner": section({"type": "Custom", "message": banner}, inherited)
        }),
        "site_aaa_settings": wrap({
            "aaaNetwork": section({
                "serverType": "AAA",
                "protocol": "RADIUS",
                "primaryServerIp": "192.0.2.20",
                "sharedSecret": SECRET,
            }, inherited),
            "aaaClient": section({
                "serverType": "AAA",
                "protocol": "RADIUS",
                "primaryServerIp": "192.0.2.21",
                "sharedSecret": SECRET,
            }, inherited),
        }),
        "site_telemetry_settings": wrap({
            "wiredDataCollection": section({"enableWiredDataCollection": wired}, inherited),
            "wirelessTelemetry": section({"enableWirelessTelemetry": wireless}, inherited),
            "snmpTraps": section({"useBuiltinTrapServer": True}, inherited),
            "syslogs": section({"useBuiltinSyslogServer": True}, inherited),
            "applicationVisibility": {
                "collector": {"collectorType": "Builtin"},
                "enableOnWiredAccessDevices": False,
            },
        }),
        "site_image_distribution_settings": wrap({
            "imageDistribution": section({"servers": ["192.0.2.30"]}, inherited)
        }),
        "site_device_credentials": wrap({
            "cliCredentialsId": section({"credentialsId": cli}, inherited),
            "snmpv3CredentialsId": section({"credentialsId": "cred-snmp"}, inherited),
        }),
        "site_location_server_settings": wrap({"locationServer": {"enabled": True}}),
    }


class Fleet:
    """
    A simulated controller: the site list plus per-site settings endpoints.

    served(release) decides which settings paths exist; the rest answer 404.
    """

    def __init__(self, monkeypatch, release, sites=None):
        self.release = release
        self.sites = copy.deepcopy(sites or SITES)
        self.settings = {}
        self.overrides = {}
        self.calls = []
        self.logins = 0
        monkeypatch.setattr(requests, "get", self.get)

    def set_settings(self, site_id, **kwargs):
        self.settings[site_id] = settings_for(**kwargs)

    def served(self, operation):
        if operation == "site_location_server_settings":
            return self.release == "3.2.3"
        return True

    def get(self, url, headers=None, params=None, verify=True, timeout=None):
        path = urlparse(url).path
        self.calls.append((path, dict(params or {}), dict(headers or {})))
        if path in ("/dna/intent/api/v1/site", "/dna/intent/api/v1/sites"):
            records = getattr(self, "design_sites", None) if path.endswith("/sites") else None
            records = records if records is not None else self.sites
            offset = int((params or {}).get("offset", 1))
            limit = int((params or {}).get("limit", 500))
            page = records[offset - 1: offset - 1 + limit]
            return Reply({"response": page})
        match = re.fullmatch(r"/dna/intent/api/v1/sites/([^/]+)/(\w+)", path)
        if not match:
            return Reply({"message": "not found"}, 404)
        site_id, endpoint = match.groups()
        operation = ENDPOINTS.get(endpoint)
        if operation is None or not self.served(operation):
            return Reply({"message": "not found"}, 404)
        override = self.overrides.get((site_id, operation))
        if override is not None:
            if isinstance(override, Exception):
                raise override
            if callable(override):
                return override()
            return override
        body = self.settings.get(site_id, {}).get(operation)
        if body is None:
            return Reply({"response": {}})
        return Reply(body)

    def settings_calls(self, site_id=None):
        return [
            c for c in self.calls
            if "/sites/" in c[0] and (site_id is None or f"/sites/{site_id}/" in c[0])
        ]


class _NoPatch:
    def setattr(self, *args, **kwargs):
        pass


class Deployment(Fleet):
    """One simulated controller with its own site hierarchy and Global id."""

    def __init__(self, release, global_id, others=(), global_last=False, **settings):
        records = [site_record(global_id, "Global", "Global", "area")]
        for index, (name, kind) in enumerate(others):
            parent = "Global"
            records.append(site_record(f"{global_id}-s{index}", name.rsplit("/", 1)[-1],
                                       f"{parent}/{name}", kind))
        if global_last:
            records.reverse()
        super().__init__(_NoPatch(), release, sites=records)
        self.global_id = global_id
        self.set_settings(global_id, **settings)
        for index in range(len(others)):
            self.set_settings(f"{global_id}-s{index}", ntp=("ntp9.example.com",), wired=False)

    def global_calls(self):
        return [c[0] for c in self.settings_calls(self.global_id)]


PROJECT = "Project_A"
V2_PROJECTS = "/dna/intent/api/v2/template-programmer/project"
V1_PROJECTS = "/dna/intent/api/v1/template-programmer/project"
V2_TEMPLATES = "/dna/intent/api/v2/template-programmer/template"
V1_TEMPLATES = "/dna/intent/api/v1/template-programmer/template"
DETAILS = "/dna/intent/api/v1/template-programmer/template/"


def body(code, extra=""):
    return f"hostname {code}-sw1\r\nvlan $vlan   \r\n{extra}"


class TemplateServer:
    """One simulated controller with a Template Programmer project."""

    def __init__(self, release, code, project=PROJECT, serve_v2=True, omit=(), other_projects=(),
                 uncommitted=(), template_api=True):
        self.release, self.code, self.serve_v2 = release, code, serve_v2
        self.template_api = template_api
        self.omit = set(omit)
        self.uncommitted = set(uncommitted)
        self.projects = [{"id": f"p-{code}", "name": project}]
        for index, name in enumerate(other_projects):
            self.projects.append({"id": f"p{index}-{code}", "name": name})
        self.templates = {}
        self.fail_ids = set()
        self.flaky = {}
        self.calls = []

    def add(self, name, text=None, params=(("vlan", "10"),), project_index=0, **fields):
        template_id = f"t{len(self.templates)}-{self.code}"
        project = self.projects[project_index]
        detail = {
            "id": template_id,
            "name": name,
            "projectName": project["name"],
            "projectId": project["id"],
            "language": "VELOCITY",
            "softwareType": "IOS-XE",
            "softwareVariant": "XE",
            "softwareVersion": "17.9",
            "deviceTypes": [{"productFamily": "Switches and Hubs", "productSeries": "Cat 9300"}],
            "templateContent": text if text is not None else body(self.code),
            "templateParams": [{"parameterName": n, "defaultValue": v} for n, v in params],
            "composite": False,
            "version": "3",
        }
        detail.update(fields)
        self.templates[template_id] = detail
        return template_id

    def _summary(self, detail, v2):
        committed = detail["id"] not in self.uncommitted
        versions = [{"id": "v1", "version": "1"}] if committed else []
        out = {
            "name": detail["name"], "projectName": detail["projectName"],
            "projectId": detail["projectId"], "composite": detail["composite"],
            "versionsInfo": versions,
        }
        out["id" if v2 else "templateId"] = detail["id"]
        return out

    @staticmethod
    def _page(items, params):
        if "offset" not in params:
            return items
        start = int(params["offset"]) - 1
        return items[start:start + int(params["limit"])]

    def get(self, url, headers=None, params=None, verify=True, timeout=None):
        assert headers["X-Auth-Token"], "requests carry the token"
        path = urlparse(url).path
        params = dict(params or {})
        self.calls.append((path, params))
        if path in self.flaky and self.flaky[path] > 0:
            self.flaky[path] -= 1
            return Reply({"message": "slow down"}, 429, {"Retry-After": "1"})
        v2_path = path in (V2_PROJECTS, V2_TEMPLATES)
        if v2_path and not self.serve_v2:
            return Reply(None, 404)
        if path == V2_PROJECTS:
            return Reply({"response": self._page(self.projects, params), "version": "1.0"})
        if path == V1_PROJECTS:
            return Reply(self.projects)
        if path in (V2_TEMPLATES, V1_TEMPLATES):
            if not self.template_api:
                return Reply(None, 404)
            items = [t for t in self.templates.values() if t["projectId"] == params.get("projectId")]
            rows = [self._summary(t, path == V2_TEMPLATES) for t in items]
            if path == V2_TEMPLATES:
                return Reply({"response": self._page(rows, params)})
            return Reply(rows)
        if path.startswith(DETAILS):
            template_id = path[len(DETAILS):]
            if template_id in self.fail_ids:
                return Reply({"message": "boom"}, 500)
            if template_id not in self.templates:
                return Reply(None, 404)
            detail = {k: v for k, v in self.templates[template_id].items() if k not in self.omit}
            return Reply(detail)
        return Reply(None, 404)


@pytest.fixture
def no_sleep(monkeypatch):
    """Skip retry and pacing waits; the value is the list of seconds that were asked for."""
    sleeps = []
    monkeypatch.setattr(audit_engine.time, "sleep", lambda s: sleeps.append(s))
    return sleeps


@pytest.fixture
def world(monkeypatch):
    """Register deployments by controller name; returns (controllers, deployments)."""
    controllers = {}
    deployments = {}

    def add(name, release, **kwargs):
        controllers[name] = controller_for(release, name=name)
        deployments[name] = Deployment(release, f"gid-{name}", **kwargs)
        return controllers[name]

    def route(url, **kwargs):
        host = urlparse(url).hostname.split(".")[0]
        return deployments[host].get(url, **kwargs)

    monkeypatch.setattr(requests, "get", route)
    return add, controllers, deployments


@pytest.fixture
def compare_cli(monkeypatch, world, tmp_path):
    add, controllers, deployments = world

    def run(argv, tokens=None, configured=None):
        listed = configured if configured is not None else list(controllers.values())
        monkeypatch.setattr(config, "load_controllers", lambda path=None: listed)
        monkeypatch.setattr(settings_audit, "get_token", tokens or (lambda c: "tok"))
        monkeypatch.chdir(tmp_path)
        return settings_audit.main(argv)

    return add, controllers, deployments, run


def two_controllers(add):
    add("controller_a", "3.1.6")
    add("controller_b", "3.2.3", wired=False, others=[("region_x", "area")])


TOKEN = "TOKEN-VALUE-0123456789"


class FederationWorld:
    def __init__(self, monkeypatch, tmp_path):
        self.monkeypatch, self.tmp_path = monkeypatch, tmp_path
        self.servers, self.deployments, self.blocks = {}, {}, []
        monkeypatch.setenv("CATALYST_CONTROLLERS_FILE", str(tmp_path / "controllers.env"))
        monkeypatch.setattr(settings_audit, "get_token", lambda controller: TOKEN)
        monkeypatch.setattr(requests, "get", self._route)

    def add(self, code, release="3.1.6", project=PROJECT, env_project=True, **kwargs):
        lines = [
            f"NAME={code}", f"CATALYST_IP={code.lower()}.example.test", "CATALYST_USERNAME=admin",
            "CATALYST_PASSWORD=change-me", f"CATALYST_API_VERSION={release}",
        ]
        if env_project:
            lines.append(f"TEMPLATE_PROJECT={project}")
        self.blocks.append("\n".join(lines))
        self.servers[code] = TemplateServer(release, code, project=project, **kwargs)
        self.deployments[code] = Deployment(release, f"gid-{code}")
        (self.tmp_path / "controllers.env").write_text("\n\n".join(self.blocks) + "\n", encoding="utf-8")
        return self.servers[code]

    def _route(self, url, **kwargs):
        code = urlparse(url).hostname.split(".")[0].upper()
        if "/template-programmer/" in url:
            return self.servers[code].get(url, **kwargs)
        return self.deployments[code].get(url, **kwargs)

    def out(self, name="report"):
        return str(self.tmp_path / name)
