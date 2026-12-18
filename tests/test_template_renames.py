"""Possible renames: templates only one side has that look like the same template."""

from urllib.parse import urlparse

import pytest
from openpyxl import load_workbook

import audit_template_report as report
import audit_template_rules as rules
import settings_audit
from audit_helpers import FederationWorld, TemplateServer, body, controller_for
from audit_template_engine import EXTRA, MISSING, run_template_audit

pytestmark = pytest.mark.usefixtures("no_sleep")


@pytest.fixture
def servers(monkeypatch):
    import requests

    found = {code: TemplateServer("3.1.6", code) for code in ("ABCD", "EFGH", "IJKL")}
    monkeypatch.setattr(
        requests, "get", lambda url, **kw: found[urlparse(url).hostname.split(".")[0].upper()].get(url, **kw)
    )
    return found


def audit(servers, peers=("EFGH",), **kwargs):
    controllers = {code: controller_for("3.1.6", name=code) for code in servers}
    return run_template_audit(
        controllers["ABCD"], [controllers[c] for c in peers], {c: ["Project_A"] for c in controllers},
        rules.DEFAULT_NAMING_RULES, login=lambda c: "tok", delay=0, retries=0, log=lambda *_: None, **kwargs,
    )


def pairs(result):
    return [(p.controller, p.base_name, p.name, p.confidence, p.reason) for p in result.renames]


# --- the name rules -----------------------------------------------------------------------


@pytest.mark.parametrize("first,second", [
    ("Access-Base", "Access-Basis"),
    ("Access-Base-Config", "Access-Base-Confg"),
    ("EFGH-Core-Switch", "Core-Switch-ABCD"),
    ("Core-Access", "Access-Core"),
])
def test_names_that_are_nearly_the_same_are_similar(first, second):
    score, _reason = rules.name_similarity(first, second, ["ABCD", "EFGH"])
    assert score >= rules.RENAME_RATIO


@pytest.mark.parametrize("first,second", [
    ("Vlan-10", "Vlan-20"),
    ("Access-Base", "Core-Base"),
    ("Uplink-1", "Uplink-2"),
    ("Edge", "Edge-Policy-Large"),
    ("", "Core"),
])
def test_different_templates_are_not_similar(first, second):
    score, _reason = rules.name_similarity(first, second, ["ABCD", "EFGH"])
    assert score < rules.RENAME_RATIO


def test_every_site_code_of_the_run_is_ignored_not_only_the_own_one():
    assert rules.name_tokens("ABCD-Core-EFGH", ["ABCD", "EFGH"]) == ["core"]
    score, reason = rules.name_similarity("Core", "ABCD-Core", ["ABCD", "EFGH"])
    assert (score, reason) == (1.0, "same name once site codes and trailing dates are removed")


@pytest.mark.parametrize("first,second", [
    ("ACL - NTP", "ACL - NTP - V2024.01.15"),
    ("ACL - NTP", "ACL - NTP - V2025.12.31"),
    ("ACL-NTP", "ACL-NTP-V2024.01.15"),
    ("ACL-NTP", "ACL-NTP-V20240115"),
    ("MGMT", "MGMT-2024-01-15"),
    ("FILTER - MGMT", "FILTER - MGMT - 01.15.2024"),
])
def test_trailing_date_on_a_name_is_ignored_for_similarity(first, second):
    score, reason = rules.name_similarity(first, second, ["ABCD", "EFGH"])
    assert score == 1.0
    assert reason == "same name once site codes and trailing dates are removed"
    assert rules.name_tokens(first, []) == rules.name_tokens(second, [])


# --- pairing in an audit ------------------------------------------------------------------


def test_an_identical_body_under_another_name_is_a_high_confidence_rename(servers):
    servers["ABCD"].add("Branch-Uplinks", body("ABCD", "line one\r\n"))
    servers["EFGH"].add("Zzz-Totally-Different", body("EFGH", "line one\r\n"))
    result = audit(servers)
    assert pairs(result) == [
        ("EFGH", "Branch-Uplinks", "Zzz-Totally-Different", "high", "identical normalized body"),
    ]
    counts = result.counts()
    assert (counts["missing"], counts["extra"], counts["renames"]) == (1, 1, 1)
    details = {f.kind: f.detail for f in result.problems()}
    assert "possible rename: 'Zzz-Totally-Different' on this controller (high confidence" in details["missing"]
    assert "possible rename of 'Branch-Uplinks' on the baseline (high confidence" in details["extra"]


def test_a_body_that_differs_only_in_site_codes_and_addresses_is_identical(servers):
    servers["ABCD"].add("Alpha-Config", body("ABCD", "ntp server 192.0.2.1\r\n"))
    servers["EFGH"].add("Beta-Settings", body("EFGH", "ntp server 198.51.100.7\r\n"))
    (pair,) = audit(servers).renames
    assert pair.confidence == "high"


