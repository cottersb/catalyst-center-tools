"""VERSION file and --version wiring."""

import re
import subprocess
import sys
from pathlib import Path

import pytest

import app_version
import menu
from cleanup_reports import build_parser as cleanup_parser
from get_token import build_parser as token_parser
from run_commands import build_parser as commands_parser

ROOT = Path(__file__).resolve().parent.parent
VERSION_RE = re.compile(r"^\d{2}\.\d{2}\.\d+$")


def test_version_file_matches_yy_mm_n():
    text = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    assert VERSION_RE.match(text), text
    assert app_version.get_version() == text


def test_pyproject_version_matches_version_file():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M)
    assert match is not None
    assert match.group(1) == app_version.get_version()


@pytest.mark.parametrize(
    "build_parser",
    [token_parser, commands_parser, cleanup_parser],
)
def test_cli_parsers_expose_version(build_parser):
    with pytest.raises(SystemExit) as raised:
        build_parser().parse_args(["--version"])
    assert raised.value.code == 0


def test_menu_version_exits_without_opening_menu(capsys):
    with pytest.raises(SystemExit) as raised:
        menu.main(["--version"])
    assert raised.value.code == 0
    out = capsys.readouterr().out
    assert app_version.get_version() in out


def test_menu_version_subprocess():
    result = subprocess.run(
        [sys.executable, str(ROOT / "menu.py"), "--version"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert app_version.get_version() in result.stdout
