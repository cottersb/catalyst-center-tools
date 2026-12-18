"""
Cross-deployment audit (cct-settings-audit), against simulated controllers.

Each simulated deployment has its own site hierarchy and release. Only the
Global site's settings are compared; the bodies follow the same assumptions as
test_settings_audit and were not captured from a live controller.
"""

import itertools
import json
from urllib.parse import urlparse

import pytest
from openpyxl import load_workbook

import audit_rules
import catalyst_endpoints
import settings_audit
from audit_compare import run_compare
from audit_engine import ERROR, FAIL, NA, PASS, AuditError
from audit_report import compare_failure_rows, write_compare_workbook
from audit_helpers import RELEASES, SECRET, Reply, site_record, two_controllers

pytestmark = pytest.mark.usefixtures("no_sleep")



def compare(world_, baseline="controller_a", rules=audit_rules.DEFAULT_RULES, login=None, **kwargs):
    _add, controllers, _deployments = world_
    others = [c for name, c in controllers.items() if name != baseline]
    kwargs.setdefault("delay", 0)
    kwargs.setdefault("retries", 2)
    return run_compare(
        controllers[baseline], others, rules, login=login or (lambda c: "tok"),
        log=lambda *_: None, **kwargs,
    )


def cell(result, controller, key):
    return result.cells[(controller, key)]


# --- per release, including mixed releases ----------------------------------------------


@pytest.mark.parametrize("baseline_release,other_release", list(itertools.product(RELEASES, RELEASES)))
def test_compare_every_release_pair(world, baseline_release, other_release):
    add, *_ = world
    add("controller_a", baseline_release)
    add(
        "controller_b", other_release,
        ntp=("ntp2.example.com",), dns=(), wired=False,
        others=[("region_x", "area"), ("region_x/building_y", "building")],
    )
    result = compare(world)

    assert result.baseline["id"] == "controller_a"
    assert [s["id"] for s in result.sites] == ["controller_a", "controller_b"]
    assert {e.name: e.release for e in result.entries} == {
        "controller_a": f"{baseline_release} (override)",
        "controller_b": f"{other_release} (override)",
    }

    # Deployment specific values may differ.
    assert cell(result, "controller_b", "ntp.servers").status == PASS
    assert cell(result, "controller_b", "ntp.servers").value == "ntp2.example.com"
    assert cell(result, "controller_b", "banner").status == PASS
    # Unset is a failure, regardless of release.
    assert cell(result, "controller_b", "dns.servers").status == FAIL
    assert cell(result, "controller_b", "dns.servers").reason == "not set"
    # Fixed values must equal the baseline controller's.
    wired = cell(result, "controller_b", "telemetry.wired_data_collection")
    assert (wired.status, wired.value, wired.expected) == (FAIL, "false", "true")
    assert cell(result, "controller_b", "telemetry.wireless").status == PASS
    assert cell(result, "controller_a", "telemetry.wired_data_collection").reason == "baseline"
    assert cell(result, "controller_a", "ntp.servers").status == PASS

    assert {(c.site_id, c.key) for c in result.problems()} == {
        ("controller_b", "dns.servers"),
        ("controller_b", "telemetry.wired_data_collection"),
    }
    assert result.has_findings


@pytest.mark.parametrize("release", RELEASES)
def test_identical_controllers_pass(world, release):
    add, *_ = world
    add("controller_a", release)
    add("controller_b", release, ntp=("ntp5.example.com",))
    result = compare(world)
    assert result.problems() == []
    assert not result.has_findings
    assert result.counts()[PASS] == 2 * len(result.rules)


def test_only_the_global_site_is_read(world):
    add, _controllers, deployments = world
    add("controller_a", "3.1.6", others=[("alpha", "area"), ("alpha/one", "building")])
    add("controller_b", "3.2.3", others=[("beta", "area"), ("beta/two", "floor")])
    result = compare(world)
    for name, deployment in deployments.items():
        read = {c[0].split("/")[6] for c in deployment.settings_calls()}
        assert read == {f"gid-{name}"}
    assert result.problems() == []
    text = json.dumps([vars(c) for c in result.cells.values()])
    assert "alpha" not in text and "beta" not in text


