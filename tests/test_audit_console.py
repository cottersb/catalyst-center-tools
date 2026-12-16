"""
What the audit prints: usage and errors, progress while it runs, the final
summary with the report path, and what happens when a library module is run by
mistake. Subprocess tests use only a temporary controllers file.
"""

import subprocess
import sys
from pathlib import Path

import pytest

import audit_console
import settings_audit
from audit_helpers import two_controllers

pytestmark = pytest.mark.usefixtures("no_sleep")

ROOT = Path(__file__).resolve().parent.parent

LIBRARIES = [
    "audit_report.py", "audit_engine.py", "audit_compare.py", "audit_rules.py",
    "audit_cli.py", "audit_console.py",
]


def run_script(args, env_extra=None, cwd=None):
    import os

    env = dict(os.environ)
    env.pop("CATALYST_IP", None)
    env.update(env_extra or {})
    return subprocess.run(
        [sys.executable, str(ROOT / args[0]), *args[1:]],
        capture_output=True, text=True, env=env, cwd=cwd or ROOT, timeout=60,
    )


def controllers_file(tmp_path, text=None):
    path = tmp_path / "controllers.env"
    path.write_text(text or (
        "NAME=controller_a\nCATALYST_IP=controller-a.example.test\n"
        "CATALYST_USERNAME=u\nCATALYST_PASSWORD=p\n\n"
        "NAME=controller_b\nCATALYST_IP=controller-b.example.test\n"
        "CATALYST_USERNAME=u\nCATALYST_PASSWORD=p\n"
    ), encoding="utf-8")
    return {"CATALYST_CONTROLLERS_FILE": str(path)}


# --- running a library module by mistake -------------------------------------------------


@pytest.mark.parametrize("script", LIBRARIES)
def test_library_modules_explain_themselves(script):
    result = run_script([script, "--baseline-controller", "controller_a", "--all"])
    assert result.returncode == 1
    message = result.stderr
    assert f"{script} is a library module" in message
    assert "cct-settings-audit" in message and "settings_audit.py" in message
    assert "cct-site-audit" in message
    assert result.stdout == ""


@pytest.mark.parametrize("script", LIBRARIES)
def test_library_modules_still_import_silently(script):
    result = subprocess.run(
        [sys.executable, "-c", f"import {script[:-3]}"],
        capture_output=True, text=True, cwd=ROOT, timeout=60,
        env={"CATALYST_CONTROLLERS_FILE": "/nonexistent/controllers.env", "PATH": ""},
    )
    assert result.returncode == 0
    assert "library module" not in result.stderr


# --- the real entry point always says something ---------------------------------------


def test_help_names_the_entry_point_and_points_at_the_site_audit(tmp_path):
    result = run_script(["settings_audit.py", "--help"], controllers_file(tmp_path))
    assert result.returncode == 0
    out = result.stdout
    assert "--baseline-controller" in out and "--per-site" not in out
    assert "cct-settings-audit" in out and "cct-site-audit" in out
    assert "libraries" in out


def test_site_audit_help_is_its_own_command(tmp_path):
    result = run_script(["site_audit.py", "--help"], controllers_file(tmp_path))
    assert result.returncode == 0
    out = result.stdout
    assert "--baseline SITE" in out and "--type" in out and "--site" in out
    assert "--baseline-controller" not in out and "--per-site" not in out
    assert "cct-site-audit" in out and "cct-settings-audit" in out
    assert "site_audit_TIMESTAMP" in out


def test_no_arguments_prints_usage_and_what_is_missing(tmp_path):
    result = run_script(["settings_audit.py"], controllers_file(tmp_path))
    assert result.returncode == 1
    assert result.stderr.startswith("usage:")
    assert "Error: --baseline-controller NAME is required" in result.stderr
    assert "Configured controllers: controller_a, controller_b" in result.stderr
    assert "cct-site-audit" in result.stderr


def test_partial_controllers_file_gives_a_clear_error_not_a_traceback(tmp_path):
    env = controllers_file(tmp_path, "NAME=controller_a\nCATALYST_IP=controller-a.example.test\n")
    result = run_script(["settings_audit.py", "--baseline-controller", "controller_a", "--all"], env)
    assert result.returncode == 1
    assert "Error: cannot start:" in result.stderr
    assert "controller_a: missing" in result.stderr
    assert "Traceback" not in result.stderr
    assert "controllers.env.example" in result.stderr


