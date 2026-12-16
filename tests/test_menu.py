"""Menu prompts, argv, and the controllers.env location checklist."""

import pytest

import menu
from check_cdp_isis import build_parser as cdp_parser
from check_redundancy import build_parser as redundancy_parser
from power_report import build_parser as power_parser
from run_commands import build_parser as commands_parser
from update_buildings import build_parser as buildings_parser


QUIT = str(len(menu.TOOLS) + 1)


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


def run_menu(lines, runner):
    output = []
    feed = scripted(lines)
    code = menu.run_menu(
        input_fn=feed,
        output_fn=output.append,
        runner=runner,
    )
    return code, output, feed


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
    assert "Enter a number from the list." in output
    assert feed.remaining == []


def test_view_options_does_not_run():
    calls, runner = recording_runner()
    code, output, feed = run_menu(["6", "2", "4", QUIT], runner)
    assert code == 0
    assert calls == []
    assert "The token is printed." in output
    assert "Options" in output
    text = "\n".join(output)
    assert "  4. Back" in text
    assert "b. Back" not in text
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
    ],
)
def test_run_uses_cli_defaults(choice, module, argv):
    calls, runner = recording_runner()
    code, _output, feed = run_menu([choice, "1", "", QUIT], runner)
    assert code == 0
    assert calls == [(module, argv)]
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
    lines = ["2", "3", "1,2,3,4,5", "", "", "", "", "", "2", "y", "", QUIT]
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
        "4",
        QUIT,
    ]
    code, output, feed = run_menu(lines, runner)
    assert code == 0
    assert calls == []
    assert "File not found:" in "\n".join(output)
    assert feed.remaining == []


def test_bad_integer_asks_again():
    calls, runner = recording_runner()
    lines = ["4", "3", "", "nope", "30", "", "n", "4", QUIT]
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
    lines = ["5", "3", "2", str(csv_path), "1", "n", "4", QUIT]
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
    code, output, feed = run_menu(["4", "1", "4", QUIT], runner)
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
    assert titles[6:] == ["Controller audit", "Site audit"]
    assert titles[:6][-1] == "Get token"


def test_controller_comparison_run_asks_for_the_baseline(monkeypatch, tmp_path):
    three_locations(monkeypatch, tmp_path)
    calls, runner = recording_runner()
    code, output, feed = run_menu([COMPARE, "1", "2", "", "", QUIT], runner)
    assert code == 0
    assert calls == [("settings_audit", ["--baseline-controller", "controller_b", "--all"])]
    text = "\n".join(output)
    assert "Baseline controller (the reference)" in text
    assert "python settings_audit.py --baseline-controller controller_b --all" in text
    args = audit_args(calls[0][1])
    assert args.baseline_controller == "controller_b" and args.all and not args.templates
    assert feed.remaining == []


def test_controller_comparison_advanced_options(monkeypatch, tmp_path):
    three_locations(monkeypatch, tmp_path)
    cfg = tmp_path / "audit.json"
    cfg.write_text("{}")
    calls, runner = recording_runner()
    lines = [COMPARE, "3", "", "", "1", "2", "2", str(cfg), "", "", "", "", "", "audit_out", "", "", QUIT]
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
    assert feed.remaining == []


def test_controller_comparison_advanced_all_others(monkeypatch, tmp_path):
    three_locations(monkeypatch, tmp_path)
    calls, runner = recording_runner()
    run_menu([COMPARE, "3", "", "", "3", "1", "", "", "", "", "", "", "", "", QUIT], runner)
    assert calls == [("settings_audit", ["--baseline-controller", "controller_c", "--all"])]


def test_controller_comparison_needs_two_controllers():
    calls, runner = recording_runner()
    code, output, feed = run_menu([COMPARE, "1", "4", QUIT], runner)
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
    lines = [SITES_AUDIT, "3", "", "", "Global/site_a", "Global/Area/*", "", "1,2", "", "", "", "", "out1", "", "", QUIT]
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
    code, output, feed = run_menu([tool, "2", "4", QUIT], runner)
    assert calls == []
    text = "\n".join(output)
    assert "Read-only" in text and "output — base file name" in text
    assert feed.remaining == []


