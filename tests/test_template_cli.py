"""settings_audit.py --templates / --templates-only: arguments, console output, exit codes."""

import json

import pytest
from openpyxl import load_workbook

import settings_audit
from audit_helpers import PROJECT, TOKEN, Deployment, FederationWorld, Reply

pytestmark = pytest.mark.usefixtures("no_sleep")


@pytest.fixture
def fleet(monkeypatch, tmp_path):
    return FederationWorld(monkeypatch, tmp_path)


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
                     f"ABCD: project {PROJECT}", "naming rule site_code_in_name: ignore",
                     "[1/2] ABCD (baseline)", "[2/2] EFGH", "logging in", "2 template(s)",
                     "Naming 0  Missing 0  Extra 0  Content 0  Errors 0",
                     "Match keys: 2; matched templates compared: 2", "Report: "):
        assert expected in out
    assert (fleet.tmp_path / "report.xlsx").is_file()


def test_findings_exit_zero_and_are_summarized(fleet, capsys):
    a, b = two_matching(fleet)
    b.add("EFGH-Extra")
    b.templates = {k: v for k, v in b.templates.items() if v["name"] != "Core"}
    code = settings_audit.main(["--templates-only", "--baseline-controller", "ABCD", "--all", "-o", fleet.out()])
    out = capsys.readouterr().out
    assert code == 0
    assert out.splitlines()[-1].startswith("Audit complete: ")
    assert out.splitlines()[-1].endswith("Exit status 0.")
    assert "Naming 0  Missing 1  Extra 1" in out
    assert "NAMING" not in out
    assert "MISSING EFGH: Core:" in out
    assert "EXTRA" in out and "EFGH-Extra" in out
    workbook = load_workbook(fleet.tmp_path / "report.xlsx")
    assert "Failures" in workbook.sheetnames


def test_forbid_naming_still_flags_site_code_in_names(fleet, capsys):
    a, b = two_matching(fleet)
    b.add("EFGH-Extra")
    cfg = fleet.tmp_path / "forbid.json"
    cfg.write_text(json.dumps({"template_naming": {"site_code_in_name": "forbid"}}))
    code = settings_audit.main([
        "--templates-only", "--baseline-controller", "ABCD", "--all",
        "--config", str(cfg), "-o", fleet.out(),
    ])
    out = capsys.readouterr().out
    assert code == 0
    assert "naming rule site_code_in_name: forbid" in out
    assert "NAMING  EFGH: EFGH-Extra:" in out and "-> Extra" in out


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
        "template_naming": {"site_code_in_name": "forbid"},
    }))
    code = settings_audit.main(["--templates-only", "--config", str(cfg), "--all", "-o", fleet.out()])
    out = capsys.readouterr().out
    assert code == 0
    assert "naming rule site_code_in_name: forbid" in out
    assert "NAMING  EFGH: EFGH-Extra:" in out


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
    settings_audit.main(["--templates-only", "--baseline-controller", "ABCD", "--all", "-o", fleet.out()])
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
    assert "site_code_in_name" in out and "ignore" in out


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
    assert code == 0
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
    assert lines[-4] == f"Report: {fleet.out()}.xlsx"
    assert lines[-1] == "Audit complete: no findings. Exit status 0."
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


def test_findings_in_either_part_exit_zero(fleet, capsys):
    a, b = two_matching(fleet)
    b.add("EFGH-Extra")
    assert combined(fleet) == 0
    out = capsys.readouterr().out
    assert "Naming 0" in out and "Extra 1" in out
    only = ["--templates-only", "--baseline-controller", "ABCD", "--all", "-o", fleet.out("only")]
    assert settings_audit.main(only) == 0


def test_a_settings_finding_alone_is_reported_and_exits_zero(fleet, capsys):
    two_matching(fleet)
    fleet.deployments["EFGH"] = Deployment("3.1.6", "gid-EFGH", wired=False)
    code = combined(fleet)
    out = capsys.readouterr().out
    assert code == 0
    assert out.splitlines()[-1] == (
        "Audit complete: 1 finding reported (see the Failures and Template failures sheets "
        "of the report). Exit status 0."
    )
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


# --- one login per controller and run -----------------------------------------------------


def counting_login(fleet, monkeypatch, fail=()):
    logins = []

    def login(controller):
        logins.append(controller.name)
        if controller.name in fail:
            raise Exception("Failed to obtain token: refused")
        return TOKEN

    monkeypatch.setattr(settings_audit, "get_token", login)
    return logins


def test_settings_and_templates_share_one_login_per_controller(fleet, monkeypatch, capsys):
    a, b = two_matching(fleet)
    logins = counting_login(fleet, monkeypatch)
    assert combined(fleet) == 0
    assert sorted(logins) == ["ABCD", "EFGH"]
    assert any("/template-programmer/" in path for path, _ in a.calls)
    assert fleet.deployments["ABCD"].calls and fleet.deployments["EFGH"].calls
    out = capsys.readouterr().out
    assert "Comparing 1 controller(s) with baseline ABCD" in out
    assert "CLI templates: baseline controller ABCD" in out


def test_each_part_alone_logs_in_once_per_controller(fleet, monkeypatch):
    two_matching(fleet)
    logins = counting_login(fleet, monkeypatch)
    assert settings_audit.main(
        ["--baseline-controller", "ABCD", "--all", "--delay", "0", "-o", fleet.out()]
    ) == 0
    assert sorted(logins) == ["ABCD", "EFGH"]
    logins.clear()
    assert settings_audit.main(
        ["--templates-only", "--baseline-controller", "ABCD", "--all", "-o", fleet.out("only")]
    ) == 0
    assert sorted(logins) == ["ABCD", "EFGH"]


