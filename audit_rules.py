"""
Rules for the cross-site settings audit: what is checked and how.

Every setting the audit reads is one Rule with a mode:

  presence  the value is site specific (servers, banner text, time zone ...).
            Different values per site are expected. The check only requires the
            setting to be set; a setting inherited from a parent site counts as
            set. Values are shown in the report for information.
  match     the setting has no site specific value (an on/off switch or a fixed
            choice). It must equal the baseline site's value, or the "expected"
            value when the rule names one.
  ignore    not read and not reported. Use it to switch a rule off.

DEFAULT_RULES is the one place that classifies the settings. Change a mode, an
expected value, or the response paths without editing code by passing a JSON
file with --config (see audit.example.json and the README):

  {"rules": {"ntp.servers": "match",
             "telemetry.wireless": {"mode": "match", "expected": true},
             "banner": "ignore"}}

Paths are dotted names inside the settings response, tried in order; the first
non-empty one is the value. They follow the Intent API response bodies and were
not captured from a controller, so a path that does not fit a release can be
corrected here or in the config file.
"""

import json
from dataclasses import dataclass, replace
from pathlib import Path

MODES = ("presence", "match", "ignore")

_UNSET = object()


@dataclass(frozen=True)
class Rule:
    key: str
    category: str
    label: str
    operation: str
    paths: tuple
    mode: str = "presence"
    pick: tuple = None
    expected: object = _UNSET

    @property
    def has_expected(self):
        return self.expected is not _UNSET

    @property
    def active(self):
        return self.mode != "ignore"


def _rule(key, category, label, operation, paths, mode="presence", pick=None):
    return Rule(
        key=key,
        category=category,
        label=label,
        operation=operation,
        paths=tuple(paths),
        mode=mode,
        pick=tuple(pick) if pick else None,
    )


_AAA_PICK = ("serverType", "protocol", "server", "pan", "primaryServerIp", "secondaryServerIp")
_CREDENTIAL_PICK = ("credentialsId",)

DEFAULT_RULES = (
    # Site specific: required to be set, values may differ.
    _rule("aaa.network", "AAA", "AAA server (network devices)", "site_aaa_settings",
          ["aaaNetwork"], pick=_AAA_PICK),
    _rule("aaa.client", "AAA", "AAA server (clients and endpoints)", "site_aaa_settings",
          ["aaaClient"], pick=_AAA_PICK),
    _rule("banner", "Banner", "Login banner", "site_banner_settings",
          ["banner"], pick=("type", "message")),
    _rule("dhcp.servers", "DHCP", "DHCP servers", "site_dhcp_settings",
          ["dhcp.servers"]),
    _rule("dns.domain_name", "DNS", "DNS domain name", "site_dns_settings",
          ["dns.domainName"]),
    _rule("dns.servers", "DNS", "DNS servers", "site_dns_settings",
          ["dns.dnsServers", "dns.servers"]),
    _rule("ntp.servers", "NTP", "NTP servers", "site_ntp_settings",
          ["ntp.servers"]),
    _rule("time_zone", "Time zone", "Time zone", "site_time_zone_settings",
          ["timeZone.identifier"]),
    _rule("image_distribution.servers", "Image distribution", "Image distribution servers",
          "site_image_distribution_settings", ["imageDistribution.servers"]),
    _rule("device_credentials.cli", "Device credentials", "CLI credentials",
          "site_device_credentials", ["cliCredentialsId"], pick=_CREDENTIAL_PICK),
    _rule("device_credentials.snmp", "Device credentials", "SNMP credentials (v3 or v2c read)",
          "site_device_credentials", ["snmpv3CredentialsId", "snmpv2cReadCredentialsId"],
          pick=_CREDENTIAL_PICK),
    _rule("device_credentials.http_read", "Device credentials", "HTTP(S) read credentials",
          "site_device_credentials", ["httpReadCredentialsId"], mode="ignore",
          pick=_CREDENTIAL_PICK),
    _rule("device_credentials.http_write", "Device credentials", "HTTP(S) write credentials",
          "site_device_credentials", ["httpWriteCredentialsId"], mode="ignore",
          pick=_CREDENTIAL_PICK),
    # No site specific value: must equal the baseline.
    _rule("telemetry.wired_data_collection", "Telemetry", "Wired data collection enabled",
          "site_telemetry_settings", ["wiredDataCollection.enableWiredDataCollection"],
          mode="match"),
    _rule("telemetry.wireless", "Telemetry", "Wireless telemetry enabled",
          "site_telemetry_settings", ["wirelessTelemetry.enableWirelessTelemetry"],
          mode="match"),
    _rule("telemetry.snmp_traps_builtin", "Telemetry", "SNMP traps use the built-in server",
          "site_telemetry_settings", ["snmpTraps.useBuiltinTrapServer"], mode="match"),
    _rule("telemetry.syslog_builtin", "Telemetry", "Syslog uses the built-in server",
          "site_telemetry_settings", ["syslogs.useBuiltinSyslogServer"], mode="match"),
    _rule("telemetry.app_visibility_collector", "Telemetry", "Application visibility collector",
          "site_telemetry_settings", ["applicationVisibility.collector.collectorType"],
          mode="match"),
    _rule("telemetry.app_visibility_wired", "Telemetry",
          "Application visibility on wired access devices",
          "site_telemetry_settings", ["applicationVisibility.enableOnWiredAccessDevices"],
          mode="match"),
    # Served by 3.2 and later only; off unless asked for.
    _rule("location_server", "Location server", "Location server settings",
          "site_location_server_settings", ["*"], mode="ignore"),
)

