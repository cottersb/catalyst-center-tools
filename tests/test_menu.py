"""Menu prompts, argv, and the controllers.env location checklist."""

import os
import time
from pathlib import Path

import pytest

import config
import menu
from check_cdp_isis import build_parser as cdp_parser
from power_report import build_parser as power_parser
from run_commands import build_parser as commands_parser
from update_buildings import build_parser as buildings_parser

DAY = 86400


QUIT = "q"
BACK = "b"


def scripted(lines):
    """Return an input function that yields lines and records prompts."""
    remaining = list(lines)
    prompts = []

    def _input(prompt=""):
        prompts.append(prompt)
        if not remaining:
            raise EOFError
        return remaining.pop(0)

    _input.prompts = prompts
    _input.remaining = remaining
    return _input


def run_menu(lines, runner, *, auto_clean=False):
    output = []
    feed = scripted(lines)
    code = menu.run_menu(
        input_fn=feed,
        output_fn=output.append,
        runner=runner,
        auto_clean=auto_clean,
    )
    return code, output, feed


def _touch_report(path, *, age_days):
    path = Path(path)
    path.write_text("report\n", encoding="utf-8")
    when = time.time() - (age_days * DAY)
    os.utime(path, (when, when))
    return path


def recording_runner():
    calls = []

    def _run(module_name, argv):
        calls.append((module_name, list(argv)))
        return 0

    return calls, _run


def write_controllers(path, names, project=None):
    blocks = []
    for index, name in enumerate(names, start=1):
        lines = [
            f"NAME={name}",
            f"CATALYST_IP=10.0.0.{index}",
            "CATALYST_USERNAME=admin",
            "CATALYST_PASSWORD=change-me",
        ]
        if project:
            lines.append(f"TEMPLATE_PROJECT={project}")
        blocks.append("\n".join(lines))
    path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")


def use_locations(monkeypatch, path):
    monkeypatch.setenv("CATALYST_CONTROLLERS_FILE", str(path))


def test_quit_runs_nothing():
    calls, runner = recording_runner()
    code, _output, feed = run_menu([QUIT], runner)
    assert code == 0
    assert calls == []
    assert feed.remaining == []


def test_bad_menu_number_asks_again():
    calls, runner = recording_runner()
    code, output, feed = run_menu(["nope", QUIT], runner)
    assert code == 0
    assert calls == []
    assert "Enter a number from the list, or q to quit." in output
    assert feed.remaining == []


def test_letter_other_than_b_or_q_reprompts():
    calls, runner = recording_runner()
    code, output, feed = run_menu(["h", "x", QUIT], runner)
    assert code == 0
    assert calls == []
    assert output.count("Enter a number from the list, or q to quit.") == 2
    assert feed.remaining == []


def test_view_options_does_not_run():
    calls, runner = recording_runner()
    code, output, feed = run_menu(["6", "2", BACK, QUIT], runner)
    assert code == 0
    assert calls == []
    assert "The token is printed." in output
    assert "Options" in output
    text = "\n".join(output)
    assert "  b. Back" in text
    assert "  q. Quit" in text
    assert "  4. Back" not in text
    assert "  4. Quit" not in text
    assert feed.remaining == []


@pytest.mark.parametrize(
    "choice,module,argv",
    [
        ("1", "run_commands", []),
        ("2", "check_cdp_isis", []),
        ("3", "check_redundancy", []),
        ("4", "power_report", []),
        ("5", "update_buildings", ["export", "-o", "buildings_current.csv"]),
        ("6", "get_token", []),
        ("9", "cleanup_reports", []),
    ],
)
def test_run_uses_cli_defaults(choice, module, argv):
    calls, runner = recording_runner()
    code, _output, feed = run_menu([choice, "1", "", QUIT], runner)
    assert code == 0
    assert calls == [(module, argv)]
    assert feed.remaining == []


