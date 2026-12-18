"""
CLI template audit against simulated controllers.

The simulated controllers serve the Template Programmer paths that each tested
release documents. Response bodies follow the published API descriptions; none
were captured from a live controller. Site codes and names are placeholders.
"""

import itertools
import json
from urllib.parse import urlparse

import pytest
import requests
from openpyxl import load_workbook

import audit_template_engine as engine
import audit_template_report as report
import audit_template_rules as rules
import catalyst_endpoints
import catalyst_shapes
from audit_engine import AuditError
from audit_template_engine import DIFFERS, ERROR, EXTRA, LOW, MISSING, NA, PRESENT, SAME, run_template_audit
from audit_helpers import (
    DETAILS,
    PROJECT,
    RELEASES,
    V1_PROJECTS,
    V1_TEMPLATES,
    V2_PROJECTS,
    V2_TEMPLATES,
    TemplateServer,
    body,
    controller_for,
)

pytestmark = pytest.mark.usefixtures("no_sleep")



@pytest.fixture
def template_world(monkeypatch):
    """add(code, release, **kwargs) registers a simulated controller by its site code."""
    controllers, servers = {}, {}

    def add(code, release="3.1.6", **kwargs):
        controllers[code] = controller_for(release, name=code)
        servers[code] = TemplateServer(release, code, **kwargs)
        return servers[code]

    def route(url, **kwargs):
        return servers[urlparse(url).hostname.split(".")[0].upper()].get(url, **kwargs)

    monkeypatch.setattr(requests, "get", route)
    add.controllers, add.servers = controllers, servers
    return add


def audit(template_world, baseline="ABCD", projects=None, naming=rules.DEFAULT_NAMING_RULES, login=None, **kwargs):
    controllers = template_world.controllers
    others = [c for name, c in controllers.items() if name != baseline]
    projects = projects or {name: [PROJECT] for name in controllers}
    kwargs.setdefault("delay", 0)
    kwargs.setdefault("retries", 2)
    return run_template_audit(
        controllers[baseline], others, projects, naming,
        login=login or (lambda c: "tok"), log=lambda *_: None, **kwargs,
    )


def standard(template_world, baseline_release="3.1.6", other_release="3.1.6", **other):
    """A baseline with three templates and a controller that differs in every way."""
    base = template_world("ABCD", baseline_release)
    base.add("Access-Base")
    base.add("Core", body("ABCD", "ntp server time-a.example.test\r\n"))
    base.add("Edge-Policy")
    peer = template_world("EFGH", other_release, **other)
    peer.add("EFGH-Access-Base")
    peer.add("Core", body("EFGH", "ntp server time-b.example.test\r\n"))
    peer.add("Extra-One")
    return base, peer


def cell(result, key, controller):
    return result.cells[(key, controller)]


def kinds(result, controller=None):
    return sorted(
        (f.kind, f.key) for f in result.problems() if controller in (None, f.controller)
    )


# --- every release pair --------------------------------------------------------------


@pytest.mark.parametrize("baseline_release,other_release", list(itertools.product(RELEASES, RELEASES)))
def test_every_release_pair(template_world, baseline_release, other_release):
    standard(template_world, baseline_release, other_release)
    result = audit(template_world)

    assert result.baseline == "ABCD"
    assert {e.name: e.release for e in result.entries} == {
        "ABCD": f"{baseline_release} (override)", "EFGH": f"{other_release} (override)",
    }
    assert [e.project for e in result.entries] == [PROJECT, PROJECT]
    assert kinds(result) == [
        ("content", "Core"),
        ("extra", "Extra-One"),
        ("missing", "Edge-Policy"),
    ]
    assert not [f for f in result.problems() if f.kind == "naming"]

    assert cell(result, "access-base", "EFGH").status == PRESENT
    assert cell(result, "access-base", "EFGH").content == SAME
    assert cell(result, "core", "EFGH").content == DIFFERS
    assert cell(result, "edge-policy", "EFGH").status == MISSING
    assert cell(result, "extra-one", "EFGH").status == EXTRA
    assert cell(result, "core", "ABCD").status == PRESENT
    (diff,) = [d for d in result.diffs if d.difference.aspect == "body"]
    assert "+ntp server time-b.example.test" in diff.difference.diff
    assert result.has_findings