def test_global_found_on_a_later_page(world, monkeypatch):
    add, *_ = world
    add("controller_a", "3.1.6", others=[("a1", "area"), ("a2", "area"), ("a3", "area")], global_last=True)
    add("controller_b", "3.1.6", others=[("b1", "area")], global_last=True)
    monkeypatch.setattr(catalyst_endpoints, "PAGE_LIMIT", 2)
    result = compare(world)
    assert result.problems() == []


# --- versions ----------------------------------------------------------------------


@pytest.mark.parametrize("baseline_release,other_release,served_other,served_base", [
    ("3.2.3", "3.1.6", False, True),
    ("3.1.6", "3.2.3", True, False),
    ("3.2.3", "3.2.3", True, True),
    ("2.3.7.9", "2.3.7.11", False, False),
])
def test_location_server_is_na_where_the_release_lacks_it(
    world, baseline_release, other_release, served_other, served_base
):
    add, *_ = world
    add("controller_a", baseline_release)
    add("controller_b", other_release)
    rules = audit_rules.apply_overrides({"location_server": "match"})
    result = compare(world, rules=rules)
    base = cell(result, "controller_a", "location_server")
    other = cell(result, "controller_b", "location_server")
    assert base.status == (PASS if served_base else NA)
    assert other.status == (PASS if served_other and served_base else NA)
    if served_other and not served_base:
        assert "baseline does not provide it" in other.reason
    assert not [c for c in result.problems() if c.key == "location_server"]


def test_field_absent_on_another_release_is_not_a_failure(world):
    add, _controllers, deployments = world
    add("controller_a", "2.3.7.9")
    add("controller_b", "3.1.6")
    body = deployments["controller_b"].settings["gid-controller_b"]["site_telemetry_settings"]
    del body["response"]["applicationVisibility"]
    dhcp = deployments["controller_b"].settings["gid-controller_b"]["site_dhcp_settings"]
    dhcp["response"] = {}
    result = compare(world)

    for key in ("telemetry.app_visibility_collector", "telemetry.app_visibility_wired"):
        assert cell(result, "controller_b", key).status == NA
        assert "field not in the response on release 3.1.6" in cell(result, "controller_b", key).reason
    assert cell(result, "controller_b", "dhcp.servers").status == NA
    assert cell(result, "controller_b", "telemetry.wireless").status == PASS
    assert result.problems() == []
    assert not result.has_findings


def test_field_absent_on_the_same_release_still_fails(world):
    add, _controllers, deployments = world
    add("controller_a", "3.1.6")
    add("controller_b", "3.1.6")
    deployments["controller_b"].settings["gid-controller_b"]["site_telemetry_settings"]["response"].pop(
        "applicationVisibility"
    )
    deployments["controller_b"].settings["gid-controller_b"]["site_dhcp_settings"]["response"] = {}
    result = compare(world)
    assert cell(result, "controller_b", "telemetry.app_visibility_collector").status == FAIL
    assert cell(result, "controller_b", "dhcp.servers").status == FAIL


def test_field_absent_on_the_baseline_release_is_na_for_a_match_rule(world):
    add, _controllers, deployments = world
    add("controller_a", "2.3.7.9")
    add("controller_b", "3.2.3")
    deployments["controller_a"].settings["gid-controller_a"]["site_telemetry_settings"]["response"].pop(
        "applicationVisibility"
    )
    result = compare(world)
    other = cell(result, "controller_b", "telemetry.app_visibility_collector")
    assert other.status == NA
    assert "baseline release 2.3.7.9" in other.reason
    assert cell(result, "controller_a", "telemetry.app_visibility_collector").status == PASS


def test_differing_value_across_releases_is_still_a_failure(world):
    add, *_ = world
    add("controller_a", "2.3.7.9")
    add("controller_b", "3.2.3", wireless=False)
    result = compare(world)
    assert cell(result, "controller_b", "telemetry.wireless").status == FAIL