def test_missing_controllers_file_names_the_problem(tmp_path):
    env = {"CATALYST_CONTROLLERS_FILE": str(tmp_path / "missing.env"), "CATALYST_IP": ""}
    result = run_script(["settings_audit.py", "--baseline-controller", "controller_a", "--all"], env)
    assert result.returncode == 1
    assert "is not configured" in result.stderr
    assert "No controllers.env was found" in result.stderr


def test_unreachable_controllers_still_print_progress_and_a_summary(tmp_path):
    env = controllers_file(tmp_path)
    out_name = str(tmp_path / "unreachable")
    result = run_script(
        ["settings_audit.py", "--baseline-controller", "controller_a", "--all", "--delay", "0",
         "--retries", "0", "-o", out_name],
        env, cwd=tmp_path,
    )
    assert result.returncode == 1
    out = result.stdout
    assert "No controller could be read" in out
    assert "Exit status 1: could not run" in out
    assert "Comparing 1 controller(s) with baseline controller_a" in out
    assert "[1/2] controller_a (baseline)" in out
    assert "controller_b: logging in" in out
    assert "Report:" in out
    # One line per controller, not one per setting.
    assert out.count("login failed") <= 6
    assert (tmp_path / "unreachable.xlsx").is_file()


def test_import_failure_is_reported_in_one_place(monkeypatch, capsys):
    monkeypatch.setattr(settings_audit, "_IMPORT_ERROR", Exception("controller_a: missing credentials"))
    assert settings_audit.main(["--baseline-controller", "controller_a"]) == 1
    err = capsys.readouterr().err
    assert "Error: cannot start: controller_a: missing credentials" in err
    assert "controllers.env.example" in err


# --- progress and summary while mocked controllers are audited ----------------------------


def test_controller_comparison_prints_progress_then_a_summary(compare_cli, tmp_path, capsys):
    add, _c, _d, run = compare_cli
    two_controllers(add)
    code = run(["--baseline-controller", "controller_a", "--all", "--delay", "0", "-o", "progress"])
    out = capsys.readouterr().out
    assert code == 0
    lines = out.splitlines()

    def index(text):
        return next(i for i, line in enumerate(lines) if text in line)

    assert index("Comparing 1 controller(s) with baseline controller_a") < index("[1/2] controller_a (baseline)")
    assert index("controller_a: logging in") < index("controller_a: release 3.1.6 (override)")
    assert index("controller_b: reading NTP settings (site_ntp_settings)") < index("controller_b: ntp.servers: PASS")
    assert "    controller_b: telemetry.wired_data_collection: FAIL (differs from baseline)" in lines
    assert "    controller_a: ntp.servers: PASS" in lines
    assert index("[2/2] controller_b") < index("Baseline controller controller_a; controllers compared: 2")
    assert index("controllers compared") < index("Report:")
    assert lines[-4] == "Report: progress.xlsx"
    assert lines[-1] == (
        "Audit complete: 1 finding reported (see the Failures sheet of the report). Exit status 0."
    )
    assert (tmp_path / "progress.xlsx").is_file()
    assert "FAIL 1" in out


def test_a_login_failure_is_one_summary_line_not_one_per_setting(compare_cli, capsys):
    add, _c, _d, run = compare_cli
    two_controllers(add)
    add("controller_c", "3.1.6")

    def tokens(controller):
        if controller.name == "controller_c":
            raise Exception("login refused")
        return "tok"

    run(["--baseline-controller", "controller_a", "--all", "--delay", "0", "-o", "grouped"], tokens=tokens)
    out = capsys.readouterr().out
    errors = [line for line in out.splitlines() if line.startswith("  ERROR")]
    assert errors == [
        "  ERROR controller_c: 17 settings: login failed: login refused"
    ]
    assert "controller_c: login failed: login refused" in out


def test_site_audit_prints_progress_and_summary(compare_cli, tmp_path, capsys, monkeypatch):
    add, controllers, _d, _run = compare_cli
    add("controller_a", "3.1.6")
    only = [controllers["controller_a"]]
    import config
    import site_audit

    monkeypatch.setattr(config, "load_controllers", lambda path=None: only)
    monkeypatch.setattr(site_audit, "get_token", lambda c: "tok")
    monkeypatch.chdir(tmp_path)
    code = site_audit.main(["--baseline", "Global", "--delay", "0", "-o", "persite"])
    out = capsys.readouterr().out
    assert code == 0
    assert "Logging in to controller_a" in out
    assert "[1/1] Global (baseline)" in out
    assert out.splitlines()[-2] == "Report: persite.xlsx"
    assert out.splitlines()[-1].startswith("Audit complete:")
    assert out.splitlines()[-1].endswith("Exit status 0.")