@pytest.mark.parametrize("release", RELEASES)
def test_identical_controllers_with_different_site_codes_pass(template_world, release):
    base = template_world("ABCD", release)
    peer = template_world("EFGH", release)
    for name in ("Access-Base", "Core"):
        base.add(name)
        peer.add(name)
    result = audit(template_world)
    assert result.problems() == []
    assert not result.has_findings
    assert result.counts()["matched"] == 2


@pytest.mark.parametrize("release", RELEASES)
def test_v1_reads_are_used_when_v2_is_not_served(template_world, release):
    base, peer = standard(template_world, release, release, serve_v2=False)
    base.serve_v2 = False
    result = audit(template_world)
    assert ("content", "Core") in kinds(result)
    assert [c[0] for c in peer.calls if c[0] in (V2_PROJECTS, V2_TEMPLATES)] == [V2_PROJECTS, V2_TEMPLATES]
    assert any(path == V1_TEMPLATES for path, _ in peer.calls)
    assert all("offset" not in params for path, params in peer.calls if path == V1_TEMPLATES)


@pytest.mark.parametrize("release", RELEASES)
def test_v2_reads_page_with_one_based_offsets(template_world, release, monkeypatch):
    monkeypatch.setattr(catalyst_endpoints, "PAGE_LIMIT", 2)
    base = template_world("ABCD", release, other_projects=("Other_1", "Other_2"))
    peer = template_world("EFGH", release)
    for index in range(5):
        base.add(f"Template-{index}")
        peer.add(f"Template-{index}")
    base.add("Elsewhere", project_index=2)
    result = audit(template_world)
    assert result.problems() == []
    assert len(result.keys) == 5
    template_calls = [p for path, p in base.calls if path == V2_TEMPLATES]
    assert [p["offset"] for p in template_calls] == [1, 3, 5]
    assert all(p["limit"] == 2 for p in template_calls)
    project_calls = [p for path, p in base.calls if path == V2_PROJECTS]
    assert [p["offset"] for p in project_calls] == [1, 3]


def test_content_reads_ask_for_the_latest_committed_version(template_world):
    base, peer = standard(template_world)
    audit(template_world)
    reads = [p for path, p in peer.calls if path.startswith(DETAILS)]
    assert reads and all(p == {"latestVersion": "true"} for p in reads)


def test_templates_outside_the_project_are_ignored(template_world):
    base = template_world("ABCD", other_projects=("Other_Project",))
    peer = template_world("EFGH")
    base.add("Shared")
    base.add("Stray", project_index=1)
    peer.add("Shared")
    result = audit(template_world)
    assert result.problems() == []
    assert [display for _key, display in result.keys] == ["Shared"]


# --- mixed releases ------------------------------------------------------------------


def test_field_a_release_does_not_return_is_not_a_failure(template_world):
    base = template_world("ABCD", "3.2.3")
    peer = template_world("EFGH", "2.3.7.9", omit=("softwareVariant",))
    base.add("Access")
    peer.add("Access")
    result = audit(template_world)
    assert result.problems() == []
    entry = cell(result, "access", "EFGH")
    assert entry.content == SAME
    assert "software variant" in entry.content_note
    notes = [row for row in report.diff_rows(result) if row[4] == "note"]
    assert notes and notes[0][5] == NA


def test_the_same_missing_field_on_one_release_is_reported(template_world):
    base = template_world("ABCD", "3.1.6")
    peer = template_world("EFGH", "3.1.6", omit=("softwareVariant",))
    base.add("Access")
    peer.add("Access")
    result = audit(template_world)
    assert [(f.kind, f.detail) for f in result.problems()] == [
        ("content", "software variant: software variant differs")
    ]