def test_a_failed_login_is_not_retried_by_the_second_part(fleet, monkeypatch, capsys):
    two_matching(fleet)
    fleet.add("IJKL").add("Access")
    logins = counting_login(fleet, monkeypatch, fail=("IJKL",))
    assert combined(fleet) == 0
    assert sorted(logins) == ["ABCD", "EFGH", "IJKL"]
    assert capsys.readouterr().out.count("IJKL: login failed: Failed to obtain token: refused") >= 2


def test_a_401_refreshes_the_shared_token_for_both_parts(fleet, monkeypatch):
    import requests

    two_matching(fleet)
    issued = []

    def login(controller):
        issued.append(controller.name)
        return f"stale-{controller.name}" if issued.count(controller.name) == 1 else f"fresh-{controller.name}"

    monkeypatch.setattr(settings_audit, "get_token", login)
    seen = []
    route = requests.get

    def expiring(url, headers=None, **kwargs):
        token = headers["X-Auth-Token"]
        if "/template-programmer/" in url:
            seen.append(token)
            if token.startswith("stale-"):
                return Reply({}, 401)
        return route(url, headers=headers, **kwargs)

    monkeypatch.setattr(requests, "get", expiring)
    assert combined(fleet) == 0
    assert sorted(issued) == ["ABCD", "ABCD", "EFGH", "EFGH"]
    assert seen.count("stale-ABCD") == 1 and seen.count("stale-EFGH") == 1
    assert all(t.startswith("fresh-") for t in seen if not t.startswith("stale-"))


# --- the console says when a session is reused ----------------------------------------------


def lines_about(out, controller):
    return [line.strip() for line in out.splitlines() if line.startswith(f"  {controller}: ")]


def test_a_login_is_announced_once_per_controller_and_the_templates_reuse_it(fleet, monkeypatch, capsys):
    two_matching(fleet)
    counting_login(fleet, monkeypatch)
    assert combined(fleet) == 0
    out = capsys.readouterr().out
    for code in ("ABCD", "EFGH"):
        about = lines_about(out, code)
        assert [l for l in about if "logging in" in l] == [f"{code}: logging in"]
        assert [l for l in about if "existing session" in l] == [
            f"{code}: using the existing session to read templates"
        ]
        assert next(i for i, l in enumerate(about) if "logging in" in l) < next(
            i for i, l in enumerate(about) if "existing session" in l
        )
    assert TOKEN not in out


def test_a_templates_only_run_announces_its_own_login(fleet, monkeypatch, capsys):
    two_matching(fleet)
    counting_login(fleet, monkeypatch)
    run_templates_only = ["--templates-only", "--baseline-controller", "ABCD", "--all", "-o", fleet.out()]
    assert settings_audit.main(run_templates_only) == 0
    out = capsys.readouterr().out
    assert out.count("logging in") == 2 and "existing session" not in out


def test_a_failed_login_is_reported_once_and_the_second_phase_says_it_was_not_retried(
    fleet, monkeypatch, capsys
):
    two_matching(fleet)
    fleet.add("IJKL").add("Access")
    counting_login(fleet, monkeypatch, fail=("IJKL",))
    assert combined(fleet) == 0
    about = lines_about(capsys.readouterr().out, "IJKL")
    assert [l for l in about if "logging in" in l] == ["IJKL: logging in"]
    assert [l for l in about if l.startswith("IJKL: login failed:")] == [
        "IJKL: login failed: Failed to obtain token: refused"
    ]
    assert ["IJKL: login failed earlier in this run; not retried"] == [
        l for l in about if "earlier in this run" in l
    ]


# --- the real login function, counted at the HTTP layer ----------------------------------------


@pytest.fixture
def auth_requests(fleet, monkeypatch):
    """The real auth.get_token with its POST counted; returns the list of controller hosts."""
    import requests
    from urllib.parse import urlparse

    import auth

    posts = []

    class TokenReply:
        text = '{"Token": "' + TOKEN + '"}'

        def raise_for_status(self):
            return None

    def request(method, url, **kwargs):
        posts.append((method, urlparse(url).hostname.split(".")[0].upper()))
        return TokenReply()

    monkeypatch.setattr(requests, "request", request)
    monkeypatch.setattr(settings_audit, "get_token", auth.get_token)
    return posts


def test_one_authentication_request_per_controller_for_settings_and_templates(fleet, auth_requests, capsys):
    two_matching(fleet)
    assert combined(fleet) == 0
    assert sorted(auth_requests) == [("POST", "ABCD"), ("POST", "EFGH")]
    assert any("/template-programmer/" in path for path in
               (p for server in fleet.servers.values() for p, _ in server.calls))
    assert TOKEN not in capsys.readouterr().out


def test_the_menu_runs_one_audit_with_one_authentication_per_controller(fleet, auth_requests, monkeypatch, capsys):
    import menu

    two_matching(fleet)
    monkeypatch.chdir(fleet.tmp_path)
    calls = []

    def runner(module, argv):
        calls.append((module, list(argv)))
        return menu.default_runner(module, argv)

    # Controller audit → Run → baseline ABCD → Settings and templates → project default
    feed = iter(["7", "1", "1", "3", "", "", "q"])
    output = []
    code = menu.run_menu(input_fn=lambda prompt="": next(feed), output_fn=output.append, runner=runner)
    assert code == 0
    assert calls == [("settings_audit", ["--baseline-controller", "ABCD", "--all", "--templates"])]
    assert sorted(auth_requests) == [("POST", "ABCD"), ("POST", "EFGH")]