def test_explicit_expected_value_replaces_the_baseline(world):
    add, *_ = world
    add("controller_a", "3.1.6", wired=False)
    add("controller_b", "3.1.6", wired=True)
    rules = audit_rules.apply_overrides({"telemetry.wired_data_collection": {"expected": True}})
    result = compare(world, rules=rules)
    assert cell(result, "controller_a", "telemetry.wired_data_collection").status == FAIL
    assert cell(result, "controller_b", "telemetry.wired_data_collection").status == PASS


def test_rules_can_be_switched_off(world):
    add, *_ = world
    add("controller_a", "3.1.6")
    add("controller_b", "3.1.6", wired=False)
    rules = audit_rules.apply_overrides({"telemetry.wired_data_collection": "ignore"})
    result = compare(world, rules=rules)
    assert ("controller_b", "telemetry.wired_data_collection") not in result.cells
    assert result.problems() == []


# --- partial failures -----------------------------------------------------------------


def test_login_failure_is_an_error_and_the_run_continues(world):
    add, *_ = world
    add("controller_a", "3.1.6")
    add("controller_b", "3.1.6")
    add("controller_c", "3.2.3", wired=False)

    def login(controller):
        if controller.name == "controller_b":
            raise Exception("login refused")
        return "tok"

    result = compare(world, login=login)
    assert cell(result, "controller_b", "ntp.servers").status == ERROR
    assert "login refused" in cell(result, "controller_b", "ntp.servers").reason
    assert cell(result, "controller_c", "telemetry.wired_data_collection").status == FAIL
    entries = {e.name: e for e in result.entries}
    assert entries["controller_b"].note.startswith("login failed")
    assert entries["controller_b"].release == ""
    assert result.has_findings


def test_baseline_login_failure_leaves_presence_checks_working(world):
    add, *_ = world
    add("controller_a", "3.1.6")
    add("controller_b", "3.1.6", ntp=())

    def login(controller):
        if controller.name == "controller_a":
            raise Exception("login refused")
        return "tok"

    result = compare(world, login=login)
    assert cell(result, "controller_a", "ntp.servers").status == ERROR
    assert cell(result, "controller_b", "ntp.servers").status == FAIL
    assert cell(result, "controller_b", "dns.servers").status == PASS
    match = cell(result, "controller_b", "telemetry.wireless")
    assert match.status == NA and match.reason.startswith("baseline does not provide it")


def test_failing_endpoint_is_one_error_cell(world):
    add, _controllers, deployments = world
    add("controller_a", "3.1.6")
    add("controller_b", "2.3.7.9")
    deployments["controller_b"].overrides[("gid-controller_b", "site_dns_settings")] = Reply(
        {"message": "boom"}, 500
    )
    result = compare(world)
    assert cell(result, "controller_b", "dns.servers").reason == "HTTP 500: boom"
    assert cell(result, "controller_b", "ntp.servers").status == PASS
    assert cell(result, "controller_b", "telemetry.wireless").status == PASS


_NCND00050 = {"message": "NCND00050: An Internal error occurred while processing the request"}


def test_telemetry_ncnd00050_is_na_not_error(world):
    """Direct NCND00050 on telemetry (any release) softens to N/A, not ERROR."""
    add, _controllers, deployments = world
    add("controller_a", "3.1.6")
    add("controller_b", "2.3.7.9")
    deployments["controller_b"].overrides[("gid-controller_b", "site_telemetry_settings")] = Reply(
        _NCND00050, 500
    )
    result = compare(world)
    wired = cell(result, "controller_b", "telemetry.wired_data_collection")
    assert wired.status == NA
    assert "NCND00050" in wired.reason
    assert cell(result, "controller_b", "ntp.servers").status == PASS
    assert not [c for c in result.problems() if c.key.startswith("telemetry.")]