# --- templates, an option of the controller audit ----------------------------------------


def test_controller_audit_run_leaves_templates_off_by_default(monkeypatch, tmp_path):
    three_locations(monkeypatch, tmp_path)
    calls, runner = recording_runner()
    run_menu([COMPARE, "1", "1", "", "", QUIT], runner)
    assert calls == [("settings_audit", ["--baseline-controller", "controller_a", "--all"])]


def test_controller_audit_run_can_add_templates_and_asks_for_a_project(monkeypatch, tmp_path):
    three_locations(monkeypatch, tmp_path)
    calls, runner = recording_runner()
    lines = [COMPARE, "1", "2", "y", "Example Project", "", "", QUIT]
    code, output, feed = run_menu(lines, runner)
    assert code == 0
    assert calls == [(
        "settings_audit",
        ["--baseline-controller", "controller_b", "--all", "--templates", "--project", "Example Project"],
    )]
    text = "\n".join(output)
    assert "No TEMPLATE_PROJECT in controllers.env for: controller_a, controller_b, controller_c." in text
    assert "python settings_audit.py --baseline-controller controller_b --all --templates" in text
    args = audit_args(calls[0][1])
    assert args.templates and args.projects == ["Example Project"] and not args.templates_only
    assert feed.remaining == []


def test_controller_audit_templates_use_the_projects_in_controllers_env(monkeypatch, tmp_path):
    path = tmp_path / "controllers.env"
    write_controllers(path, ["controller_a", "controller_b"], project="Example Project")
    use_locations(monkeypatch, path)
    calls, runner = recording_runner()
    code, output, feed = run_menu([COMPARE, "1", "1", "y", "", "", "", QUIT], runner)
    assert calls == [("settings_audit", ["--baseline-controller", "controller_a", "--all", "--templates"])]
    assert not any("No TEMPLATE_PROJECT" in line for line in output)
    assert feed.remaining == []


def test_controller_audit_templates_ask_again_until_a_project_is_given(monkeypatch, tmp_path):
    three_locations(monkeypatch, tmp_path)
    calls, runner = recording_runner()
    lines = [COMPARE, "1", "1", "y", "", "Project_A", "Project_B", "", "", QUIT]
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
    lines = [COMPARE, "3", "", "", "1", "2", "2", str(cfg), "y", "", "P1", "P2", "", "15", "", "", "", "", "out", "", "", QUIT]
    code, output, feed = run_menu(lines, runner)
    assert calls == [(
        "settings_audit",
        ["--baseline-controller", "controller_a", "--controller", "controller_c", "--config", str(cfg),
         "--templates", "--project", "P1", "--project", "P2", "--max-diff-lines", "15", "-o", "out"],
    )]
    args = audit_args(calls[0][1])
    assert args.templates and not args.templates_only and args.max_diff_lines == 15
    assert args.controller == ["controller_c"] and args.projects == ["P1", "P2"]
    assert feed.remaining == []


def test_controller_audit_advanced_can_skip_the_settings(monkeypatch, tmp_path):
    path = tmp_path / "controllers.env"
    write_controllers(path, ["controller_a", "controller_b"], project="Example Project")
    use_locations(monkeypatch, path)
    calls, runner = recording_runner()
    lines = [COMPARE, "3", "", "", "1", "1", "", "y", "y", "", "", "", "", "", "", "", "", "", QUIT]
    run_menu(lines, runner)
    assert calls == [("settings_audit", ["--baseline-controller", "controller_a", "--all", "--templates-only"])]
    assert audit_args(calls[0][1]).templates_only


def test_controller_audit_advanced_config_file_can_leave_the_project_blank(monkeypatch, tmp_path):
    three_locations(monkeypatch, tmp_path)
    cfg = tmp_path / "audit.json"
    cfg.write_text("{}")
    calls, runner = recording_runner()
    run_menu([COMPARE, "3", "", "", "1", "1", str(cfg), "y", "", "", "", "", "", "", "", "", "", "", "", QUIT], runner)
    assert calls == [(
        "settings_audit",
        ["--baseline-controller", "controller_a", "--all", "--config", str(cfg), "--templates"],
    )]


