import pytest

from auth import auth_headers
from devices import device_index, get_all_devices
from run_commands import (
    aggregate_device_data,
    build_parser,
    main,
    resolve_commands,
)
from task_status import extract_file_id

MOCK_TOKEN = "mock-token"


def test_get_all_devices_pagination(make_mock_requests):
    make_mock_requests(total=1205)
    devices = get_all_devices(token=MOCK_TOKEN)
    assert len(devices) == 1205
    assert devices[0]["id"] == "dev-1"
    assert devices[-1]["id"] == "dev-1205"


def test_get_all_devices_includes_inventory_fields(make_mock_requests):
    make_mock_requests(total=3)
    devices = get_all_devices(token=MOCK_TOKEN)
    assert len(devices) == 3
    assert devices[0]["hostname"] == "sw-1.example.com"
    assert devices[0]["platformId"] == "C9300-48P"


def test_main_executes_full_pipeline_and_exports(make_mock_requests, capsys, tmp_path, monkeypatch):
    """Full path: batches → wait task → download file → aggregate → export."""
    make_mock_requests(total=45)  # 3 batches of 20/20/5 — enough without being huge
    monkeypatch.chdir(tmp_path)

    # --no-retry keeps the mock path simple (no resync API in fixture)
    rc = main(["show version", "show inventory", "-o", "test_export", "--no-retry"])
    captured = capsys.readouterr()

    assert rc == 0
    assert "Commands to run (2):" in captured.out
    assert "show version" in captured.out
    assert "Found 45 device(s)" in captured.out
    # Submit all batches first, then collect — not wait-per-batch
    assert "submitting 3 batch(es)" in captured.out
    assert "Submitting batch 3/3" in captured.out
    assert "Collecting results for 3 submitted batch(es)" in captured.out
    assert "Collecting batch 3/3" in captured.out
    assert "Aggregated 45 device result row(s)" in captured.out
    assert "Results written to" in captured.out
    assert MOCK_TOKEN not in captured.out + captured.err

    exports = list(tmp_path.glob("test_export.xlsx")) + list(tmp_path.glob("test_export.csv"))
    assert len(exports) == 1


def test_resolve_commands_from_cli_and_file(tmp_path):
    cmd_file = tmp_path / "cmds.txt"
    cmd_file.write_text("# comment\nshow clock\n\nshow ip route\n", encoding="utf-8")

    args = build_parser().parse_args([
        "show version",
        "-c", "show inventory",
        "-f", str(cmd_file),
    ])
    commands = resolve_commands(args)
    assert commands == [
        "show clock",
        "show ip route",
        "show version",
        "show inventory",
    ]


def test_resolve_commands_defaults_when_empty():
    args = build_parser().parse_args([])
    commands = resolve_commands(args)
    assert commands == ["show version", "show inventory"]


def test_get_all_devices_exact_limit(make_mock_requests):
    make_mock_requests(total=500)
    devices = get_all_devices(token=MOCK_TOKEN)
    assert len(devices) == 500
    assert devices[0]["id"] == "dev-1"
    assert devices[-1]["id"] == "dev-500"


def test_get_all_devices_no_devices(make_mock_requests):
    make_mock_requests(total=0)
    with pytest.raises(Exception) as exc:
        get_all_devices(token=MOCK_TOKEN)
    assert "No devices found" in str(exc.value)


def test_extract_file_id():
    assert extract_file_id('{"fileId": "abc-123"}') == "abc-123"
    assert extract_file_id({"fileId": "xyz"}) == "xyz"
    assert extract_file_id(None) is None
    assert extract_file_id("not-json") is None


def test_aggregate_device_data_joins_inventory():
    devices = [
        {
            "id": "dev-1",
            "hostname": "core-1",
            "platformId": "C9500",
            "serialNumber": "SN1",
            "softwareVersion": "17.9",
            "managementIpAddress": "10.1.1.1",
        }
    ]
    parsed = [
        [
            {
                "deviceUuid": "dev-1",
                "commandResponses": {
                    "SUCCESS": {"show version": "IOS XE ..."},
                },
            }
        ]
    ]
    rows = aggregate_device_data(parsed, devices)
    assert len(rows) == 1
    assert rows[0]["hostname"] == "core-1"
    assert rows[0]["show version_response"] == "IOS XE ..."


def test_device_index_skips_records_without_an_id():
    devices = [{"id": "a"}, {"hostname": "no-id"}, {"instanceUuid": "b"}]
    by_uuid, uuids = device_index(devices)
    assert uuids == ["a", "b"]
    assert by_uuid["b"] is devices[2]


def test_auth_headers_carry_the_token_and_extras():
    headers = auth_headers("tok", extra={"__runsync": "true"})
    assert headers["X-Auth-Token"] == "tok"
    assert headers["Accept"] == "application/json"
    assert headers["__runsync"] == "true"
    assert "__runsync" not in auth_headers("tok")


def test_main_reports_devices_without_uuids_on_stderr(monkeypatch, capsys):
    import auth
    import run_commands

    monkeypatch.setattr(auth, "get_token", lambda controller: MOCK_TOKEN)
    monkeypatch.setattr(run_commands, "get_all_devices", lambda token, controller=None: [{"hostname": "x"}])
    assert main(["show version"]) == 1
    captured = capsys.readouterr()
    assert "No devices with UUIDs found" in captured.err
    assert "No devices with UUIDs found" not in captured.out