def test_telemetry_ncnd00050_on_baseline_does_not_error_peers(world):
    """
    Baseline telemetry NCND00050 must not cascade ERROR to peers on other releases.

    Matches the report pattern: direct 500 on one controller, baseline-unavailable
    wording on a peer such as 3.2.3 when the baseline read failed.
    """
    add, _controllers, deployments = world
    add("controller_a", "2.3.7.9")
    add("controller_b", "3.2.3")
    add("controller_c", "3.1.6")
    deployments["controller_a"].overrides[("gid-controller_a", "site_telemetry_settings")] = Reply(
        _NCND00050, 500
    )
    result = compare(world)
    for name in ("controller_a", "controller_b", "controller_c"):
        cell_ = cell(result, name, "telemetry.wireless")
        assert cell_.status == NA, (name, cell_.status, cell_.reason)
        assert "NCND00050" in cell_.reason or "baseline does not provide it" in cell_.reason
    entries = {e.name: e for e in result.entries}
    assert "NCND00050" in entries["controller_a"].note
    assert cell(result, "controller_b", "ntp.servers").status == PASS
    assert cell(result, "controller_c", "banner").status == PASS
    assert not [c for c in result.problems() if c.key.startswith("telemetry.")]


def test_telemetry_ncnd00050_error_code_field_is_detected(world):
    """NCND00050 may arrive as errorCode with a separate message."""
    add, _controllers, deployments = world
    add("controller_a", "3.1.6")
    add("controller_b", "2.3.7.9")
    deployments["controller_b"].overrides[("gid-controller_b", "site_telemetry_settings")] = Reply(
        {
            "response": {
                "errorCode": "NCND00050",
                "message": "An Internal error occurred while processing the request",
            }
        },
        500,
    )
    result = compare(world)
    assert cell(result, "controller_b", "telemetry.wireless").status == NA
    assert "NCND00050" in cell(result, "controller_b", "telemetry.wireless").reason


def test_telemetry_ncnd00050_retries_without_inherited(world):
    """If `_inherited=true` triggers NCND00050, a later GET without it succeeds."""
    add, _controllers, deployments = world
    add("controller_a", "3.1.6")
    add("controller_b", "3.2.3")
    original = deployments["controller_b"].settings["gid-controller_b"]["site_telemetry_settings"]
    replies = [Reply(_NCND00050, 500)]

    def flaky():
        return replies.pop(0) if replies else Reply(original)

    deployments["controller_b"].overrides[("gid-controller_b", "site_telemetry_settings")] = flaky
    result = compare(world)
    assert cell(result, "controller_b", "telemetry.wireless").status == PASS
    assert result.problems() == []


def test_settings_prefer_sites_list_id_for_telemetry(world):
    """
    Network Settings docs take the site id from GET /sites. When /site and /sites
    disagree, settings (including telemetry) must use the /sites id.
    """
    add, _controllers, deployments = world
    add("controller_a", "2.3.7.9")
    add("controller_b", "2.3.7.9")
    dep = deployments["controller_b"]
    legacy_id = dep.global_id
    design_id = "design-gid-controller_b"
    dep.design_sites = [
        site_record(design_id, "Global", "Global", "area"),
    ]
    dep.set_settings(design_id)
    # Legacy /site id answers NCND00050 for telemetry; design id succeeds.
    dep.overrides[(legacy_id, "site_telemetry_settings")] = Reply(_NCND00050, 500)
    result = compare(world)
    assert cell(result, "controller_b", "telemetry.wireless").status == PASS
    assert any(
        f"/sites/{design_id}/telemetrySettings" in path
        for path, _params, _headers in dep.settings_calls(design_id)
    )
    assert result.problems() == []


def test_telemetry_retries_legacy_site_id_when_sites_id_fails(world):
    """
    If GET /sites Global id returns telemetry 500 but the legacy /site Global
    id succeeds, use the alternate id (observed shape disagreement on 2.3.7.x).
    """
    add, _controllers, deployments = world
    add("controller_a", "2.3.7.9")
    add("controller_b", "2.3.7.9")
    dep = deployments["controller_b"]
    legacy_id = dep.global_id
    design_id = "design-gid-controller_b"
    dep.design_sites = [
        site_record(design_id, "Global", "Global", "area"),
    ]
    # Design id has no working telemetry body; override it to 500.
    dep.set_settings(design_id)
    dep.overrides[(design_id, "site_telemetry_settings")] = Reply(_NCND00050, 500)
    # Legacy /site Global id still has the default telemetry settings.
    result = compare(world)
    assert cell(result, "controller_b", "telemetry.wireless").status == PASS
    assert any(
        f"/sites/{legacy_id}/telemetrySettings" in path
        for path, _params, _headers in dep.settings_calls(legacy_id)
    )
    assert result.problems() == []


