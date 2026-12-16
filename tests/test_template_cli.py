"""settings_audit.py --templates / --templates-only: arguments, console output, exit codes."""

import json
from urllib.parse import urlparse

import pytest
import requests
from openpyxl import load_workbook

import audit_engine
import settings_audit
from test_controller_audit import Deployment
from test_template_audit import PROJECT, TemplateServer, body

TOKEN = "TOKEN-VALUE-0123456789"


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(audit_engine.time, "sleep", lambda s: None)


class Fleet:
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


@pytest.fixture
def fleet(monkeypatch, tmp_path):
    return Fleet(monkeypatch, tmp_path)


def two_matching(fleet, **kwargs):
    a = fleet.add("ABCD", **kwargs)
    b = fleet.add("EFGH", **kwargs)
    for server in (a, b):
        server.add("Access")
        server.add("Core")
    return a, b


def test_passing_run_prints_progress_and_the_report_path(fleet, capsys):
    two_matching(fleet)
    code = settings_audit.main(["--templates-only", "--baseline-controller", "ABCD", "--all", "-o", fleet.out()])
    out = capsys.readouterr().out
    assert code == 0
    for expected in ("Comparing templates of 1 controller(s) with baseline ABCD",
                     f"ABCD: project {PROJECT}", "naming rule site_code_in_name: forbid",
                     "[1/2] ABCD (baseline)", "[2/2] EFGH", "logging in", "2 template(s)",
                     "Naming 0  Missing 0  Extra 0  Content 0  Errors 0",
                     "Match keys: 2; matched templates compared: 2", "Report: "):
        assert expected in out
    assert (fleet.tmp_path / "report.xlsx").is_file()


def test_findings_exit_two_and_are_summarized(fleet, capsys):
    a, b = two_matching(fleet)
    b.add("EFGH-Extra")
    b.templates = {k: v for k, v in b.templates.items() if v["name"] != "Core"}
    code = settings_audit.main(["--templates-only", "--baseline-controller", "ABCD", "--all", "-o", fleet.out()])
    out = capsys.readouterr().out
    assert code == 2
    assert "Naming 1  Missing 1  Extra 1" in out
    assert "NAMING  EFGH: EFGH-Extra:" in out and "-> Extra" in out
    assert "MISSING EFGH: Core:" in out
    workbook = load_workbook(fleet.tmp_path / "report.xlsx")
    assert "Failures" in workbook.sheetnames


def test_the_token_is_never_printed_or_written(fleet, capsys):
    two_matching(fleet)
    settings_audit.main(["--templates-only", "--baseline-controller", "ABCD", "--all", "-o", fleet.out()])
    captured = capsys.readouterr()
    assert TOKEN not in captured.out and TOKEN not in captured.err
    workbook = load_workbook(fleet.tmp_path / "report.xlsx")
    dumped = json.dumps([[[c.value for c in row] for row in workbook[n].iter_rows()] for n in workbook.sheetnames])
    assert TOKEN not in dumped


def test_cli_project_list_overrides_the_controller_value(fleet, capsys):
    two_matching(fleet, project="Project_Env")
    for server in fleet.servers.values():
        server.projects[0]["name"] = "Project_Cli"
    code = settings_audit.main([
        "--templates-only", "--baseline-controller", "ABCD", "--all", "--project", "Project_Cli",
        "--project", "Project_Other", "-o", fleet.out(),
    ])
    out = capsys.readouterr().out
    assert code == 0
    assert "ABCD: project Project_Cli / Project_Other" in out


def test_config_file_projects_and_naming(fleet, capsys):
    a, b = two_matching(fleet, env_project=False)
    b.add("EFGH-Extra")
    a.add("Extra")
    cfg = fleet.tmp_path / "audit.json"
    cfg.write_text(json.dumps({
        "baseline_controller": "ABCD",
        "template_projects": [PROJECT],
        "template_naming": {"site_code_in_name": "ignore"},
    }))
    code = settings_audit.main(["--templates-only", "--config", str(cfg), "--all", "-o", fleet.out()])
    out = capsys.readouterr().out
    assert code == 0
    assert "naming rule site_code_in_name: ignore" in out


def test_no_project_anywhere_fails_with_a_clear_message(fleet, capsys):
    two_matching(fleet, env_project=False)
    code = settings_audit.main(["--templates-only", "--baseline-controller", "ABCD", "--all"])
    err = capsys.readouterr().err
    assert code == 1
    assert "no template project is set for: ABCD, EFGH" in err
    assert "TEMPLATE_PROJECT" in err and "--project" in err
    assert not list(fleet.tmp_path.glob("*.xlsx"))


