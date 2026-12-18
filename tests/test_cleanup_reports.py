"""Local report cleanup: family grouping, retention, dry-run and --apply."""

import os
import time
from pathlib import Path

import pytest

import cleanup_reports as cleanup


DAY = 86400


def _touch(path, *, age_days):
    path = Path(path)
    path.write_text("report\n", encoding="utf-8")
    when = time.time() - (age_days * DAY)
    os.utime(path, (when, when))
    return path


def test_report_family_strips_timestamp():
    assert cleanup.report_family("controller_audit_20260101_120000.xlsx") == (
        "controller_audit.xlsx"
    )
    assert cleanup.report_family("site_a_redundancy_20260115_090000_summary.csv") == (
        "site_a_redundancy_summary.csv"
    )
    assert cleanup.report_family("cdp_isis_gaps_20251201_000000_issues.csv") == (
        "cdp_isis_gaps_issues.csv"
    )


def test_report_family_keeps_location_site_code_prefix():
    assert cleanup.report_family("site_a_controller_audit_20260101_120000.xlsx") == (
        "site_a_controller_audit.xlsx"
    )
    assert cleanup.report_family("site_b_controller_audit_20260101_120000.xlsx") == (
        "site_b_controller_audit.xlsx"
    )
    assert cleanup.report_family("ABCD_switch_power_20260101_120000.xlsx") != (
        cleanup.report_family("EFGH_switch_power_20260101_120000.xlsx")
    )


def test_is_report_artifact_requires_timestamp_and_suffix(tmp_path):
    stamped = _touch(tmp_path / "switch_power_20260101_120000.xlsx", age_days=1)
    plain = _touch(tmp_path / "notes.xlsx", age_days=40)
    fixed = _touch(tmp_path / "buildings_current.csv", age_days=40)
    other = _touch(tmp_path / "readme_20260101_120000.txt", age_days=40)
    assert cleanup.is_report_artifact(stamped) is True
    assert cleanup.is_report_artifact(plain) is False
    assert cleanup.is_report_artifact(fixed) is False
    assert cleanup.is_report_artifact(other) is False


def test_plan_deletes_old_when_a_recent_copy_remains(tmp_path):
    old = _touch(tmp_path / "controller_audit_20250101_120000.xlsx", age_days=40)
    recent = _touch(tmp_path / "controller_audit_20260301_120000.xlsx", age_days=2)
    to_delete, kept = cleanup.plan_deletions([old, recent], days=30)
    assert to_delete == [old]
    assert kept == [recent]


def test_plan_keeps_newest_when_family_is_only_old(tmp_path):
    older = _touch(tmp_path / "site_audit_20250101_120000.xlsx", age_days=60)
    newer_old = _touch(tmp_path / "site_audit_20250201_120000.xlsx", age_days=45)
    to_delete, kept = cleanup.plan_deletions([older, newer_old], days=30)
    assert to_delete == [older]
    assert kept == [newer_old]


def test_plan_keeps_single_old_file(tmp_path):
    only = _touch(tmp_path / "dnac_inventory_20250101_120000.csv", age_days=90)
    to_delete, kept = cleanup.plan_deletions([only], days=30)
    assert to_delete == []
    assert kept == [only]


def test_plan_treats_families_independently(tmp_path):
    power_old = _touch(tmp_path / "switch_power_20250101_120000.xlsx", age_days=40)
    power_new = _touch(tmp_path / "switch_power_20260301_120000.xlsx", age_days=1)
    gaps_only = _touch(tmp_path / "cdp_isis_gaps_20250101_120000.csv", age_days=50)
    to_delete, kept = cleanup.plan_deletions(
        [power_old, power_new, gaps_only], days=30
    )
    assert to_delete == [power_old]
    assert set(kept) == {power_new, gaps_only}


def test_plan_keeps_each_location_family_separately(tmp_path):
    """Different location / site-code prefixes are distinct families."""
    a_older = _touch(tmp_path / "site_a_controller_audit_20250101_120000.xlsx", age_days=60)
    a_newer = _touch(tmp_path / "site_a_controller_audit_20250201_120000.xlsx", age_days=45)
    b_only = _touch(tmp_path / "site_b_controller_audit_20250101_120000.xlsx", age_days=50)
    to_delete, kept = cleanup.plan_deletions(
        [a_older, a_newer, b_only], days=30
    )
    assert to_delete == [a_older]
    assert set(kept) == {a_newer, b_only}


def test_list_report_files_is_not_recursive(tmp_path):
    top = _touch(tmp_path / "redundancy_20260101_120000_summary.csv", age_days=1)
    nested = tmp_path / "nested"
    nested.mkdir()
    _touch(nested / "redundancy_20260101_120000_summary.csv", age_days=1)
    assert cleanup.list_report_files(tmp_path) == [top]


def test_cli_dry_run_does_not_delete(tmp_path, capsys):
    old = _touch(tmp_path / "controller_audit_20250101_120000.xlsx", age_days=40)
    recent = _touch(tmp_path / "controller_audit_20260301_120000.xlsx", age_days=1)
    code = cleanup.main(["--dir", str(tmp_path), "--days", "30"])
    out = capsys.readouterr().out
    assert code == 0
    assert old.is_file() and recent.is_file()
    assert "Would delete 1 file(s)" in out
    assert old.name in out
    assert "Dry run only" in out


def test_cli_apply_deletes_eligible_files(tmp_path, capsys):
    old = _touch(tmp_path / "controller_audit_20250101_120000.xlsx", age_days=40)
    recent = _touch(tmp_path / "controller_audit_20260301_120000.xlsx", age_days=1)
    alone = _touch(tmp_path / "site_audit_20250101_120000.xlsx", age_days=50)
    code = cleanup.main(["--dir", str(tmp_path), "--days", "30", "--apply"])
    out = capsys.readouterr().out
    assert code == 0
    assert not old.exists()
    assert recent.is_file()
    assert alone.is_file()
    assert "Deleted 1 file(s)." in out


def test_cli_missing_directory(tmp_path, capsys):
    missing = tmp_path / "nope"
    code = cleanup.main(["--dir", str(missing)])
    err = capsys.readouterr().err
    assert code == 1
    assert "Not a directory" in err


def test_cli_rejects_negative_days(capsys):
    code = cleanup.main(["--days", "-1"])
    err = capsys.readouterr().err
    assert code == 1
    assert "--days" in err
