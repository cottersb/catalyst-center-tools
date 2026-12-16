"""Menu prompts, argv, and the controllers.env location checklist."""

import pytest

import menu
from check_cdp_isis import build_parser as cdp_parser
from power_report import build_parser as power_parser
from run_commands import build_parser as commands_parser
from update_buildings import build_parser as buildings_parser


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


def write_controllers(path, names):
    blocks = []
    for index, name in enumerate(names, start=1):
        blocks.append(
            "\n".join([
                f"NAME={name}",
                f"CATALYST_IP=10.0.0.{index}",
                "CATALYST_USERNAME=admin",
                "CATALYST_PASSWORD=change-me",
            ])
        )
    path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")


def use_locations(monkeypatch, path):
    monkeypatch.setenv("CATALYST_CONTROLLERS_FILE", str(path))


def test_quit_runs_nothing():
    calls, runner = recording_runner()
    code, _output, feed = run_menu(["7"], runner)
    assert code == 0
    assert calls == []
    assert feed.remaining == []


def test_bad_menu_number_asks_again():
    calls, runner = recording_runner()
    code, output, feed = run_menu(["nope", "7"], runner)
    assert code == 0
    assert calls == []
    assert "Enter a number from the list." in output
    assert feed.remaining == []


def test_view_options_does_not_run():
    calls, runner = recording_runner()
    code, output, feed = run_menu(["6", "2", "4", "7"], runner)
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
    code, _output, feed = run_menu([choice, "1", "", "7"], runner)
    assert code == 0
    assert calls == [(module, argv)]
    assert feed.remaining == []


def test_several_controllers_all(monkeypatch, tmp_path):
    path = tmp_path / "controllers.env"
    write_controllers(path, ["austin", "dallas", "houston"])
    use_locations(monkeypatch, path)
    calls, runner = recording_runner()
    code, output, feed = run_menu(["4", "1", "1", "", "7"], runner)
    assert code == 0
    assert calls == [("power_report", ["--all"])]
    text = "\n".join(output)
    assert "Configured locations: austin, dallas, houston" in text
    assert "All locations" in text
    args = power_parser().parse_args(calls[0][1])
    assert args.all is True
    assert args.controller is None
    assert feed.remaining == []


def test_several_controllers_checkbox(monkeypatch, tmp_path):
    path = tmp_path / "controllers.env"
    write_controllers(path, ["austin", "dallas", "houston"])
    use_locations(monkeypatch, path)
    calls, runner = recording_runner()
    code, output, feed = run_menu(["4", "1", "2", "1,3", "", "7"], runner)
    assert code == 0
    assert calls == [(
        "power_report",
        ["--controller", "austin", "--controller", "houston"],
    )]
    text = "\n".join(output)
    assert "Select locations" in text
    assert "austin" in text and "houston" in text
    args = power_parser().parse_args(calls[0][1])
    assert args.controller == ["austin", "houston"]
    assert args.all is False
    assert feed.remaining == []


def test_buildings_asks_for_one_location_and_never_all(monkeypatch, tmp_path):
    path = tmp_path / "controllers.env"
    write_controllers(path, ["austin", "dallas", "houston"])
    use_locations(monkeypatch, path)
    calls, runner = recording_runner()
    code, output, feed = run_menu(["5", "1", "2", "", "7"], runner)
    assert code == 0
    argv = ["export", "-o", "buildings_current.csv", "--controller", "dallas"]
    assert calls == [("update_buildings", argv)]
    text = "\n".join(output)
    assert "All locations" not in text
    assert "--all" not in text
    args = buildings_parser().parse_args(argv)
    assert args.command == "export"
    assert args.controller == ["dallas"]
    assert feed.remaining == []


def test_advanced_cdp_markers_and_no_retry():
    calls, runner = recording_runner()
    lines = ["2", "3", "1,2,3,4,5", "", "", "", "", "2", "y", "", "7"]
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
        "7",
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
        "7",
    ]
    code, output, feed = run_menu(lines, runner)
    assert code == 0
    assert calls == []
    assert "File not found:" in "\n".join(output)
    assert feed.remaining == []


def test_bad_integer_asks_again():
    calls, runner = recording_runner()
    lines = ["4", "3", "", "nope", "30", "", "n", "4", "7"]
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
    lines = ["5", "3", "2", str(csv_path), "", "y", "", "7"]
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
    lines = ["5", "3", "2", str(csv_path), "1", "y", "y", "", "7"]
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
    lines = ["5", "3", "2", str(csv_path), "1", "n", "4", "7"]
    code, output, feed = run_menu(lines, runner)
    assert code == 0
    assert calls == []
    assert "Not started." in output
    assert not any(prompt.startswith("Run this?") for prompt in feed.prompts)
    assert feed.remaining == []


def test_controllers_file_error_does_not_start(monkeypatch, tmp_path):
    path = tmp_path / "controllers.env"
    path.write_text("NAME=austin\nCATALYST_IP=10.1.1.1\n", encoding="utf-8")
    use_locations(monkeypatch, path)
    calls, runner = recording_runner()
    code, output, feed = run_menu(["4", "1", "4", "7"], runner)
    assert code == 0
    assert calls == []
    text = "\n".join(output)
    assert "Error:" in text
    assert "austin" in text
    assert "change-me" not in text
    assert feed.remaining == []
