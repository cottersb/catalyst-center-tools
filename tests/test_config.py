"""`.env` loading and multi-controller selection. Temp files only."""

import base64
import os
from pathlib import Path

import pytest
import requests

import config
from auth import get_token
from check_cdp_isis import build_parser as cdp_parser
from check_redundancy import build_parser as redundancy_parser
from config import (
    Controller,
    ControllerConfigError,
    ControllerSelectionError,
    controllers_from_text,
    controller_from_environ,
    load_controllers,
    select_controllers,
    worst_status,
)
from get_token import build_parser as token_parser
from power_report import build_parser as power_parser
from run_commands import build_parser as commands_parser
from update_buildings import build_parser as buildings_parser


def test_env_file_overrides_process_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("CATALYST_IP", "10.0.0.1")
    monkeypatch.setenv("CATALYST_PORT", "8443")
    monkeypatch.setenv("CATALYST_AUTH_HEADER", "Basic old")
    path = tmp_path / ".env"
    path.write_text(
        "\n".join([
            "# local controller",
            "CATALYST_IP=10.9.9.9",
            "export CATALYST_AUTH_HEADER='Basic abc'",
            "",
        ]),
        encoding="utf-8",
    )

    config._load_env_file(path)

    assert os.environ["CATALYST_IP"] == "10.9.9.9"
    assert os.environ["CATALYST_PORT"] == "8443"
    assert os.environ["CATALYST_AUTH_HEADER"] == "Basic abc"


def _two_locations():
    return "\n".join([
        "NAME=site_a",
        "CATALYST_IP=10.1.1.1",
        "CATALYST_USERNAME=admin",
        "CATALYST_PASSWORD=change-me",
        "",
        "# second site keeps an explicit header",
        "NAME=site_b",
        "CATALYST_IP=10.2.2.2",
        "CATALYST_PORT=8443",
        "CATALYST_AUTH_HEADER=Basic ZGFsbGFz",
        "CATALYST_USERNAME=ignored",
        "CATALYST_PASSWORD=also-ignored",
        "CATALYST_VERIFY_SSL=true",
        "",
    ])


def test_controllers_file_builds_two_locations():
    found = controllers_from_text(_two_locations())
    assert [item.name for item in found] == ["site_a", "site_b"]
    assert [item.ip for item in found] == ["10.1.1.1", "10.2.2.2"]
    expected = "Basic " + base64.b64encode(b"admin:change-me").decode("ascii")
    assert found[0].auth_header == expected
    assert found[0].port == 443
    assert found[0].verify_ssl is False
    assert found[1].auth_header == "Basic ZGFsbGFz"
    assert found[1].port == 8443
    assert found[1].verify_ssl is True
    assert found[0].auth_url == "https://10.1.1.1:443/dna/system/api/v1/auth/token"
    assert "also-ignored" not in found[1].auth_header


def test_template_project_is_read_per_controller_and_defaults_to_empty():
    text = (
        "NAME=ABCD\nCATALYST_IP=10.0.0.1\nCATALYST_USERNAME=u\nCATALYST_PASSWORD=p\n"
        "TEMPLATE_PROJECT=  Example Project  \n\n"
        "NAME=EFGH\nCATALYST_IP=10.0.0.2\nCATALYST_USERNAME=u\nCATALYST_PASSWORD=p\n"
    )
    first, second = controllers_from_text(text)
    assert first.template_project == "Example Project"
    assert second.template_project == ""
    assert first.name == "ABCD"


def test_template_project_from_the_environment(monkeypatch):
    monkeypatch.setenv("CATALYST_IP", "10.0.0.9")
    monkeypatch.setenv("CATALYST_USERNAME", "u")
    monkeypatch.setenv("CATALYST_PASSWORD", "p")
    monkeypatch.setenv("TEMPLATE_PROJECT", "Example Project")
    assert controller_from_environ().template_project == "Example Project"


def test_missing_credential_names_the_field_only():
    text = "\n".join([
        "NAME=site_a",
        "CATALYST_IP=10.1.1.1",
        "CATALYST_PASSWORD=super-secret-value",
    ])
    with pytest.raises(ControllerConfigError) as exc:
        controllers_from_text(text)
    message = str(exc.value)
    assert "site_a" in message
    assert "CATALYST_USERNAME" in message
    assert "super-secret-value" not in message


def test_single_block_name_defaults_to_host():
    found = controllers_from_text("\n".join([
        "CATALYST_IP=10.3.3.3",
        "CATALYST_AUTH_HEADER=Basic abc",
    ]))
    assert found[0].name == "10.3.3.3"


def test_load_controllers_reads_a_path_and_ignores_the_real_file(tmp_path):
    path = tmp_path / "controllers.env"
    path.write_text(_two_locations(), encoding="utf-8")
    found = load_controllers(path)
    assert [item.name for item in found] == ["site_a", "site_b"]