def test_a_controller_whose_release_does_not_serve_the_template_list_is_na(template_world):
    base, peer = standard(template_world)
    third = template_world("IJKL", "3.2.3", template_api=False)
    third.add("Core")
    result = audit(template_world)
    entry = next(e for e in result.entries if e.name == "IJKL")
    assert entry.na and not entry.ok and "template list not available" in entry.note
    assert cell(result, "core", "IJKL").status == NA
    assert not [f for f in result.problems() if f.controller == "IJKL"]
    assert ("content", "Core") in kinds(result, "EFGH")


def test_an_operation_without_a_path_for_the_release_is_na(template_world, monkeypatch):
    standard(template_world)
    third = template_world("IJKL", "3.2.3")
    third.add("Core")
    monkeypatch.setitem(catalyst_endpoints.OPERATIONS, "template_projects", ())
    result = audit(template_world)
    assert all(e.na for e in result.entries)
    assert result.problems() == []
    assert not result.has_findings


def test_baseline_that_does_not_serve_the_templates_is_na_not_a_failure(template_world):
    base = template_world("ABCD", "3.2.3", template_api=False)
    peer = template_world("EFGH", "3.1.6")
    base.add("Core")
    peer.add("Core")
    result = audit(template_world)
    assert result.entries[0].na
    assert result.problems() == []
    assert "baseline release does not serve" in cell(result, "core", "EFGH").note


# --- failures never stop the run -------------------------------------------------------


def test_missing_project_is_an_error_and_the_run_continues(template_world):
    base, peer = standard(template_world)
    third = template_world("IJKL", project="Unrelated_Project")
    third.add("Core")
    result = audit(template_world)
    entry = next(e for e in result.entries if e.name == "IJKL")
    assert not entry.ok and "project not found" in entry.note and "Project_A" in entry.note
    assert cell(result, "core", "IJKL").status == ERROR
    assert ("content", "Core") in kinds(result, "EFGH")
    assert ("error", "") in kinds(result, "IJKL")
    assert result.has_findings


def test_candidate_project_names_pick_the_one_that_exists(template_world):
    base = template_world("ABCD", project="Project_A")
    peer = template_world("EFGH", project="Project_B")
    base.add("Core")
    peer.add("Core")
    result = audit(template_world, projects={"ABCD": ["Project_A", "Project_B"], "EFGH": ["Project_A", "Project_B"]})
    assert [e.project for e in result.entries] == ["Project_A", "Project_B"]
    assert result.problems() == []


def test_project_lookup_ignores_case(template_world):
    base, _ = standard(template_world)
    result = audit(template_world, projects={"ABCD": ["project_a"], "EFGH": ["PROJECT_A"]})
    assert all(e.ok for e in result.entries)


def test_two_existing_candidates_are_ambiguous(template_world):
    template_world("ABCD", other_projects=("Project_B",))
    template_world("EFGH")
    result = audit(template_world, projects={"ABCD": ["Project_A", "Project_B"], "EFGH": [PROJECT]})
    assert "more than one candidate project" in result.entries[0].note
    assert not result.entries[0].ok


def test_login_failure_is_an_error_for_that_controller_only(template_world):
    standard(template_world)
    third = template_world("IJKL")
    third.add("Core")

    def login(controller):
        if controller.name == "IJKL":
            raise Exception("Failed to obtain token: boom")
        return "tok"

    result = audit(template_world, login=login)
    entry = next(e for e in result.entries if e.name == "IJKL")
    assert entry.note.startswith("login failed")
    assert cell(result, "core", "IJKL").status == ERROR
    assert ("content", "Core") in kinds(result, "EFGH")