def test_similar_names_are_a_medium_confidence_rename(servers):
    servers["ABCD"].add("Access-Base", body("ABCD", "one\r\n"))
    servers["EFGH"].add("Access-Basis", body("EFGH", "two\r\n"))
    result = audit(servers)
    (pair,) = result.renames
    assert (pair.base_name, pair.name, pair.confidence) == ("Access-Base", "Access-Basis", "medium")
    assert pair.reason.startswith("similar name (")


def test_another_controllers_code_in_a_name_is_still_paired(servers):
    servers["ABCD"].add("Core", body("ABCD", "one\r\n"))
    servers["EFGH"].add("ABCD-Core", body("EFGH", "two\r\n"))
    result = audit(servers)
    assert pairs(result) == [
        ("EFGH", "Core", "ABCD-Core", "medium", "same name once site codes and trailing dates are removed"),
    ]


def test_trailing_version_suffix_is_a_medium_confidence_rename(servers):
    """Baseline ACL - NTP pairs with peer ACL - NTP - VYYYY.MM.DD as a possible rename."""
    servers["ABCD"].add("ACL - NTP", body("ABCD", "one\r\n"))
    servers["EFGH"].add("ACL - NTP - V2024.01.15", body("EFGH", "two\r\n"))
    result = audit(servers)
    assert pairs(result) == [
        (
            "EFGH", "ACL - NTP", "ACL - NTP - V2024.01.15", "medium",
            "same name once site codes and trailing dates are removed",
        ),
    ]
    assert result.cells[("acl-ntp", "EFGH")].status == MISSING
    assert result.cells[("acl-ntp-v2024-01-15", "EFGH")].status == EXTRA
    details = {f.kind: f.detail for f in result.problems()}
    assert "possible rename: 'ACL - NTP - V2024.01.15'" in details["missing"]
    assert "possible rename of 'ACL - NTP'" in details["extra"]


def test_dissimilar_or_numbered_templates_stay_unpaired(servers):
    servers["ABCD"].add("Vlan-10", body("ABCD", "a\r\n"))
    servers["ABCD"].add("Edge-Policy", body("ABCD", "b\r\n"))
    servers["EFGH"].add("Vlan-20", body("EFGH", "c\r\n"))
    servers["EFGH"].add("Wireless", body("EFGH", "d\r\n"))
    result = audit(servers)
    assert result.renames == [] and result.rename_notes == []
    assert (result.counts()["missing"], result.counts()["extra"]) == (2, 2)


def test_several_candidates_are_left_unpaired_and_noted(servers):
    servers["ABCD"].add("Access-Base", body("ABCD", "one\r\n"))
    servers["EFGH"].add("Access-Basis", body("EFGH", "two\r\n"))
    servers["EFGH"].add("Access-Bases", body("EFGH", "three\r\n"))
    result = audit(servers)
    assert result.renames == []
    (note,) = result.rename_notes
    assert note[0] == "EFGH" and "several possible renames" in note[1]
    assert "Access-Basis" in note[1] and "Access-Bases" in note[1]


def test_identical_bodies_on_several_templates_are_ambiguous_not_paired(servers):
    servers["ABCD"].add("First-One", body("ABCD", "same\r\n"))
    servers["EFGH"].add("Other-Name", body("EFGH", "same\r\n"))
    servers["EFGH"].add("Yet-Another", body("EFGH", "same\r\n"))
    result = audit(servers)
    assert result.renames == []
    assert any("same body" in text for _c, text in result.rename_notes)


def test_pairing_is_one_to_one_and_deterministic(servers):
    for code in ("ABCD", "EFGH"):
        servers[code].add("Access-Base" if code == "ABCD" else "Access-Basis", body(code, f"{code}\r\n"))
        servers[code].add("Core-Policy" if code == "ABCD" else "Core-Policies", body(code, f"x{code}\r\n"))
    first = pairs(audit(servers))
    assert first == pairs(audit(servers))
    assert {(a, b) for _c, a, b, *_ in first} == {("Access-Base", "Access-Basis"), ("Core-Policy", "Core-Policies")}


def test_each_controller_is_paired_with_the_baseline_separately(servers):
    servers["ABCD"].add("Branch-Uplinks", body("ABCD", "line\r\n"))
    servers["EFGH"].add("Name-One", body("EFGH", "line\r\n"))
    servers["IJKL"].add("Name-Two", body("IJKL", "line\r\n"))
    result = audit(servers, peers=("EFGH", "IJKL"))
    assert sorted((p.controller, p.name) for p in result.renames) == [("EFGH", "Name-One"), ("IJKL", "Name-Two")]


