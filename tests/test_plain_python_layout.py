"""The tools run as plain scripts on a stock interpreter with only requests and openpyxl."""

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = sorted(p for p in ROOT.glob("*.py"))
ALLOWED_THIRD_PARTY = {"requests", "openpyxl", "urllib3"}
LOCAL = {p.stem for p in SCRIPTS}


def imported_modules(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            yield node.module.split(".")[0]


def test_only_requests_and_openpyxl_are_needed():
    stdlib = getattr(sys, "stdlib_module_names", None)
    found = {}
    for path in SCRIPTS:
        for name in imported_modules(path):
            if name in LOCAL or (stdlib is not None and name in stdlib):
                continue
            found.setdefault(name, []).append(path.name)
    if stdlib is not None:
        assert set(found) <= ALLOWED_THIRD_PARTY, found


def test_sources_use_no_syntax_newer_than_python_3_8():
    for path in SCRIPTS:
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path), feature_version=(3, 8))


def test_every_module_is_listed_for_pip_installs():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    block = re.search(r"py-modules\s*=\s*\[(.*?)\]", text, re.S).group(1)
    listed = set(re.findall(r'"([A-Za-z0-9_]+)"', block))
    assert LOCAL - {"mock_test"} <= listed