def test_telemetry_bare_http_500_is_na_not_error(world):
    """HTTP 500 with an empty body still softens to N/A after retries."""
    add, _controllers, deployments = world
    add("controller_a", "3.1.6")
    add("controller_b", "2.3.7.9")
    deployments["controller_b"].overrides[("gid-controller_b", "site_telemetry_settings")] = Reply(
        None, 500
    )
    result = compare(world)
    wired = cell(result, "controller_b", "telemetry.wired_data_collection")
    assert wired.status == NA
    assert "NCND00050" in wired.reason or "telemetry settings unavailable" in wired.reason
    assert cell(result, "controller_b", "ntp.servers").status == PASS


def test_global_site_missing_is_an_error(world):
    add, _controllers, deployments = world
    add("controller_a", "3.1.6")
    add("controller_b", "3.1.6")
    deployments["controller_b"].sites = [
        site_record("x", "region_x", "Global/region_x", "area"),
    ]
    result = compare(world)
    assert cell(result, "controller_b", "ntp.servers").status == ERROR
    assert "Global site was not found" in cell(result, "controller_b", "ntp.servers").reason


def test_rate_limited_endpoint_is_retried(world, no_sleep):
    add, _controllers, deployments = world
    add("controller_a", "3.1.6")
    add("controller_b", "3.1.6")
    original = deployments["controller_b"].settings["gid-controller_b"]["site_ntp_settings"]
    replies = [Reply({}, 429, {"Retry-After": "4"})]
    deployments["controller_b"].overrides[("gid-controller_b", "site_ntp_settings")] = (
        lambda: replies.pop(0) if replies else Reply(original)
    )
    result = compare(world)
    assert cell(result, "controller_b", "ntp.servers").status == PASS
    assert result.retried == 1
    assert 4 in no_sleep


def test_site_list_failure_is_an_error_for_that_controller(world, monkeypatch):
    add, _controllers, deployments = world
    add("controller_a", "3.1.6")
    add("controller_b", "3.1.6")
    original = deployments["controller_b"].get

    def broken(url, **kwargs):
        # Settings audits prefer GET /sites; break both list paths.
        if urlparse(url).path in ("/dna/intent/api/v1/site", "/dna/intent/api/v1/sites"):
            return Reply({}, 500)
        return original(url, **kwargs)

    monkeypatch.setattr(deployments["controller_b"], "get", broken)
    result = compare(world)
    assert "could not list sites" in cell(result, "controller_b", "ntp.servers").reason
    assert cell(result, "controller_a", "ntp.servers").status == PASS


def test_compare_needs_another_controller_and_a_rule(world):
    add, controllers, _ = world
    add("controller_a", "3.1.6")
    with pytest.raises(AuditError, match="at least one controller"):
        run_compare(controllers["controller_a"], [], audit_rules.DEFAULT_RULES, login=lambda c: "t")
    add("controller_b", "3.1.6")
    rules = audit_rules.apply_overrides({r.key: "ignore" for r in audit_rules.DEFAULT_RULES})
    with pytest.raises(AuditError, match="nothing to audit"):
        compare(world, rules=rules)


# --- report ----------------------------------------------------------------------