def test_cleanup_reports_advanced_apply(tmp_path):
    calls, runner = recording_runner()
    # 9 Clean old reports → Advanced → days 14 → directory tmp → delete y → confirm y
    code, _output, feed = run_menu(
        ["9", "3", "14", str(tmp_path), "y", "y", "", QUIT],
        runner,
    )
    assert code == 0
    assert calls == [(
        "cleanup_reports",
        ["--days", "14", "--dir", str(tmp_path), "--apply"],
    )]
    assert any("permanently delete" in prompt for prompt in feed.prompts)
    assert feed.remaining == []


def test_auto_clean_prompt_default_n_leaves_files(tmp_path, monkeypatch):
    old = _touch_report(tmp_path / "controller_audit_20250101_120000.xlsx", age_days=40)
    recent = _touch_report(tmp_path / "controller_audit_20260301_120000.xlsx", age_days=1)
    monkeypatch.chdir(tmp_path)
    calls, runner = recording_runner()
    code, output, feed = run_menu(["", QUIT], runner, auto_clean=True)
    assert code == 0
    assert calls == []
    text = "\n".join(output)
    assert old.name in text and recent.name in text
    assert "Would remove:" in text and "Would keep:" in text
    assert any("Clean old reports now?" in prompt for prompt in feed.prompts)
    assert old.is_file() and recent.is_file()
    assert feed.remaining == []


def test_auto_clean_y_deletes_eligible_files(tmp_path, monkeypatch):
    old = _touch_report(tmp_path / "controller_audit_20250101_120000.xlsx", age_days=40)
    recent = _touch_report(tmp_path / "controller_audit_20260301_120000.xlsx", age_days=1)
    monkeypatch.chdir(tmp_path)
    calls, runner = recording_runner()
    code, output, feed = run_menu(["y", QUIT], runner, auto_clean=True)
    assert code == 0
    assert calls == []
    assert not old.exists()
    assert recent.is_file()
    assert "Deleted 1 file(s)." in "\n".join(output)
    assert feed.remaining == []


def test_auto_clean_a_writes_env_and_deletes(tmp_path, monkeypatch):
    old = _touch_report(tmp_path / "site_audit_20250101_120000.xlsx", age_days=50)
    recent = _touch_report(tmp_path / "site_audit_20260301_120000.xlsx", age_days=2)
    env_path = tmp_path / ".env"
    env_path.write_text("CATALYST_IP=10.1.1.1\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        config,
        "env_file_path",
        lambda path=None, *, for_write=False: Path(path) if path is not None else env_path,
    )
    calls, runner = recording_runner()
    code, output, feed = run_menu(["a", QUIT], runner, auto_clean=True)
    assert code == 0
    assert calls == []
    assert not old.exists()
    assert recent.is_file()
    text = env_path.read_text(encoding="utf-8")
    assert "CATALYST_IP=10.1.1.1" in text
    assert "CLEAN_REPORTS_ALWAYS=1" in text
    assert "Saved CLEAN_REPORTS_ALWAYS=1" in "\n".join(output)
    assert feed.remaining == []


def test_auto_clean_always_pref_skips_prompt(tmp_path, monkeypatch):
    old = _touch_report(tmp_path / "redundancy_20250101_120000_summary.csv", age_days=45)
    recent = _touch_report(tmp_path / "redundancy_20260301_120000_summary.csv", age_days=1)
    env_path = tmp_path / ".env"
    env_path.write_text("CLEAN_REPORTS_ALWAYS=1\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        config,
        "env_file_path",
        lambda path=None, *, for_write=False: Path(path) if path is not None else env_path,
    )
    monkeypatch.delenv("CLEAN_REPORTS_ALWAYS", raising=False)
    calls, runner = recording_runner()
    code, output, feed = run_menu([QUIT], runner, auto_clean=True)
    assert code == 0
    assert calls == []
    assert not old.exists()
    assert recent.is_file()
    assert "CLEAN_REPORTS_ALWAYS is set; cleaning now." in "\n".join(output)
    assert not any("Clean old reports now?" in prompt for prompt in feed.prompts)
    assert feed.remaining == []