def test_only_the_controllers_without_a_project_are_named(fleet, capsys):
    fleet.add("ABCD")
    fleet.add("EFGH", env_project=False)
    code = settings_audit.main(["--templates-only", "--baseline-controller", "ABCD", "--all"])
    err = capsys.readouterr().err
    assert code == 1 and "no template project is set for: EFGH." in err


def test_baseline_controller_is_required(fleet, capsys):
    two_matching(fleet)
    code = settings_audit.main(["--templates-only", "--all"])
    err = capsys.readouterr().err
    assert code == 1
    assert "--baseline-controller NAME is required" in err and "Configured controllers: ABCD, EFGH" in err


def test_unknown_baseline_and_missing_comparison_target(fleet, capsys):
    two_matching(fleet)
    assert settings_audit.main(["--templates-only", "--baseline-controller", "ZZZZ", "--all"]) == 1
    assert "'ZZZZ' is not configured" in capsys.readouterr().err
    assert settings_audit.main(["--templates-only", "--baseline-controller", "ABCD", "--controller", "ABCD"]) == 1
    assert "at least one controller besides the baseline" in capsys.readouterr().err


def test_names_that_are_not_four_letters_are_noted(fleet, capsys):
    two_matching(fleet)
    fleet.add("site_c").add("Access")
    code = settings_audit.main(["--templates-only", "--baseline-controller", "ABCD", "--all", "-o", fleet.out()])
    out = capsys.readouterr().out
    assert "'site_c' is not a 4-letter site code" in out
    assert "ABCD" not in out.split("Note:")[1].split("\n")[0]


@pytest.mark.parametrize("argv,message", [
    (["--templates", "--per-site", "--baseline-controller", "ABCD"], "belong to the site audit"),
    (["--templates", "--baseline-controller", "ABCD", "--all", "--baseline", "Global/x"],
     "belong to the site audit"),
    (["--templates", "--baseline-controller", "ABCD", "--all", "--max-diff-lines", "0"], "1 or more"),
    (["--templates-only", "--baseline-controller", "ABCD", "--all", "--max-diff-lines", "0"], "1 or more"),
    (["--baseline-controller", "ABCD", "--all", "--project", "P"], "--templates"),
    (["--baseline-controller", "ABCD", "--all", "--max-diff-lines", "5"], "--templates"),
])
def test_option_mistakes_fail_with_usage(fleet, capsys, argv, message):
    two_matching(fleet)
    assert settings_audit.main(argv) == 1
    err = capsys.readouterr().err
    assert message in err and "usage:" in err


def test_list_naming_rules_prints_and_exits(capsys):
    assert settings_audit.main(["--list-naming-rules"]) == 0
    out = capsys.readouterr().out
    assert "site_code_in_name" in out and "forbid" in out


def test_bad_naming_config_is_a_usage_error(fleet, capsys):
    two_matching(fleet)
    cfg = fleet.tmp_path / "audit.json"
    cfg.write_text(json.dumps({"template_naming": {"unknown_rule": "forbid"}}))
    assert settings_audit.main(["--templates-only", "--config", str(cfg), "--baseline-controller", "ABCD", "--all"]) == 1
    assert "unknown naming rule" in capsys.readouterr().err


def test_a_controller_that_cannot_log_in_is_reported_and_the_run_finishes(fleet, capsys, monkeypatch):
    two_matching(fleet)
    fleet.add("IJKL").add("Access")

    def login(controller):
        if controller.name == "IJKL":
            raise Exception("Failed to obtain token: refused")
        return TOKEN

    monkeypatch.setattr(settings_audit, "get_token", login)
    code = settings_audit.main(["--templates-only", "--baseline-controller", "ABCD", "--all", "-o", fleet.out()])
    out = capsys.readouterr().out
    assert code == 2
    assert "IJKL: login failed: Failed to obtain token: refused" in out
    assert "ERROR" in out and "Report: " in out
    assert TOKEN not in out


def test_help_lists_the_template_options(capsys):
    with pytest.raises(SystemExit):
        settings_audit.main(["--help"])
    out = capsys.readouterr().out
    for expected in ("--templates", "--templates-only", "--project NAME", "--max-diff-lines N",
                     "--list-naming-rules"):
        assert expected in out
    assert "cct-template-audit" not in out