def test_audit_advanced_options_cover_pacing(monkeypatch, tmp_path):
    three_locations(monkeypatch, tmp_path)
    calls, runner = recording_runner()
    lines = [COMPARE, "3", "", "", "1", "1", "", "", "0.5", "5", "90", "", "", "", "", QUIT]
    run_menu(lines, runner)
    assert calls == [("settings_audit", [
        "--baseline-controller", "controller_a", "--all",
        "--delay", "0.5", "--retries", "5", "--timeout", "90",
    ])]
    args = audit_args(calls[0][1])
    assert (args.delay, args.retries, args.timeout) == (0.5, 5, 90)

    calls.clear()
    run_menu([SITES_AUDIT, "3", "", "", "Global/site_a", "", "", "0", "", "", "", "", "1", "", "", QUIT], runner)
    assert calls == [("site_audit", ["--baseline", "Global/site_a", "--delay", "0", "--all"])]


def test_audit_advanced_can_only_list_what_is_checked(tmp_path):
    cfg = tmp_path / "audit.json"
    cfg.write_text("{}")
    calls, runner = recording_runner()
    code, _output, feed = run_menu([COMPARE, "3", "y", str(cfg), "", "", QUIT], runner)
    assert calls == [("settings_audit", ["--list-settings", "--config", str(cfg)])]
    assert audit_args(calls[0][1]).list_settings

    calls.clear()
    run_menu([COMPARE, "3", "", "y", "", "", "", QUIT], runner)
    assert calls == [("settings_audit", ["--list-naming-rules"])]
    assert audit_args(calls[0][1]).list_naming_rules

    calls.clear()
    run_menu([SITES_AUDIT, "3", "y", "", "", "", QUIT], runner)
    assert calls == [("site_audit", ["--list-settings"])]
    assert site_args(calls[0][1]).list_settings


def test_advanced_audit_forms_offer_fail_on_findings(monkeypatch, tmp_path):
    three_locations(monkeypatch, tmp_path)
    calls, runner = recording_runner()
    _code, output, feed = run_menu([COMPARE, "3", "", "", "1", "1", "", "", "", "", "", "y", "", "", "", QUIT], runner)
    assert calls == [("settings_audit", ["--baseline-controller", "controller_a", "--all", "--fail-on-findings"])]
    assert audit_args(calls[0][1]).fail_on_findings is True
    assert feed.remaining == []
    assert any("Exit with status 2 when findings are reported" in p for p in feed.prompts)

    calls.clear()
    _code, _output, feed = run_menu(
        [SITES_AUDIT, "3", "", "", "Global/site_a", "", "", "", "", "", "y", "", "1", "", "", QUIT], runner
    )
    assert calls == [("site_audit", ["--baseline", "Global/site_a", "--fail-on-findings", "--all"])]
    assert site_args(calls[0][1]).fail_on_findings is True
    assert feed.remaining == []


def test_advanced_check_forms_offer_fail_on_findings():
    for choice, module, build, before in (
        ("2", "check_cdp_isis", cdp_parser, ["", ""]),
        ("3", "check_redundancy", redundancy_parser, ["", "", ""]),
    ):
        calls, runner = recording_runner()
        lines = [choice, "3", *before, "y", "", "", "", "", "", "", QUIT]
        _code, _output, feed = run_menu(lines, runner)
        assert [(m, a) for m, a in calls] == [(module, ["--fail-on-findings"])]
        assert build().parse_args(calls[0][1]).fail_on_findings is True
        assert feed.remaining == []


def test_the_fail_on_findings_prompt_defaults_to_no(monkeypatch, tmp_path):
    three_locations(monkeypatch, tmp_path)
    calls, runner = recording_runner()
    run_menu([COMPARE, "3", "", "", "1", "1", "", "", "", "", "", "", "", "", "", QUIT], runner)
    assert calls == [("settings_audit", ["--baseline-controller", "controller_a", "--all"])]