def test_baseline_that_cannot_be_read_stops_comparison_but_not_the_run(template_world):
    base, peer = standard(template_world)

    def login(controller):
        if controller.name == "ABCD":
            raise Exception("no route")
        return "tok"

    result = audit(template_world, login=login)
    assert not result.entries[0].ok
    assert result.counts()["matched"] == 0
    assert cell(result, "core", "EFGH").status == PRESENT
    assert "baseline could not be read" in cell(result, "core", "EFGH").note
    assert [f.kind for f in result.problems() if f.controller == "ABCD"] == ["error"]
    assert result.has_findings
    assert not [c for c in peer.calls if c[0].startswith(DETAILS)]


def test_a_run_where_no_controller_could_be_read_is_unusable(template_world):
    standard(template_world)

    def login(controller):
        raise Exception("no route")

    result = audit(template_world, login=login)
    assert result.unusable and result.has_findings
    assert not audit(template_world).unusable


def test_a_template_that_cannot_be_read_is_an_error_cell(template_world):
    base, peer = standard(template_world)
    peer.fail_ids = {tid for tid, t in peer.templates.items() if t["name"] == "Extra-One"}
    peer.fail_ids.add(next(tid for tid, t in peer.templates.items() if t["name"] == "Core"))
    result = audit(template_world)
    core = cell(result, "core", "EFGH")
    assert core.content == ERROR and "HTTP 500" in core.content_note
    assert cell(result, "access-base", "EFGH").content == SAME


def test_a_baseline_template_that_cannot_be_read_is_an_error_for_every_controller(template_world):
    base, peer = standard(template_world)
    base.fail_ids = {tid for tid, t in base.templates.items() if t["name"] == "Core"}
    result = audit(template_world)
    assert "baseline copy could not be read" in cell(result, "core", "EFGH").content_note


def test_rate_limit_replies_are_retried(template_world, no_sleep):
    base, peer = standard(template_world)
    peer.flaky[V2_TEMPLATES] = 2
    result = audit(template_world, retries=3)
    assert ("content", "Core") in kinds(result)
    assert result.entries[1].retried == 2
    assert no_sleep.count(1.0) >= 2


def test_two_templates_with_one_match_key_are_ambiguous(template_world):
    base, peer = standard(template_world)
    peer.add("EFGH-Core")
    result = audit(template_world)
    assert cell(result, "core", "EFGH").status == ERROR
    assert "ambiguous" in cell(result, "core", "EFGH").note
    assert cell(result, "core", "EFGH").content == ""
    assert any(f.kind == "error" and "ambiguous" in f.detail for f in result.problems())


# --- findings ---------------------------------------------------------------------------


def test_default_value_differences_are_low_and_do_not_fail_the_run(template_world):
    base = template_world("ABCD")
    peer = template_world("EFGH")
    base.add("Core", params=(("vlan", "10"),))
    peer.add("Core", params=(("vlan", "20"),))
    result = audit(template_world)
    assert cell(result, "core", "EFGH").content == LOW
    assert result.problems() == []
    assert not result.has_findings
    assert result.counts()["low"] == 1


def test_parameter_name_differences_fail(template_world):
    base = template_world("ABCD")
    peer = template_world("EFGH")
    base.add("Core", params=(("vlan", "10"),))
    peer.add("Core", params=(("vlan", "10"), ("gateway", "")))
    result = audit(template_world)
    assert [(f.kind, f.detail) for f in result.problems()] == [
        ("content", "parameters: only here: gateway")
    ]


def test_default_naming_does_not_flag_site_code_in_names(template_world):
    base = template_world("ABCD")
    peer = template_world("EFGH")
    base.add("ABCD_Core")
    peer.add("Core")
    result = audit(template_world)
    assert kinds(result) == []
    assert cell(result, "core", "EFGH").status == PRESENT