def test_library_modules_print_a_pointer(capsys):
    import runpy

    for name in ("audit_template_rules", "audit_template_content", "audit_template_engine",
                 "audit_template_report"):
        with pytest.raises(SystemExit) as info:
            runpy.run_module(name, run_name="__main__")
        assert "cct-settings-audit" in str(info.value.code)
        assert "cct-template-audit" not in str(info.value.code)


# --- the templates option expands the settings audit -------------------------------------


def combined(fleet, *extra):
    return settings_audit.main(
        ["--templates", "--baseline-controller", "ABCD", "--all", "--delay", "0", "-o", fleet.out(), *extra]
    )


def test_templates_are_off_unless_asked_for(fleet, capsys):
    a, b = two_matching(fleet)
    code = settings_audit.main(["--baseline-controller", "ABCD", "--all", "--delay", "0", "-o", fleet.out()])
    out = capsys.readouterr().out
    assert code == 0
    assert "CLI templates" not in out
    assert not any("/template-programmer/" in path for path, _ in a.calls + b.calls)
    assert "Templates" not in load_workbook(fleet.tmp_path / "report.xlsx").sheetnames


def test_templates_run_with_the_settings_in_one_run_and_one_workbook(fleet, capsys):
    a, b = two_matching(fleet)
    code = combined(fleet)
    out = capsys.readouterr().out
    assert code == 0
    lines = out.splitlines()
    assert next(i for i, l in enumerate(lines) if "Baseline controller ABCD; controllers compared" in l) < next(
        i for i, l in enumerate(lines) if l.startswith("CLI templates: baseline controller ABCD")
    )
    assert "PASS " in out and "Naming 0  Missing 0  Extra 0  Content 0  Errors 0" in out
    assert lines[-1] == f"Report: {fleet.out()}.xlsx"
    assert out.count("Report:") == 1
    assert any("/template-programmer/" in path for path, _ in a.calls)
    book = load_workbook(fleet.tmp_path / "report.xlsx")
    assert book.sheetnames == [
        "Summary", "Matrix", "Values", "Failures", "Rules",
        "Templates", "Content diffs", "Template failures", "Template rules",
    ]
    summary = [[c.value for c in row] for row in book["Summary"].iter_rows()]
    labels = [row[0] for row in summary]
    assert "Settings checked" in labels and "CLI templates" in labels
    assert "Naming-standard findings" in labels and "Template version compared" in labels


def test_the_exit_status_is_the_worst_of_the_two_parts(fleet, capsys):
    a, b = two_matching(fleet)
    b.add("EFGH-Extra")
    assert combined(fleet) == 2
    assert "Naming 1" in capsys.readouterr().out
    assert settings_audit.main(
        ["--templates-only", "--baseline-controller", "ABCD", "--all", "-o", fleet.out("only")]
    ) == 2


def test_a_settings_finding_alone_still_exits_two(fleet, capsys):
    two_matching(fleet)
    fleet.deployments["EFGH"] = Deployment("3.1.6", "gid-EFGH", wired=False)
    code = combined(fleet)
    out = capsys.readouterr().out
    assert code == 2
    assert "Naming 0  Missing 0  Extra 0  Content 0  Errors 0" in out


def test_templates_only_skips_the_settings(fleet, capsys):
    a, b = two_matching(fleet)
    code = settings_audit.main(
        ["--templates-only", "--baseline-controller", "ABCD", "--all", "-o", fleet.out()]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "Comparing 1 controller(s) with baseline" not in out
    assert "CLI templates: baseline controller ABCD" in out
    assert fleet.deployments["ABCD"].calls == [] and fleet.deployments["EFGH"].calls == []
    assert load_workbook(fleet.tmp_path / "report.xlsx").sheetnames == [
        "Summary", "Templates", "Content diffs", "Failures", "Rules",
    ]


def test_a_missing_project_fails_before_any_settings_are_read(fleet, capsys):
    two_matching(fleet, env_project=False)
    code = combined(fleet)
    assert code == 1
    assert "no template project is set for: ABCD, EFGH" in capsys.readouterr().err
    assert fleet.deployments["ABCD"].calls == [] and fleet.deployments["EFGH"].calls == []


def test_the_token_stays_out_of_the_combined_report(fleet, capsys):
    two_matching(fleet)
    combined(fleet)
    captured = capsys.readouterr()
    assert TOKEN not in captured.out + captured.err
    book = load_workbook(fleet.tmp_path / "report.xlsx")
    assert TOKEN not in json.dumps([[[c.value for c in row] for row in book[n].iter_rows()] for n in book.sheetnames])