def test_matched_templates_and_unreadable_bodies_are_not_paired(servers):
    servers["ABCD"].add("Shared", body("ABCD", "a\r\n"))
    servers["EFGH"].add("Shared", body("EFGH", "a\r\n"))
    only = servers["ABCD"].add("Only-Here", body("ABCD", "z\r\n"))
    servers["EFGH"].add("Else-Where", body("EFGH", "z\r\n"))
    servers["ABCD"].fail_ids = {only}
    assert audit(servers).renames == []


def test_renames_do_not_change_what_is_counted_or_compared(servers):
    servers["ABCD"].add("Branch-Uplinks", body("ABCD", "line one\r\n"))
    servers["EFGH"].add("Zzz-Other", body("EFGH", "line one\r\n"))
    result = audit(servers)
    assert result.cells[("branch-uplinks", "EFGH")].status == MISSING
    assert result.cells[("zzz-other", "EFGH")].status == EXTRA
    assert result.diffs == [] and result.counts()["matched"] == 0
    assert result.counts()["content"] == 0


# --- --pair-renames -----------------------------------------------------------------------


def test_pair_renames_compares_the_content_of_each_pair(servers):
    servers["ABCD"].add("Access-Base", body("ABCD", "one\r\n"))
    servers["EFGH"].add("Access-Basis", body("EFGH", "two\r\n"))
    servers["ABCD"].add("Branch-Uplinks", body("ABCD", "same\r\n"))
    servers["EFGH"].add("Zzz-Other", body("EFGH", "same\r\n"))
    result = audit(servers, pair_renames=True)
    assert {p.base_name: p.content for p in result.renames} == {
        "Access-Base": "DIFFERS", "Branch-Uplinks": "SAME",
    }
    assert result.counts()["content"] >= 1
    assert any(d.key == "access-base" and d.template == "Access-Basis" for d in result.diffs)
    assert result.cells[("access-base", "EFGH")].status == MISSING
    assert result.counts()["matched"] == 0


# --- console and report ---------------------------------------------------------------------


@pytest.fixture
def fleet(monkeypatch, tmp_path):
    return FederationWorld(monkeypatch, tmp_path)


def run(fleet, *extra):
    return settings_audit.main(
        ["--templates-only", "--baseline-controller", "ABCD", "--all", "-o", fleet.out(), *extra]
    )


def renamed_fleet(fleet):
    fleet.add("ABCD").add("Branch-Uplinks", body("ABCD", "line one\r\n"))
    fleet.add("EFGH").add("Zzz-Other", body("EFGH", "line one\r\n"))


def test_the_console_lists_renames_and_they_stay_findings(fleet, capsys):
    renamed_fleet(fleet)
    assert run(fleet) == 0
    out = capsys.readouterr().out
    assert "Possible renames: 1 (still counted as missing and extra)" in out
    assert "RENAME  EFGH: 'Branch-Uplinks' (baseline) -> 'Zzz-Other' (high confidence: identical normalized body)" in out
    assert "Missing 1  Extra 1" in out
    assert out.splitlines()[-1].startswith("Audit complete: 2 findings reported")


def test_the_workbook_has_rename_columns_and_a_summary_line(fleet):
    renamed_fleet(fleet)
    run(fleet)
    book = load_workbook(fleet.tmp_path / "report.xlsx")
    summary = {r[0]: r[1] for r in book["Summary"].iter_rows(values_only=True) if r[0]}
    assert summary["Possible renames"] == 1 and "Rename pairing" in summary
    rows = list(book["Templates"].iter_rows(values_only=True))
    head = rows[0]
    assert head[-3:] == ("Possible rename", "Rename confidence", "Rename reason")
    by_key = {r[0]: r for r in rows[1:]}
    assert by_key["Branch-Uplinks"][-3:] == ("EFGH: Zzz-Other", "EFGH: high", "EFGH: identical normalized body")
    assert by_key["Zzz-Other"][-3][0:] == "EFGH: Branch-Uplinks (baseline)"


def test_pair_renames_flag_compares_pairs_and_needs_templates(fleet, capsys):
    renamed_fleet(fleet)
    assert run(fleet, "--pair-renames") == 0
    assert "content SAME" in capsys.readouterr().out
    assert settings_audit.main(["--baseline-controller", "ABCD", "--all", "--pair-renames"]) == 1
    assert "--pair-renames" in capsys.readouterr().err


def test_the_report_functions_handle_a_result_without_renames(servers):
    servers["ABCD"].add("Shared")
    servers["EFGH"].add("Shared")
    result = audit(servers)
    assert result.renames == [] and report.rename_cells(result) == {}