def test_naming_findings_include_the_baseline_when_forbid(template_world):
    base = template_world("ABCD")
    peer = template_world("EFGH")
    base.add("ABCD_Core")
    peer.add("Core")
    result = audit(template_world, naming=rules.apply_naming_overrides({"site_code_in_name": "forbid"}))
    assert kinds(result) == [("naming", "Core")]
    assert result.problems()[0].controller == "ABCD"
    assert cell(result, "core", "EFGH").status == PRESENT


def test_another_controllers_code_in_a_name_is_not_stripped(template_world):
    base = template_world("ABCD")
    peer = template_world("EFGH")
    base.add("Core")
    peer.add("ABCD-Core")
    result = audit(template_world)
    assert ("missing", "Core") in kinds(result) and ("extra", "ABCD-Core") in kinds(result)


def test_naming_rule_set_to_ignore_reports_nothing(template_world):
    standard(template_world)
    result = audit(template_world, naming=rules.apply_naming_overrides({"site_code_in_name": "ignore"}))
    assert not [f for f in result.problems() if f.kind == "naming"]


def test_uncommitted_templates_are_compared_as_saved_and_noted(template_world):
    base = template_world("ABCD")
    peer = template_world("EFGH", uncommitted=("t0-EFGH",))
    base.add("Core")
    peer.add("Core")
    result = audit(template_world)
    assert result.problems() == []
    assert "no committed version" in cell(result, "core", "EFGH").content_note


def test_a_controller_needs_a_project(template_world):
    standard(template_world)
    with pytest.raises(AuditError, match="no template project is set for EFGH"):
        audit(template_world, projects={"ABCD": [PROJECT]})


def test_a_baseline_alone_is_not_enough(template_world):
    template_world("ABCD")
    with pytest.raises(AuditError, match="at least one controller besides the baseline"):
        run_template_audit(template_world.controllers["ABCD"], [], {"ABCD": [PROJECT]}, rules.DEFAULT_NAMING_RULES,
                           login=lambda c: "tok", log=lambda *_: None)


def test_progress_is_logged(template_world):
    standard(template_world)
    lines = []
    others = [template_world.controllers["EFGH"]]
    run_template_audit(
        template_world.controllers["ABCD"], others, {"ABCD": [PROJECT], "EFGH": [PROJECT]},
        rules.DEFAULT_NAMING_RULES, login=lambda c: "tok", delay=0, log=lines.append,
    )
    text = "\n".join(lines)
    for expected in ("[1/2] ABCD (baseline)", "[2/2] EFGH", "logging in", "release 3.1.6",
                     f"finding project {PROJECT}", "3 template(s)", "comparing the content of 2 matched",
                     "content compared 2/2"):
        assert expected in text
    assert "tok" not in text.replace("template", "")


# --- shapes and registry ---------------------------------------------------------------


@pytest.mark.parametrize("body,count", [
    ([{"id": "a"}, {"id": "b"}], 2),
    ({"response": [{"id": "a"}], "version": "1.0"}, 1),
    ({"response": {"id": "a", "name": "x"}}, 1),
    ({"response": []}, 0),
    ({}, 0),
    (None, 0),
    ("text", 0),
])
def test_listing_accepts_each_reply_shape(body, count):
    assert len(catalyst_shapes.listing(body)) == count


def test_template_summary_reads_v1_and_v2_ids_and_committed_state():
    v1 = catalyst_shapes.normalize_template_summary(
        {"templateId": "t1", "name": "Core", "versionsInfo": [{"version": "1"}]})
    v2 = catalyst_shapes.normalize_template_summary({"id": "t2", "name": "Core", "versionsInfo": []})
    bare = catalyst_shapes.normalize_template_summary({"id": "t3", "name": "Core"})
    assert (v1["id"], v1["committed"]) == ("t1", True)
    assert (v2["id"], v2["committed"]) == ("t2", False)
    assert bare["committed"] is None