def test_site_audit_rejects_the_controller_baseline_option(capsys):
    import site_audit

    code = site_audit.main(["--baseline-controller", "controller_a"])
    err = capsys.readouterr().err
    assert code == 1
    assert err.startswith("usage:")
    assert "belongs to the controller audit" in err and "cct-settings-audit" in err


@pytest.mark.parametrize("argv", [
    ["--per-site"], ["--per-site", "--baseline", "Global"], ["--baseline", "Global"],
    ["--site", "Global/x"], ["--type", "building"],
])
def test_old_site_flags_on_the_controller_audit_point_at_the_site_audit(capsys, argv):
    code = settings_audit.main(["--baseline-controller", "controller_a", *argv])
    err = capsys.readouterr().err
    assert code == 1
    assert "belong to the site audit" in err
    assert "cct-site-audit" in err and "site_audit.py" in err


def test_site_audit_import_failure_is_reported_in_one_place(monkeypatch, capsys):
    import site_audit

    monkeypatch.setattr(site_audit, "_IMPORT_ERROR", Exception("controller_a: missing credentials"))
    assert site_audit.main(["--baseline", "Global"]) == 1
    err = capsys.readouterr().err
    assert "Error: cannot start: controller_a: missing credentials" in err


def test_the_two_audits_are_separate_commands(monkeypatch):
    import site_audit

    seen = []
    monkeypatch.setattr(settings_audit, "_compare_controllers", lambda args: seen.append("compare") or 0)
    monkeypatch.setattr(site_audit.config, "run_for_controllers", lambda args, fn: seen.append("site") or 0)
    settings_audit.main(["--baseline-controller", "controller_a"])
    site_audit.main(["--baseline", "Global"])
    assert seen == ["compare", "site"]


def test_output_is_line_buffered_so_progress_is_not_held_back(monkeypatch):
    class Stream:
        def __init__(self):
            self.calls = []

        def reconfigure(self, **kwargs):
            self.calls.append(kwargs)

        def write(self, text):
            return len(text)

        def flush(self):
            pass

    out, err = Stream(), Stream()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    settings_audit.main(["--list-settings"])
    assert out.calls == [{"line_buffering": True}]
    assert err.calls == [{"line_buffering": True}]


def test_progress_lines_arrive_before_the_process_exits(tmp_path):
    """Piped output must not be held until exit (block buffering)."""
    script = tmp_path / "slow.py"
    script.write_text(
        "import sys, time\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "import settings_audit\n"
        "settings_audit._compare_controllers = lambda a: (settings_audit.say('progress line'), "
        "time.sleep(30))[1]\n"
        "sys.exit(settings_audit.main(['--baseline-controller', 'x']))\n"
    )
    import os
    import time

    env = dict(os.environ, CATALYST_CONTROLLERS_FILE=controllers_file(tmp_path)["CATALYST_CONTROLLERS_FILE"])
    proc = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, text=True, env=env)
    try:
        started = time.time()
        line = proc.stdout.readline()
        assert line.strip() == "progress line"
        assert time.time() - started < 20
    finally:
        proc.kill()
        proc.wait()


def test_entry_points_are_declared():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'cct-settings-audit = "settings_audit:main"' in text
    assert 'cct-site-audit = "site_audit:main"' in text
    for module in ("site_audit", "audit_cli", "audit_console"):
        assert f'"{module}"' in text


# --- the exit status policy -----------------------------------------------------------


class _Part:
    def __init__(self, has_findings=False, unusable=False):
        self.has_findings = has_findings
        self.unusable = unusable


def test_findings_exit_zero_unless_strict_and_nothing_readable_is_one():
    reported = [_Part(has_findings=True)]
    assert audit_console.run_status(reported) == 0
    assert audit_console.run_status(reported, strict=True) == 2
    assert audit_console.run_status([_Part(), _Part()], strict=True) == 0
    broken = [_Part(has_findings=True), _Part(has_findings=True, unusable=True)]
    assert audit_console.run_status(broken) == 1
    assert audit_console.run_status(broken, strict=True) == 1
    assert audit_console.findings_status(True) == 0
    assert audit_console.findings_status(True, strict=True) == 2
    assert audit_console.findings_status(False, strict=True) == 0


def test_the_help_of_every_tool_with_a_findings_status_documents_the_flag():
    import check_cdp_isis
    import check_redundancy
    import site_audit

    for build in (check_cdp_isis.build_parser, check_redundancy.build_parser,
                  settings_audit.build_parser, site_audit.build_parser):
        parser = build()
        text = parser.format_help()
        assert "--fail-on-findings" in text and "--strict" in text