def test_missing_controllers_file_uses_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("CATALYST_CONTROLLERS_FILE", str(tmp_path / "missing.env"))
    monkeypatch.setenv("CATALYST_IP", "10.4.4.4")
    monkeypatch.setenv("CATALYST_PORT", "443")
    monkeypatch.setenv("CATALYST_AUTH_HEADER", "Basic from-env")
    monkeypatch.delenv("CATALYST_USERNAME", raising=False)
    monkeypatch.delenv("CATALYST_PASSWORD", raising=False)
    found = load_controllers()
    assert len(found) == 1
    assert found[0].ip == "10.4.4.4"
    assert found[0].auth_header == "Basic from-env"


def test_environment_username_and_password_encode_basic(monkeypatch):
    monkeypatch.delenv("CATALYST_AUTH_HEADER", raising=False)
    monkeypatch.setenv("CATALYST_IP", "10.5.5.5")
    monkeypatch.setenv("CATALYST_USERNAME", "admin")
    monkeypatch.setenv("CATALYST_PASSWORD", "change-me")
    found = controller_from_environ()
    expected = "Basic " + base64.b64encode(b"admin:change-me").decode("ascii")
    assert found.auth_header == expected


def _pair():
    return [
        Controller("site_a", "10.1.1.1", 443, "Basic YQ==", False),
        Controller("site_b", "10.2.2.2", 443, "Basic Yg==", False),
    ]


def test_selection_defaults_and_filters():
    one = [_pair()[0]]
    assert select_controllers(one)[0].name == "site_a"
    with pytest.raises(ControllerSelectionError) as exc:
        select_controllers(_pair())
    assert "site_a" in str(exc.value)
    assert "--all" in str(exc.value)
    assert [item.name for item in select_controllers(_pair(), all_controllers=True)] == [
        "site_a",
        "site_b",
    ]
    chosen = select_controllers(_pair(), names=["site_b"])
    assert [item.name for item in chosen] == ["site_b"]
    both = select_controllers(_pair(), names=["site_a"], all_controllers=True)
    assert [item.name for item in both] == ["site_a"]
    with pytest.raises(ControllerSelectionError) as unknown:
        select_controllers(_pair(), names=["missing"])
    assert "site_b" in str(unknown.value)


def test_write_tool_rejects_more_than_one_name():
    with pytest.raises(ControllerSelectionError):
        select_controllers(_pair(), names=["site_a", "site_b"], allow_all=False)
    with pytest.raises(ControllerSelectionError) as exc:
        select_controllers(_pair(), allow_all=False)
    assert "--all" not in str(exc.value)
    assert "--controller" in str(exc.value)


def test_worst_status_ranks_failure_over_findings():
    assert worst_status(0, 2) == 2
    assert worst_status(2, 0) == 2
    assert worst_status(2, 1) == 1
    assert worst_status(1, 2) == 1


def test_audit_parsers_accept_controller_flags():
    for build in (commands_parser, cdp_parser, redundancy_parser, power_parser, token_parser):
        args = build().parse_args(["--all", "--controller", "site_a", "--controller", "site_b"])
        assert args.all is True
        assert args.controller == ["site_a", "site_b"]


def test_update_buildings_has_controller_and_not_all():
    args = buildings_parser().parse_args(["export", "--controller", "site_a"])
    assert args.controller == ["site_a"]
    with pytest.raises(SystemExit):
        buildings_parser().parse_args(["export", "--all"])
    with pytest.raises(SystemExit):
        buildings_parser().parse_args(["apply", "-i", "buildings.csv", "--all"])


def test_get_token_posts_to_the_controller(monkeypatch, capsys):
    seen = {}

    class Response:
        text = '{"Token": "abc"}'

        def raise_for_status(self):
            return None

    def fake_request(method, url, headers=None, data=None, verify=None):
        seen["method"] = method
        seen["url"] = url
        seen["authorization"] = headers["Authorization"]
        seen["verify"] = verify
        return Response()

    monkeypatch.setattr("auth.requests.request", fake_request)
    controller = Controller("site_a", "10.9.9.9", 8443, "Basic abc", False)
    assert get_token(controller) == "abc"
    assert seen["method"] == "POST"
    assert seen["url"] == controller.auth_url
    assert seen["authorization"] == "Basic abc"
    assert seen["verify"] is False
    captured = capsys.readouterr()
    assert "abc" not in captured.out + captured.err


def test_get_token_failure_messages_omit_credentials(monkeypatch, capsys):
    controller = Controller("site_a", "10.9.9.9", 8443, "Basic c2VjcmV0", False)

    class BadBody:
        text = '{"Token": "tok-secret"'

        def raise_for_status(self):
            return None

    class NoToken:
        text = '{"other": "tok-secret"}'

        def raise_for_status(self):
            return None

    class Denied:
        text = ""

        def raise_for_status(self):
            raise requests.exceptions.HTTPError("401 Client Error: Unauthorized")

    for response in (BadBody(), NoToken(), Denied()):
        monkeypatch.setattr(
            "auth.requests.request", lambda *a, _r=response, **k: _r
        )
        with pytest.raises(Exception) as excinfo:
            get_token(controller)
        text = str(excinfo.value) + repr(excinfo.value)
        assert "tok-secret" not in text
        assert "c2VjcmV0" not in text
    captured = capsys.readouterr()
    assert "tok-secret" not in captured.out + captured.err