@pytest.mark.parametrize("release", RELEASES)
def test_template_endpoints_are_the_same_on_every_release(release):
    controller = controller_for(release)
    base = controller.base_url
    assert [v.path for v in catalyst_endpoints.variants_for(controller, "template_projects")] == [
        V2_PROJECTS, V1_PROJECTS]
    assert [v.path for v in catalyst_endpoints.variants_for(controller, "template_list")] == [
        V2_TEMPLATES, V1_TEMPLATES]
    assert catalyst_endpoints.endpoint_url(controller, "template_details", template_id="a b") == (
        f"{base}{DETAILS}a%20b")


# --- report ------------------------------------------------------------------------------


def sheet_rows(workbook, name):
    return [[c.value for c in row] for row in workbook[name].iter_rows()]


def test_report_sheets(template_world, tmp_path):
    standard(template_world)
    result = audit(template_world)
    path = tmp_path / "templates.xlsx"
    assert report.write_template_workbook(result, path)
    workbook = load_workbook(path)
    assert workbook.sheetnames == ["Summary", "Templates", "Content diffs", "Failures", "Rules"]

    summary = dict(row[:2] for row in sheet_rows(workbook, "Summary")[:16])
    assert summary["Baseline controller"] == "ABCD"
    assert summary["Naming-standard findings"] == 0
    assert summary["Missing on a controller"] == 1 and summary["Extra on a controller"] == 1
    assert "latest committed version" in summary["Template version compared"]

    matrix = sheet_rows(workbook, "Templates")
    header = matrix[0]
    assert header[:3] == ["Match key", "ABCD (baseline)", "EFGH"]
    rows = {row[0]: dict(zip(header, row)) for row in matrix[1:]}
    assert set(rows) == {"Access-Base", "Core", "Edge-Policy", "Extra-One"}
    assert rows["Edge-Policy"]["EFGH"] == MISSING and rows["Extra-One"]["EFGH"] == EXTRA
    assert rows["Access-Base"]["EFGH"] == PRESENT and rows["Access-Base"]["EFGH template name"] == "EFGH-Access-Base"
    assert rows["Core"]["EFGH content"] == DIFFERS
    assert rows["Access-Base"]["Naming findings"] in ("", None)

    diffs = sheet_rows(workbook, "Content diffs")
    assert diffs[0][0] == "Match key" and "Unified diff" in diffs[0][-1]
    (row,) = [r for r in diffs[1:] if r[4] == "body"]
    assert row[0] == "Core" and row[1] == "EFGH" and row[5] == "FAIL"
    assert "+ntp server time-b.example.test" in row[-1]
    assert len(row[9]) == 16 and len(row[10]) == 16 and row[9] != row[10]

    failures = sheet_rows(workbook, "Failures")
    assert [r[1] for r in failures[1:]] == ["Missing", "Extra", "Content differs"]

    rules_rows = sheet_rows(workbook, "Rules")
    assert rules_rows[1][0] == "site_code_in_name" and rules_rows[1][2] == "ignore"


def test_report_keeps_formula_like_text_as_text_and_hides_secrets(template_world, tmp_path):
    base = template_world("ABCD")
    peer = template_world("EFGH")
    base.add("=Core", "enable password first-value\nhostname ABCD")
    peer.add("=Core", "enable password second-value\nhostname EFGH")
    result = audit(template_world, ignore=rules.apply_ignore_overrides({"secrets": False}))
    path = tmp_path / "t.xlsx"
    report.write_template_workbook(result, path)
    workbook = load_workbook(path)
    text = json.dumps([sheet_rows(workbook, n) for n in workbook.sheetnames])
    assert "first-value" not in text and "second-value" not in text
    assert "<redacted>" in text
    assert workbook["Templates"]["A2"].data_type == "s"


def test_exit_status_counts_only_failures_and_errors(template_world):
    base = template_world("ABCD")
    peer = template_world("EFGH")
    base.add("Core")
    peer.add("Core")
    result = audit(template_world)
    assert not result.has_findings
    result.findings.append(engine.Finding("content", "FAIL", "EFGH"))
    assert result.has_findings
