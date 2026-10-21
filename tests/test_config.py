"""`.env` loading. Uses a temp file, never the developer's real `.env`."""

import os

import config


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