def test_get_token_cli_still_prints_the_token(monkeypatch, capsys):
    controller = Controller("site_a", "10.9.9.9", 8443, "Basic abc", False)
    monkeypatch.setattr("get_token.get_token", lambda c: "tok-visible")
    from get_token import _run_one

    assert _run_one(None, controller, False) == 0
    assert "tok-visible" in capsys.readouterr().out


def test_login_returns_the_token(monkeypatch):
    import auth

    monkeypatch.setattr(auth, "get_token", lambda controller: "tok")
    assert auth.login(object()) == "tok"


def test_login_reports_the_failure_on_stderr_and_returns_none(monkeypatch, capsys):
    import auth

    def refuse(controller):
        raise Exception("Failed to obtain token: refused")

    monkeypatch.setattr(auth, "get_token", refuse)
    assert auth.login(object()) is None
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() == "Error obtaining token: Failed to obtain token: refused"


def test_login_uses_the_given_fetch_function(monkeypatch):
    import auth

    monkeypatch.setattr(auth, "get_token", lambda controller: "unused")
    assert auth.login("ctl", lambda controller: f"token-for-{controller}") == "token-for-ctl"


def test_output_base_defaults_to_a_timestamped_name_and_prefixes_locations(monkeypatch):
    monkeypatch.setattr(config, "timestamp", lambda: "20260101_000000")
    controller = config.Controller("site_a", "10.0.0.1", 443, "Basic x", False)
    assert config.output_base(None, "report", controller, False) == "report_20260101_000000"
    assert config.output_base(None, "report", controller, True) == "site_a_report_20260101_000000"
    assert config.output_base("mine", "report", controller, True) == "site_a_mine"


def test_update_env_key_appends_without_wiping_other_keys(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text(
        "\n".join([
            "# keep me",
            "CATALYST_IP=10.1.1.1",
            "CATALYST_PORT=443",
            "",
        ]),
        encoding="utf-8",
    )
    monkeypatch.delenv("CLEAN_REPORTS_ALWAYS", raising=False)

    config.update_env_key("CLEAN_REPORTS_ALWAYS", "1", path=path)

    text = path.read_text(encoding="utf-8")
    assert "# keep me" in text
    assert "CATALYST_IP=10.1.1.1" in text
    assert "CATALYST_PORT=443" in text
    assert "CLEAN_REPORTS_ALWAYS=1" in text
    assert os.environ["CLEAN_REPORTS_ALWAYS"] == "1"


def test_update_env_key_replaces_existing_line_only(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text(
        "CATALYST_IP=10.1.1.1\nCLEAN_REPORTS_ALWAYS=0\nTEMPLATE_PROJECT=Demo\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("CLEAN_REPORTS_ALWAYS", "0")

    config.update_env_key("CLEAN_REPORTS_ALWAYS", "1", path=path)

    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines == [
        "CATALYST_IP=10.1.1.1",
        "CLEAN_REPORTS_ALWAYS=1",
        "TEMPLATE_PROJECT=Demo",
    ]
    assert os.environ["CLEAN_REPORTS_ALWAYS"] == "1"


def test_set_clean_reports_always_creates_key_only_when_enabled(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text("CATALYST_IP=10.9.9.9\n", encoding="utf-8")
    monkeypatch.delenv("CLEAN_REPORTS_ALWAYS", raising=False)

    config.set_clean_reports_always(True, path=path)
    assert "CLEAN_REPORTS_ALWAYS=1" in path.read_text(encoding="utf-8")
    assert config.clean_reports_always(reload=False) is True

    config.set_clean_reports_always(False, path=path)
    text = path.read_text(encoding="utf-8")
    assert "CLEAN_REPORTS_ALWAYS" not in text
    assert "CATALYST_IP=10.9.9.9" in text
    assert config.clean_reports_always(reload=False) is False


def test_clean_reports_always_reloads_dotenv_when_controllers_file_is_used(
    tmp_path, monkeypatch
):
    """Prefs in .env still apply when controllers.env supplies credentials."""
    controllers = tmp_path / "controllers.env"
    controllers.write_text(
        "\n".join([
            "NAME=site_a",
            "CATALYST_IP=10.1.1.1",
            "CATALYST_USERNAME=admin",
            "CATALYST_PASSWORD=change-me",
            "",
        ]),
        encoding="utf-8",
    )
    env_path = tmp_path / ".env"
    env_path.write_text("CLEAN_REPORTS_ALWAYS=1\n", encoding="utf-8")
    monkeypatch.setenv("CATALYST_CONTROLLERS_FILE", str(controllers))
    monkeypatch.delenv("CLEAN_REPORTS_ALWAYS", raising=False)
    monkeypatch.setattr(
        config,
        "env_file_path",
        lambda path=None, *, for_write=False: Path(path) if path is not None else env_path,
    )

    assert config.clean_reports_always(reload=False) is False
    assert load_controllers()[0].name == "site_a"
    assert config.clean_reports_always(reload=True) is True