def test_workbook_layout(world, tmp_path):
    add, *_ = world
    add("controller_a", "2.3.7.9")
    add("controller_b", "3.2.3", ntp=(), wired=False)
    result = compare(world)
    path = tmp_path / "compare.xlsx"
    assert write_compare_workbook(result, path) is True

    book = load_workbook(path)
    assert book.sheetnames == ["Summary", "Matrix", "Values", "Failures", "Rules"]

    matrix = list(book["Matrix"].iter_rows(values_only=True))
    assert matrix[0] == ("Setting", "Rule", "controller_a (baseline)", "controller_b")
    rows = {r[0]: r for r in matrix[1:]}
    assert len(rows) == len(result.rules)
    assert rows["NTP: NTP servers"][2:] == (PASS, FAIL)
    assert rows["Telemetry: Wired data collection enabled"][1:] == ("match", PASS, FAIL)
    assert rows["Banner: Login banner"][2:] == (PASS, PASS)

    failures = list(book["Failures"].iter_rows(values_only=True))
    assert failures[0][:2] == ("Setting", "Controller")
    assert failures[0][6:] == ("Found", "Expected")
    found = {(r[0], r[1]): r for r in failures[1:]}
    wired = found[("Telemetry: Wired data collection enabled", "controller_b")]
    assert wired[2:4] == (FAIL, "3.2.3 (override)")
    assert wired[6:] == ("false", "true")
    assert found[("NTP: NTP servers", "controller_b")][5] == "not set"
    assert len(compare_failure_rows(result)) == 2

    summary = {}
    for row in book["Summary"].iter_rows(values_only=True):
        if row[0] == "Controller":
            break
        if row[0]:
            summary[row[0]] = row[1]
    assert summary["Baseline controller"] == "controller_a"
    assert summary["FAIL"] == 2
    cells = [r for r in book["Summary"].iter_rows(values_only=True)]
    table = {r[0]: r for r in cells if r[0] in ("controller_a", "controller_b")}
    assert table["controller_a"][1:3] == ("baseline", "2.3.7.9 (override)")
    assert table["controller_b"][1:3] == ("compared", "3.2.3 (override)")

    values = {r[0]: r for r in book["Values"].iter_rows(values_only=True)}
    assert values["NTP: NTP servers"][1] == "ntp1.example.com"
    everything = " ".join(
        str(c) for sheet in book for row in sheet.iter_rows(values_only=True) for c in row
    )
    assert SECRET not in everything


def test_workbook_notes_na_and_errors(world, tmp_path):
    add, _controllers, deployments = world
    add("controller_a", "3.1.6")
    add("controller_b", "2.3.7.11")
    deployments["controller_b"].overrides[("gid-controller_b", "site_ntp_settings")] = Reply({}, 503)
    result = compare(world, retries=0)
    path = tmp_path / "x.xlsx"
    write_compare_workbook(result, path)
    book = load_workbook(path)
    failures = list(book["Failures"].iter_rows(values_only=True))
    assert any(r[2] == ERROR and r[5] == "HTTP 503" for r in failures[1:])


# --- CLI -------------------------------------------------------------------------





def test_cli_compare_exit_status_and_output(compare_cli, tmp_path, capsys):
    add, _c, _d, run = compare_cli
    two_controllers(add)
    code = run(["--baseline-controller", "controller_a", "--all",
                "--delay", "0", "-o", "xdeploy"])
    out = capsys.readouterr().out
    assert code == 0
    assert "Baseline controller controller_a; controllers compared: 2" in out
    assert "controller_b (compared): release 3.2.3 (override)" in out
    assert "FAIL 1" in out
    assert "controller_b: telemetry.wired_data_collection: differs from baseline: found false, expected true" in out
    assert (tmp_path / "xdeploy.xlsx").is_file()


def test_cli_compare_clean_exits_zero(compare_cli, capsys):
    add, _c, _d, run = compare_cli
    add("controller_a", "2.3.7.9")
    add("controller_b", "2.3.7.11", ntp=("ntp7.example.com",))
    code = run(["--baseline-controller", "controller_a",
                "--controller", "controller_b", "--delay", "0"])
    assert code == 0
    assert "FAIL 0" in capsys.readouterr().out