def test_cleanup_menu_clears_always_preference(tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    env_path.write_text("CATALYST_IP=10.1.1.1\nCLEAN_REPORTS_ALWAYS=1\n", encoding="utf-8")
    monkeypatch.setattr(
        config,
        "env_file_path",
        lambda path=None, *, for_write=False: Path(path) if path is not None else env_path,
    )
    config._load_env_file(env_path)
    calls, runner = recording_runner()
    # 9 → Run → clear always y → pause → quit
    code, output, feed = run_menu(["9", "1", "y", "", QUIT], runner)
    assert code == 0
    assert calls == [("cleanup_reports", [])]
    text = env_path.read_text(encoding="utf-8")
    assert "CLEAN_REPORTS_ALWAYS" not in text
    assert "CATALYST_IP=10.1.1.1" in text
    assert "Cleared CLEAN_REPORTS_ALWAYS" in "\n".join(output)
    assert feed.remaining == []


def test_several_controllers_all(monkeypatch, tmp_path):
    path = tmp_path / "controllers.env"
    write_controllers(path, ["site_a", "site_b", "site_c"])
    use_locations(monkeypatch, path)
    calls, runner = recording_runner()
    code, output, feed = run_menu(["4", "1", "1", "", QUIT], runner)
    assert code == 0
    assert calls == [("power_report", ["--all"])]
    text = "\n".join(output)
    assert "Configured locations: site_a, site_b, site_c" in text
    assert "All locations" in text
    args = power_parser().parse_args(calls[0][1])
    assert args.all is True
    assert args.controller is None
    assert feed.remaining == []


def test_several_controllers_checkbox(monkeypatch, tmp_path):
    path = tmp_path / "controllers.env"
    write_controllers(path, ["site_a", "site_b", "site_c"])
    use_locations(monkeypatch, path)
    calls, runner = recording_runner()
    code, output, feed = run_menu(["4", "1", "2", "1,3", "", QUIT], runner)
    assert code == 0
    assert calls == [(
        "power_report",
        ["--controller", "site_a", "--controller", "site_c"],
    )]
    text = "\n".join(output)
    assert "Select locations" in text
    assert "site_a" in text and "site_c" in text
    args = power_parser().parse_args(calls[0][1])
    assert args.controller == ["site_a", "site_c"]
    assert args.all is False
    assert feed.remaining == []


def test_buildings_asks_for_one_location_and_never_all(monkeypatch, tmp_path):
    path = tmp_path / "controllers.env"
    write_controllers(path, ["site_a", "site_b", "site_c"])
    use_locations(monkeypatch, path)
    calls, runner = recording_runner()
    code, output, feed = run_menu(["5", "1", "2", "", QUIT], runner)
    assert code == 0
    argv = ["export", "-o", "buildings_current.csv", "--controller", "site_b"]
    assert calls == [("update_buildings", argv)]
    text = "\n".join(output)
    assert "All locations" not in text
    assert "--all" not in text
    args = buildings_parser().parse_args(argv)
    assert args.command == "export"
    assert args.controller == ["site_b"]
    assert feed.remaining == []


def test_advanced_cdp_markers_and_no_retry():
    calls, runner = recording_runner()
    lines = ["2", "3", "1,2,3,4,5", "", "", "", "", "2", "y", "", QUIT]
    code, output, feed = run_menu(lines, runner)
    assert code == 0
    argv = ["--markers", "EN,IN,CP,BN,DS", "--no-retry"]
    assert calls == [("check_cdp_isis", argv)]
    args = cdp_parser().parse_args(argv)
    assert args.markers == "EN,IN,CP,BN,DS"
    assert args.no_retry is True
    assert "python check_cdp_isis.py --markers EN,IN,CP,BN,DS --no-retry" in output
    assert feed.remaining == []


def test_commands_file_and_typed_commands(tmp_path):
    commands_file = tmp_path / "commands.txt"
    commands_file.write_text("show clock\n", encoding="utf-8")
    calls, runner = recording_runner()
    lines = [
        "1",
        "3",
        "show version",
        "show ip interface brief",
        "",
        str(commands_file),
        "",
        "",
        "",
        "",
        "",
        "",
        "y",
        "",
        QUIT,
    ]
    code, _output, feed = run_menu(lines, runner)
    assert code == 0
    argv = [
        "show version",
        "show ip interface brief",
        "-f",
        str(commands_file),
    ]
    assert calls == [("run_commands", argv)]
    args = commands_parser().parse_args(argv)
    assert args.commands == ["show version", "show ip interface brief"]
    assert args.commands_file == str(commands_file)
    assert feed.remaining == []


def test_missing_commands_file_asks_again(tmp_path):
    commands_file = tmp_path / "commands.txt"
    commands_file.write_text("show clock\n", encoding="utf-8")
    calls, runner = recording_runner()
    lines = [
        "1",
        "3",
        "",
        str(tmp_path / "missing.txt"),
        str(commands_file),
        "",
        "",
        "",
        "",
        "",
        "",
        "n",
        BACK,
        QUIT,
    ]
    code, output, feed = run_menu(lines, runner)
    assert code == 0
    assert calls == []
    assert "File not found:" in "\n".join(output)
    assert feed.remaining == []


def test_bad_integer_asks_again():
    calls, runner = recording_runner()
    lines = ["4", "3", "", "nope", "30", "", "n", BACK, QUIT]
    code, output, feed = run_menu(lines, runner)
    assert code == 0
    assert calls == []
    assert "Enter a number." in output
    assert "python power_report.py --timeout 30" in output
    assert feed.prompts.count("Timeout seconds [600]: ") == 2
    assert feed.remaining == []


def test_apply_without_commit_skips_write_confirmation(tmp_path):
    csv_path = tmp_path / "buildings.csv"
    csv_path.write_text("site_id\n", encoding="utf-8")
    calls, runner = recording_runner()
    lines = ["5", "3", "2", str(csv_path), "", "y", "", QUIT]
    code, _output, feed = run_menu(lines, runner)
    assert code == 0
    argv = ["apply", "-i", str(csv_path)]
    assert calls == [("update_buildings", argv)]
    args = buildings_parser().parse_args(argv)
    assert args.command == "apply"
    assert args.commit is False
    assert not any("This will update sites" in prompt for prompt in feed.prompts)
    assert feed.remaining == []


def test_apply_commit_runs_only_after_yes(monkeypatch, tmp_path):
    monkeypatch.setenv("CATALYST_CONTROLLERS_FILE", str(tmp_path / "missing.env"))
    monkeypatch.setenv("CATALYST_IP", "10.9.9.9")
    csv_path = tmp_path / "buildings.csv"
    csv_path.write_text("site_id\n", encoding="utf-8")
    calls, runner = recording_runner()
    lines = ["5", "3", "2", str(csv_path), "1", "y", "y", "", QUIT]
    code, _output, feed = run_menu(lines, runner)
    assert code == 0
    argv = ["apply", "-i", str(csv_path), "--commit"]
    assert calls == [("update_buildings", argv)]
    args = buildings_parser().parse_args(argv)
    assert args.commit is True
    assert any(
        prompt == "This will update sites on 10.9.9.9. Continue? [y/N]: "
        for prompt in feed.prompts
    )
    assert feed.remaining == []


def test_apply_commit_decline_does_not_run(monkeypatch, tmp_path):
    monkeypatch.setenv("CATALYST_CONTROLLERS_FILE", str(tmp_path / "missing.env"))
    monkeypatch.setenv("CATALYST_IP", "10.9.9.9")
    csv_path = tmp_path / "buildings.csv"
    csv_path.write_text("site_id\n", encoding="utf-8")
    calls, runner = recording_runner()
    lines = ["5", "3", "2", str(csv_path), "1", "n", BACK, QUIT]
    code, output, feed = run_menu(lines, runner)
    assert code == 0
    assert calls == []
    assert "Not started." in output
    assert not any(prompt.startswith("Run this?") for prompt in feed.prompts)
    assert feed.remaining == []


def test_controllers_file_error_does_not_start(monkeypatch, tmp_path):
    path = tmp_path / "controllers.env"
    path.write_text("NAME=site_a\nCATALYST_IP=10.1.1.1\n", encoding="utf-8")
    use_locations(monkeypatch, path)
    calls, runner = recording_runner()
    code, output, feed = run_menu(["4", "1", BACK, QUIT], runner)
    assert code == 0
    assert calls == []
    text = "\n".join(output)
    assert "Error:" in text
    assert "site_a" in text
    assert "change-me" not in text
    assert feed.remaining == []


# --- settings audit tools ----------------------------------------------------------------


def audit_args(argv):
    import settings_audit

    return settings_audit.build_parser().parse_args(argv)


def site_args(argv):
    import site_audit

    return site_audit.build_parser().parse_args(argv)


def three_locations(monkeypatch, tmp_path):
    path = tmp_path / "controllers.env"
    write_controllers(path, ["controller_a", "controller_b", "controller_c"])
    use_locations(monkeypatch, path)


COMPARE, SITES_AUDIT = "7", "8"


def test_audit_tools_are_listed_after_the_existing_ones():
    titles = [tool["title"] for tool in menu.TOOLS]
    assert titles[6:8] == ["Controller audit", "Site audit"]
    assert titles[8] == "Clean old reports"
    assert titles[:6][-1] == "Get token"


def test_controller_comparison_run_asks_for_the_baseline(monkeypatch, tmp_path):
    three_locations(monkeypatch, tmp_path)
    calls, runner = recording_runner()
    # baseline controller_b, scope Settings only
    code, output, feed = run_menu([COMPARE, "1", "2", "1", "", QUIT], runner)
    assert code == 0
    assert calls == [("settings_audit", ["--baseline-controller", "controller_b", "--all"])]
    text = "\n".join(output)
    assert "Baseline controller (the reference)" in text
    assert "What to audit" in text
    assert "Settings only" in text
    assert "python settings_audit.py --baseline-controller controller_b --all" in text
    args = audit_args(calls[0][1])
    assert args.baseline_controller == "controller_b" and args.all and not args.templates
    assert feed.remaining == []


def test_controller_comparison_advanced_options(monkeypatch, tmp_path):
    three_locations(monkeypatch, tmp_path)
    cfg = tmp_path / "audit.json"
    cfg.write_text("{}")
    calls, runner = recording_runner()
    # list-settings no; baseline a; choose controllers → c; config; scope Settings only
    lines = [COMPARE, "3", "", "", "1", "2", "2", str(cfg), "1", "", "", "", "audit_out", "", "", QUIT]
    code, output, feed = run_menu(lines, runner)
    assert code == 0
    assert calls == [(
        "settings_audit",
        ["--baseline-controller", "controller_a", "--controller", "controller_c",
         "--config", str(cfg), "-o", "audit_out"],
    )]
    args = audit_args(calls[0][1])
    assert args.controller == ["controller_c"] and args.output == "audit_out"
    assert "Controllers to compare with controller_a" in "\n".join(output)
    assert "What to audit" in "\n".join(output)
    assert feed.remaining == []


def test_controller_comparison_advanced_all_others(monkeypatch, tmp_path):
    three_locations(monkeypatch, tmp_path)
    calls, runner = recording_runner()
    # baseline c; All other; no config; scope Settings only
    run_menu([COMPARE, "3", "", "", "3", "1", "", "1", "", "", "", "", "", QUIT], runner)
    assert calls == [("settings_audit", ["--baseline-controller", "controller_c", "--all"])]


def test_controller_comparison_needs_two_controllers():
    calls, runner = recording_runner()
    code, output, feed = run_menu([COMPARE, "1", BACK, QUIT], runner)
    assert code == 0
    assert calls == []
    assert any("needs at least two controllers" in line for line in output)
    assert feed.remaining == []


def test_site_audit_run_asks_for_the_baseline_site():
    calls, runner = recording_runner()
    code, output, feed = run_menu([SITES_AUDIT, "1", "", "Global/site_a", "", QUIT], runner)
    assert code == 0
    assert "A value is required." in output
    assert calls == [("site_audit", ["--baseline", "Global/site_a"])]
    args = site_args(calls[0][1])
    assert args.baseline == "Global/site_a"
    assert feed.remaining == []


def test_site_audit_advanced_options():
    calls, runner = recording_runner()
    lines = [SITES_AUDIT, "3", "", "", "Global/site_a", "Global/Area/*", "", "1,2", "", "", "", "out1", "", "", QUIT]
    code, output, feed = run_menu(lines, runner)
    assert code == 0
    assert calls == [(
        "site_audit",
        ["--baseline", "Global/site_a", "--site", "Global/Area/*",
         "--type", "area", "--type", "building", "-o", "out1"],
    )]
    args = site_args(calls[0][1])
    assert args.site == ["Global/Area/*"] and args.types == ["area", "building"]
    assert feed.remaining == []


def test_site_audit_advanced_with_a_config_file_can_leave_the_baseline_blank(tmp_path):
    cfg = tmp_path / "audit.json"
    cfg.write_text("{}")
    calls, runner = recording_runner()
    lines = [SITES_AUDIT, "3", "", str(cfg), "", "", "", "", "", "", "", "", "", QUIT]
    run_menu(lines, runner)
    assert calls == [("site_audit", ["--config", str(cfg)])]


def test_site_audit_with_several_locations_offers_all_or_a_choice(monkeypatch, tmp_path):
    three_locations(monkeypatch, tmp_path)
    calls, runner = recording_runner()
    run_menu([SITES_AUDIT, "1", "Global/site_a", "1", "", QUIT], runner)
    assert calls == [("site_audit", ["--baseline", "Global/site_a", "--all"])]


@pytest.mark.parametrize("tool", [COMPARE, SITES_AUDIT])
def test_audit_view_options_do_not_run(tool):
    calls, runner = recording_runner()
    code, output, feed = run_menu([tool, "2", BACK, QUIT], runner)
    assert calls == []
    text = "\n".join(output)
    assert "Read-only" in text and "output — base file name" in text
    assert feed.remaining == []


def test_controller_audit_view_site_code_flagging_is_opt_in():
    """View must not list site-code-in-name as a default finding category."""
    tool = next(entry for entry in menu.TOOLS if entry["title"] == "Controller audit")
    text = "\n".join(tool["view"])
    assert "names containing the site code" not in text
    assert "opt-in via template_naming" in text
    assert "off by default" in text


def test_menu_markers_match_tool_defaults():
    import check_cdp_isis
    import check_redundancy

    assert menu.CDP_MARKERS == tuple(
        marker.strip("-") for marker in check_cdp_isis.DEFAULT_MARKERS
    )
    assert menu.REDUNDANCY_MARKERS == check_redundancy.AUDIT_ROLES


# --- templates, an option of the controller audit ----------------------------------------


def test_controller_audit_run_settings_only_skips_templates(monkeypatch, tmp_path):
    three_locations(monkeypatch, tmp_path)
    calls, runner = recording_runner()
    run_menu([COMPARE, "1", "1", "1", "", QUIT], runner)
    assert calls == [("settings_audit", ["--baseline-controller", "controller_a", "--all"])]


def test_controller_audit_run_settings_and_templates_asks_for_a_project(monkeypatch, tmp_path):
    three_locations(monkeypatch, tmp_path)
    calls, runner = recording_runner()
    # baseline b; scope Settings and templates; project
    lines = [COMPARE, "1", "2", "3", "Example Project", "", "", QUIT]
    code, output, feed = run_menu(lines, runner)
    assert code == 0
    assert calls == [(
        "settings_audit",
        ["--baseline-controller", "controller_b", "--all", "--templates", "--project", "Example Project"],
    )]
    text = "\n".join(output)
    assert "No TEMPLATE_PROJECT in controllers.env for: controller_a, controller_b, controller_c." in text
    assert "Also audit the CLI templates" not in text
    assert "python settings_audit.py --baseline-controller controller_b --all --templates" in text
    args = audit_args(calls[0][1])
    assert args.templates and args.projects == ["Example Project"] and not args.templates_only
    assert feed.remaining == []


def test_controller_audit_run_templates_only(monkeypatch, tmp_path):
    path = tmp_path / "controllers.env"
    write_controllers(path, ["controller_a", "controller_b"], project="Example Project")
    use_locations(monkeypatch, path)
    calls, runner = recording_runner()
    run_menu([COMPARE, "1", "1", "2", "", "", QUIT], runner)
    assert calls == [(
        "settings_audit",
        ["--baseline-controller", "controller_a", "--all", "--templates-only"],
    )]
    assert audit_args(calls[0][1]).templates_only


def test_controller_audit_templates_use_the_projects_in_controllers_env(monkeypatch, tmp_path):
    path = tmp_path / "controllers.env"
    write_controllers(path, ["controller_a", "controller_b"], project="Example Project")
    use_locations(monkeypatch, path)
    calls, runner = recording_runner()
    code, output, feed = run_menu([COMPARE, "1", "1", "3", "", "", QUIT], runner)
    assert calls == [("settings_audit", ["--baseline-controller", "controller_a", "--all", "--templates"])]
    assert not any("No TEMPLATE_PROJECT" in line for line in output)
    assert feed.remaining == []


def test_controller_audit_templates_ask_again_until_a_project_is_given(monkeypatch, tmp_path):
    three_locations(monkeypatch, tmp_path)
    calls, runner = recording_runner()
    lines = [COMPARE, "1", "1", "3", "", "Project_A", "Project_B", "", "", QUIT]
    code, output, feed = run_menu(lines, runner)
    assert "A project name is required." in output
    assert calls == [(
        "settings_audit",
        ["--baseline-controller", "controller_a", "--all", "--templates",
         "--project", "Project_A", "--project", "Project_B"],
    )]
    assert feed.remaining == []


def test_controller_audit_advanced_templates(monkeypatch, tmp_path):
    three_locations(monkeypatch, tmp_path)
    cfg = tmp_path / "audit.json"
    cfg.write_text("{}")
    calls, runner = recording_runner()
    # scope Settings and templates (3); pair-renames Enter keeps default Y
    lines = [
        COMPARE, "3", "", "", "1", "2", "2", str(cfg), "3", "", "P1", "P2", "", "15",
        "", "", "", "out", "", "", QUIT,
    ]
    code, output, feed = run_menu(lines, runner)
    assert calls == [(
        "settings_audit",
        ["--baseline-controller", "controller_a", "--controller", "controller_c", "--config", str(cfg),
         "--templates", "--project", "P1", "--project", "P2", "--max-diff-lines", "15", "--pair-renames",
         "-o", "out"],
    )]
    args = audit_args(calls[0][1])
    assert args.templates and not args.templates_only and args.max_diff_lines == 15 and args.pair_renames
    assert args.controller == ["controller_c"] and args.projects == ["P1", "P2"]
    assert feed.remaining == []
    text = "\n".join(output)
    assert "Also audit the CLI templates" not in text
    assert "Skip the settings checks" not in text
    assert any(
        p.startswith("Also compare the content of templates that look renamed? [Y/n]:")
        for p in feed.prompts
    )


def test_controller_audit_advanced_templates_only(monkeypatch, tmp_path):
    path = tmp_path / "controllers.env"
    write_controllers(path, ["controller_a", "controller_b"], project="Example Project")
    use_locations(monkeypatch, path)
    calls, runner = recording_runner()
    # scope Templates only (2); pair-renames default Y via Enter
    lines = [COMPARE, "3", "", "", "1", "1", "", "2", "", "", "", "", "", "", "", "", QUIT]
    run_menu(lines, runner)
    assert calls == [(
        "settings_audit",
        ["--baseline-controller", "controller_a", "--all", "--templates-only", "--pair-renames"],
    )]
    assert audit_args(calls[0][1]).templates_only
    assert audit_args(calls[0][1]).pair_renames


def test_controller_audit_advanced_pair_renames_can_be_declined(monkeypatch, tmp_path):
    path = tmp_path / "controllers.env"
    write_controllers(path, ["controller_a", "controller_b"], project="Example Project")
    use_locations(monkeypatch, path)
    calls, runner = recording_runner()
    lines = [COMPARE, "3", "", "", "1", "1", "", "3", "n", "", "", "", "", "", "", "", "", QUIT]
    run_menu(lines, runner)
    assert calls == [(
        "settings_audit",
        ["--baseline-controller", "controller_a", "--all", "--templates"],
    )]
    assert not audit_args(calls[0][1]).pair_renames


def test_controller_audit_advanced_config_file_can_leave_the_project_blank(monkeypatch, tmp_path):
    three_locations(monkeypatch, tmp_path)
    cfg = tmp_path / "audit.json"
    cfg.write_text("{}")
    calls, runner = recording_runner()
    # scope Settings and templates; pair-renames Enter; blank project OK with config
    run_menu(
        [COMPARE, "3", "", "", "1", "1", str(cfg), "3", "", "", "", "", "", "", "", "", QUIT],
        runner,
    )
    assert calls == [(
        "settings_audit",
        [
            "--baseline-controller", "controller_a", "--all", "--config", str(cfg),
            "--templates", "--pair-renames",
        ],
    )]


def test_audit_advanced_options_cover_pacing(monkeypatch, tmp_path):
    three_locations(monkeypatch, tmp_path)
    calls, runner = recording_runner()
    lines = [COMPARE, "3", "", "", "1", "1", "", "1", "0.5", "5", "90", "", "", "", QUIT]
    run_menu(lines, runner)
    assert calls == [("settings_audit", [
        "--baseline-controller", "controller_a", "--all",
        "--delay", "0.5", "--retries", "5", "--timeout", "90",
    ])]
    args = audit_args(calls[0][1])
    assert (args.delay, args.retries, args.timeout) == (0.5, 5, 90)

    calls.clear()
    run_menu([SITES_AUDIT, "3", "", "", "Global/site_a", "", "", "0", "", "", "", "1", "", "", QUIT], runner)
    assert calls == [("site_audit", ["--baseline", "Global/site_a", "--delay", "0", "--all"])]


def test_audit_advanced_can_only_list_what_is_checked(tmp_path):
    cfg = tmp_path / "audit.json"
    cfg.write_text("{}")
    calls, runner = recording_runner()
    code, _output, feed = run_menu([COMPARE, "3", "y", str(cfg), "", "", QUIT], runner)
    assert calls == [("settings_audit", ["--list-settings", "--config", str(cfg)])]
    assert audit_args(calls[0][1]).list_settings

    calls.clear()
    run_menu([SITES_AUDIT, "3", "y", "", "", "", QUIT], runner)
    assert calls == [("site_audit", ["--list-settings"])]
    assert site_args(calls[0][1]).list_settings