_BY_KEY = {rule.key: rule for rule in DEFAULT_RULES}


def library_notice(filename):
    """Message for a library module run as a script."""
    return (
        f"{filename} is a library module and does nothing when run directly.\n"
        "Run the audit with:\n"
        "  cct-settings-audit --baseline-controller NAME --all     (compare controllers)\n"
        "  cct-settings-audit --templates ...                      (also compare CLI templates)\n"
        "  cct-site-audit --baseline SITE                          (audit the sites of one controller)\n"
        "or, from a checkout, python settings_audit.py --help / python site_audit.py --help"
    )


class RulesError(ValueError):
    """The rules config is not valid."""


def rule_keys():
    return [rule.key for rule in DEFAULT_RULES]


def apply_overrides(overrides, rules=DEFAULT_RULES):
    """
    Rules with the changes from a config "rules" object applied.

    Each entry is a mode string, or an object with any of mode, expected, paths.
    Giving "expected" without a mode makes the rule a match rule.
    """
    if overrides is None:
        return tuple(rules)
    if not isinstance(overrides, dict):
        raise RulesError('"rules" must be an object of setting name to rule')
    known = {rule.key for rule in rules}
    unknown = sorted(set(overrides) - known)
    if unknown:
        raise RulesError(
            f"unknown setting(s) in rules: {', '.join(unknown)}. Known: {', '.join(sorted(known))}"
        )

    result = []
    for rule in rules:
        change = overrides.get(rule.key)
        if change is None:
            result.append(rule)
            continue
        if isinstance(change, str):
            change = {"mode": change}
        if not isinstance(change, dict):
            raise RulesError(f"rule {rule.key!r} must be a mode name or an object")
        extra = sorted(set(change) - {"mode", "expected", "paths"})
        if extra:
            raise RulesError(f"rule {rule.key!r} has unknown field(s): {', '.join(extra)}")
        mode = change.get("mode")
        if mode is None and "expected" in change:
            mode = "match"
        mode = mode or rule.mode
        if mode not in MODES:
            raise RulesError(f"rule {rule.key!r}: mode must be one of {', '.join(MODES)}")
        updated = replace(rule, mode=mode)
        if "expected" in change:
            if mode != "match":
                raise RulesError(f"rule {rule.key!r}: expected only applies to mode match")
            updated = replace(updated, expected=change["expected"])
        if "paths" in change:
            paths = change["paths"]
            if (
                not isinstance(paths, list)
                or not paths
                or not all(isinstance(p, str) and p for p in paths)
            ):
                raise RulesError(f"rule {rule.key!r}: paths must be a non-empty list of names")
            updated = replace(updated, paths=tuple(paths))
        result.append(updated)
    return tuple(result)


def load_config(path):
    """Parse an audit config file (JSON object). Raises RulesError."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise RulesError(f"cannot read config {path}: {exc.strerror or exc}") from None
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise RulesError(f"config {path} is not valid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise RulesError(f"config {path} must be a JSON object")
    allowed = {"baseline", "baseline_controller", "sites", "types", "rules", "controllers", "delay", "retries",
               "template_projects", "template_naming"}
    extra = sorted(set(data) - allowed)
    if extra:
        raise RulesError(f"config has unknown key(s): {', '.join(extra)}")
    return data


def describe_rules(rules):
    """Rows of (key, category, label, mode, expected, paths) for display."""
    rows = []
    for rule in rules:
        expected = ""
        if rule.mode == "match":
            expected = json.dumps(rule.expected) if rule.has_expected else "baseline"
        rows.append((rule.key, rule.category, rule.label, rule.mode, expected,
                     ", ".join(rule.paths)))
    return rows


if __name__ == "__main__":
    raise SystemExit(library_notice("audit_rules.py"))