def test_cli_baseline_is_always_included_and_subset_selectable(compare_cli, capsys):
    add, _c, deployments, run = compare_cli
    add("controller_a", "3.1.6")
    add("controller_b", "3.1.6")
    add("controller_c", "3.1.6", wired=False)
    code = run(["--baseline-controller", "controller_a",
                "--controller", "controller_b", "--delay", "0"])
    assert code == 0
    assert deployments["controller_c"].calls == []
    assert deployments["controller_a"].global_calls()


def test_cli_baseline_from_config(compare_cli, tmp_path, capsys):
    add, _c, _d, run = compare_cli
    two_controllers(add)
    (tmp_path / "audit.json").write_text(json.dumps({
        "baseline_controller": "controller_a",
        "rules": {"telemetry.wired_data_collection": "ignore"},
        "delay": 0,
    }))
    assert run(["--all", "--config", "audit.json"]) == 0


@pytest.mark.parametrize("argv,message", [
    (["--all"], "--baseline-controller NAME is required"),
    ([], "--baseline-controller NAME is required"),
    (["--baseline-controller", "nope", "--all"], "is not configured"),
    (["--baseline-controller", "controller_a", "--all", "--site", "Global/x"],
     "belong to the site audit"),
    (["--baseline-controller", "controller_a", "--all", "--baseline", "x"],
     "belong to the site audit"),
    (["--baseline-controller", "controller_a", "--all", "--type", "building"],
     "belong to the site audit"),
    (["--per-site", "--baseline-controller", "controller_a", "--all"],
     "belong to the site audit"),
    (["--per-site", "--all"], "belong to the site audit"),
    (["--baseline-controller", "controller_a", "--controller", "nope"], "Unknown controller"),
    (["--baseline-controller", "controller_a"], "Multiple controllers are configured"),
    (["--baseline-controller", "controller_a", "--controller", "controller_a"],
     "at least one controller besides the baseline"),
])
def test_cli_usage_errors_exit_1_without_login(compare_cli, capsys, argv, message):
    add, _c, deployments, run = compare_cli
    two_controllers(add)
    logins = []
    assert run(argv, tokens=lambda c: logins.append(c)) == 1
    err = capsys.readouterr().err
    assert message in err
    assert err.startswith("usage:")
    assert "Error:" in err
    assert logins == []
    assert all(d.calls == [] for d in deployments.values())


def test_the_retired_compare_flag_is_rejected(compare_cli, capsys):
    add, _c, _d, run = compare_cli
    two_controllers(add)
    with pytest.raises(SystemExit) as exc:
        run(["--compare-controllers", "--baseline-controller", "controller_a", "--all"])
    assert exc.value.code == 2
    assert "unrecognized arguments: --compare-controllers" in capsys.readouterr().err


def test_cli_missing_baseline_lists_the_configured_controllers(compare_cli, capsys):
    add, _c, _d, run = compare_cli
    two_controllers(add)
    run(["--all"])
    err = capsys.readouterr().err
    assert "--baseline-controller" in err and "cct-site-audit" in err


def test_cli_login_failure_on_one_controller_still_writes_report(compare_cli, tmp_path, capsys):
    add, _c, _d, run = compare_cli
    add("controller_a", "3.1.6")
    add("controller_b", "3.1.6")
    add("controller_c", "3.1.6")

    def tokens(controller):
        if controller.name == "controller_c":
            raise Exception("login refused")
        return "tok"

    code = run(["--baseline-controller", "controller_a", "--all",
                "--delay", "0", "-o", "partial"], tokens=tokens)
    out = capsys.readouterr().out
    assert code == 0
    assert "Audit complete: 17 errors reported" in out
    assert "controller_c (compared): release unknown - login failed: login refused" in out
    assert (tmp_path / "partial.xlsx").is_file()


def test_cli_site_audit_mode_is_unchanged(compare_cli, capsys):
    add, _c, _d, run = compare_cli
    two_controllers(add)
    code = run(["--list-settings"])
    assert code == 0
    assert "ntp.servers" in capsys.readouterr().out


def test_help_mentions_the_mode(capsys):
    with pytest.raises(SystemExit):
        settings_audit.main(["--help"])
    out = capsys.readouterr().out
    assert "--compare-controllers" not in out and "--baseline-controller" in out
