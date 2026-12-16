"""Every variable the code reads is documented in the README and shown in the examples."""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
KEY = re.compile(r"^[A-Z][A-Z0-9_]*$")
ENV_READERS = {"getenv", "_env_bool"}


def _first_string(call):
    if call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str):
        return call.args[0].value
    return None


def keys_read_by_the_code():
    """Names passed to os.getenv / _env_bool anywhere, and to .get() on a config mapping in config.py."""
    keys = set()
    for path in ROOT.glob("*.py"):
        if path.name == "mock_test.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            key = _first_string(node)
            if key is None or not KEY.match(key):
                continue
            if name in ENV_READERS or (path.name == "config.py" and name == "get"):
                keys.add(key)
    return keys


def reference_rows():
    """{variable: where} from the README's variable reference table."""
    section = README.split("### Variable reference", 1)[1].split("\n### ", 1)[0]
    rows = {}
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        match = re.fullmatch(r"`([A-Z][A-Z0-9_]*)`", cells[0]) if cells else None
        if match and len(cells) >= 7:
            rows[match.group(1)] = cells[1]
    return rows


def keys_shown(path):
    text = (ROOT / path).read_text(encoding="utf-8")
    return set(re.findall(r"(?m)^#?\s*([A-Z][A-Z0-9_]*)=", text))


def test_the_code_reads_the_variables_this_test_expects():
    assert {"NAME", "CATALYST_IP", "CATALYST_API_VERSION", "TEMPLATE_PROJECT"} <= keys_read_by_the_code()


def test_every_variable_read_is_in_the_readme_table():
    missing = keys_read_by_the_code() - set(reference_rows())
    assert not missing, f"add to the README variable reference: {sorted(missing)}"


def test_the_readme_table_lists_nothing_the_code_ignores():
    extra = set(reference_rows()) - keys_read_by_the_code()
    assert not extra, f"in the README but not read by the code: {sorted(extra)}"


def test_the_table_columns_are_complete():
    section = README.split("### Variable reference", 1)[1].split("\n### ", 1)[0]
    header = next(line for line in section.splitlines() if line.startswith("| Variable"))
    cells = [c.strip() for c in header.strip().strip("|").split("|")]
    assert cells == ["Variable", "Where", "Required", "Default", "Example", "Used by", "Notes"]
    for line in section.splitlines():
        if line.startswith("| `"):
            assert len([c for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]) == 7, line


def test_the_examples_show_every_variable_that_applies_to_them():
    where = reference_rows()
    env_example = keys_shown(".env.example")
    controllers_example = keys_shown("controllers.env.example")
    for key, place in where.items():
        if ".env" in place.replace("controllers.env", "") or place == "both":
            assert key in env_example, f"{key} is missing from .env.example"
        if "controllers.env" in place or place == "both":
            assert key in controllers_example, f"{key} is missing from controllers.env.example"
