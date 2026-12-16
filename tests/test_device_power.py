"""Mocked tests for the PoE report workbook and PSU equipment reads."""

import json
import threading

from openpyxl import load_workbook

import catalyst_endpoints
import device_power
from device_power import (
    attach_inventory,
    build_report_request,
    collect_report_context,
    download_report_csv,
    find_usage_header,
    format_psu_pids,
    format_psus,
    get_modules,
    insert_power_remaining,
    is_power_supply,
    load_psus,
    load_switch_psus,
    parse_csv,
    power_supplies,
    psu_pid,
)
from power_report import export_xlsx, main


class _MockResponse:
    def __init__(self, json_data=None, status_code=200, text=None, headers=None):
        self._json = json_data
        self.status_code = status_code
        self.headers = headers or {}
        if text is not None:
            self.text = text
        elif json_data is None:
            self.text = ""
        else:
            self.text = json.dumps(json_data)
        self.content = self.text.encode("utf-8")

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json


def _switch(**overrides):
    device = {
        "id": "sw-1",
        "hostname": "bldg-EN-access.example.com",
        "platformId": "C9300-48P",
        "managementIpAddress": "10.1.1.1",
        "family": "Switches and Hubs",
    }
    device.update(overrides)
    return device


def _module(name, equipment, part="PWR-C1-715WAC", serial="SN1", state="ok", description=""):
    return {
        "name": name,
        "vendorEquipmentType": equipment,
        "partNumber": part,
        "serialNumber": serial,
        "operationalStateCode": state,
        "description": description,
    }


def test_power_supplies_match_name_description_and_pwr_part():
    modules = [
        _module("PS 1", "Power Supply", serial="AAA"),
        _module("Fan 1", "Fan", part="FAN-T2", serial="BBB"),
        _module("Slot A", "FRU", part="PWR-C1-1100WAC", serial="CCC", state="warning"),
        _module("PS bay", "", part="C9300-NM", description="1100W AC Power Supply", serial="EEE"),
        _module("Sup", "Supervisor", part="C9300-SUP", serial="DDD"),
    ]
    kept = power_supplies(modules)
    assert [module["name"] for module in kept] == ["PS 1", "Slot A", "PS bay"]
    supply = {
        "name": "PSU 1",
        "productId": "PWR-C1-715WAC",
        "partNumber": "341-100456-01",
        "serialNumber": "SN",
        "operationalStateCode": "OK",
    }
    assert psu_pid(supply) == "PWR-C1-715WAC"
    assert format_psus([supply, {"name": "PSU 2", "productId": "PWR-C1-715WAC", "serialNumber": "SN2", "operationalStateCode": "OK"}]) == (
        "PSU 1|PWR-C1-715WAC|SN|OK\n"
        "PSU 2|PWR-C1-715WAC|SN2|OK"
    )
    assert format_psu_pids([
        supply,
        {"productId": "PWR-C1-715WAC"},
        {"partNumber": "PWR-C5-600WAC"},
    ]) == "2 x PWR-C1-715WAC\n1 x PWR-C5-600WAC"
    assert is_power_supply(_module("Uplink", "Module", part="C9300-NM-8X")) is False


def test_get_modules_paginates(monkeypatch):
    monkeypatch.setattr(catalyst_endpoints, "PAGE_LIMIT", 2)
    pages = {
        1: [_module("PS 1", "Power Supply"), _module("Fan 1", "Fan", part="FAN")],
        3: [_module("Slot A", "FRU", part="PWR-C1-1100WAC", serial="SN2")],
    }

    def mock_request(method, url, headers=None, params=None, verify=True, json=None):
        assert method == "GET"
        assert url.endswith("/network-device/module")
        assert params["deviceId"] == "sw-1"
        return _MockResponse({"response": pages[params["offset"]]})

    monkeypatch.setattr(device_power.requests, "request", mock_request)
    modules = get_modules("tok", "sw-1")
    assert [module["name"] for module in modules] == ["PS 1", "Fan 1", "Slot A"]


def test_load_psus_uses_equipment_product_id(monkeypatch):
    def mock_request(method, url, headers=None, params=None, verify=True, json=None):
        assert url.endswith("/network-device/sw-1/equipment")
        assert params["type"] == "PowerSupply"
        return _MockResponse({"response": [{
            "name": "Power Supply Module 1",
            "productId": "PWR-C1-715WAC",
            "serialNumber": "PSU-SN",
            "operationalStateCode": "OK",
            "vendorEquipmentType": "cevModule",
        }]})

    monkeypatch.setattr(device_power.requests, "request", mock_request)
    supplies, error = load_psus("tok", "sw-1")
    assert error == ""
    assert format_psus(supplies) == "Power Supply Module 1|PWR-C1-715WAC|PSU-SN|OK"


def test_empty_equipment_is_an_error_not_a_silent_zero(monkeypatch):
    def mock_request(method, url, headers=None, params=None, verify=True, json=None):
        assert "/module" not in url
        return _MockResponse({"response": []})

    monkeypatch.setattr(device_power.requests, "request", mock_request)
    supplies, error = load_psus("tok", "sw-1")
    assert supplies == []
    assert error == "no PowerSupply equipment"


def test_equipment_failure_falls_back_to_pwr_modules(monkeypatch):
    def mock_request(method, url, headers=None, params=None, verify=True, json=None):
        if url.endswith("/equipment"):
            return _MockResponse({"response": {"message": "no"}}, status_code=500)
        if url.endswith("/module"):
            return _MockResponse({"response": [
                _module("Slot A", "FRU", part="PWR-C5-600WAC", serial="SN9"),
                _module("Fan", "Fan", part="FAN-T2"),
            ]})
        raise AssertionError(url)

    monkeypatch.setattr(device_power.requests, "request", mock_request)
    supplies, error = load_psus("tok", "sw-1")
    assert error == ""
    assert [item["serialNumber"] for item in supplies] == ["SN9"]


def test_parse_csv_skips_filters_preamble():
    text = (
        "Filters\n"
        "Location,Global\n"
        "\n"
        "Device Name,Power Budget,Power Consumed,Power Usage(%)\n"
        "sw1,925,120.5,13\n"
    )
    headers, rows = parse_csv(text)
    assert headers[0] == "Device Name"
    assert "Power Usage(%)" in headers
    assert rows[0]["Device Name"] == "sw1"

    packed = (
        "Filters\n"
        "Location,Global\n"
        "Device Name,IP Address,Power Budget,Power Consumed,Power Usage(%)\n"
        "sw1,10.1.1.1,100,40,40\n"
    )
    headers, rows = parse_csv(packed)
    assert headers[0] == "Device Name"
    assert rows[0]["IP Address"] == "10.1.1.1"

    spaced = (
        "Filters\n"
        "\n"
        "Location, Global\n"
        "\n"
        "Device Name,IP Address,Power Budget,Power Consumed,Power Usage(%)\n"
        "sw1,10.1.1.1,925,120.5,13\n"
    )
    headers, rows = parse_csv(spaced)
    assert headers[headers.index("Power Usage(%)")] == "Power Usage(%)"
    assert "Location" not in headers
    assert rows[0]["Device Name"] == "sw1"


def test_insert_power_remaining_after_usage_column():
    text = (
        "Device Name,Management IP,Power Budget,Power Consumed,Power Usage(%)\n"
        "bldg-EN-access,10.1.1.1,925,120.5,13\n"
        "closet,10.2.2.2,100,40,40\n"
        "bad,10.3.3.3,n/a,1,0\n"
        "full,10.4.4.4,100,100,100\n"
    )
    headers, rows = parse_csv(text)
    headers, rows = insert_power_remaining(headers, rows)
    assert headers == [
        "Device Name",
        "Management IP",
        "Power Budget",
        "Power Consumed",
        "Power Usage(%)",
        "Power Remaining",
    ]
    assert rows[0]["Power Remaining"] == "804.5"
    assert rows[1]["Power Remaining"] == "60"
    assert rows[2]["Power Remaining"] == ""
    assert rows[3]["Power Remaining"] == "0"
    assert find_usage_header(["Power Usage (%)"]) == "Power Usage (%)"

    headers, rows = parse_csv(
        "Device Name,PoE Budget (W),PoE Consumed (W),Power Usage(%)\n"
        'sw1,"1,825 W",120.5W,13\n'
    )
    headers, rows = insert_power_remaining(headers, rows)
    assert rows[0]["Power Remaining"] == "1704.5"

    headers, rows = parse_csv(
        "Device Name,Power Allocation,Power Consumption,Power Usage(%)\n"
        "sw1,925,120.5,13\n"
    )
    headers, rows = insert_power_remaining(headers, rows)
    assert rows[0]["Power Remaining"] == "804.5"

    headers, rows = parse_csv(
        "Device Name,Total PoE Pool,Drawn,Power Usage(%)\n"
        "sw1,925,120.5,13\n"
    )
    headers, rows = insert_power_remaining(
        headers,
        rows,
        budget_name="Total PoE Pool",
        consumed_name="Drawn",
    )
    assert rows[0]["Power Remaining"] == "804.5"

    headers, rows = parse_csv(
        "Device Name,IP Address,Site,Pool,Draw,Power Usage(%)\n"
        "sw1,10.1.1.1,Global,925,120.5,13\n"
    )
    headers, rows = insert_power_remaining(headers, rows)
    assert rows[0]["Power Remaining"] == "804.5"

    headers, rows = parse_csv(
        "Device Name,Power Budget,Power Usage(%)\n"
        "sw1,1000,40\n"
    )
    headers, rows = insert_power_remaining(headers, rows)
    assert rows[0]["Power Remaining"] == "600"

    headers, rows = parse_csv(
        "Device Name,Available Power,Power Usage(%)\n"
        "sw1,804.5,13\n"
    )
    headers, rows = insert_power_remaining(headers, rows)
    assert rows[0]["Power Remaining"] == "804.5"


def test_psu_count_skips_not_present_slots(monkeypatch):
    def mock_request(method, url, headers=None, params=None, verify=True, json=None):
        assert url.endswith("/equipment")
        return _MockResponse({"response": [
            {
                "name": "Switch 1 - Power Supply A",
                "productId": "PWR-C1-715WAC",
                "serialNumber": "SN-A",
                "operationalStateCode": "OK",
            },
            {
                "name": "Switch 1 - Power Supply B",
                "productId": "PWR-C1-715WAC",
                "serialNumber": "",
                "operationalStateCode": "notPresent",
            },
            {
                "name": "Switch 2 - Power Supply A",
                "productId": "PWR-C1-1100WAC",
                "serialNumber": "",
                "operationalState": "Not Present",
            },
        ]})

    monkeypatch.setattr(device_power.requests, "request", mock_request)
    headers = ["Device Name", "Management IP"]
    rows = [{"Device Name": "bldg-EN-access.example.com", "Management IP": "10.1.1.1"}]
    _headers, rows = attach_inventory(headers, rows, [_switch()], "tok")
    assert rows[0]["psu_slots"] == 3
    assert rows[0]["psu_count"] == 1
    assert rows[0]["psu_pid"] == "1 x PWR-C1-715WAC"
    assert rows[0]["psus"] == (
        "Switch 1 - Power Supply A|PWR-C1-715WAC|SN-A|OK\n"
        "Switch 1 - Power Supply B|PWR-C1-715WAC||notPresent\n"
        "Switch 2 - Power Supply A|PWR-C1-1100WAC||Not Present"
    )


def test_format_psus_orders_by_switch_then_slot():
    supplies = [
        {
            "name": "Switch 2 - Power Supply B",
            "productId": "PWR-C5-600WAC",
            "serialNumber": "S2B",
            "operationalStateCode": "OK",
        },
        {
            "name": "Switch 1 - Power Supply B",
            "productId": "PWR-C1-715WAC",
            "serialNumber": "S1B",
            "operationalStateCode": "OK",
        },
        {
            "name": "Power Supply A",
            "description": "Switch 1 - Power Supply A",
            "productId": "PWR-C1-715WAC",
            "serialNumber": "S1A",
            "operationalStateCode": "OK",
        },
        {
            "name": "Power Supply Z",
            "productId": "PWR-C1-350WAC",
            "serialNumber": "SZ",
            "operationalStateCode": "OK",
        },
    ]
    assert format_psus(supplies) == (
        "Power Supply A|PWR-C1-715WAC|S1A|OK\n"
        "Switch 1 - Power Supply B|PWR-C1-715WAC|S1B|OK\n"
        "Switch 2 - Power Supply B|PWR-C5-600WAC|S2B|OK\n"
        "Power Supply Z|PWR-C1-350WAC|SZ|OK"
    )
    assert format_psu_pids(supplies) == (
        "2 x PWR-C1-715WAC\n"
        "1 x PWR-C5-600WAC\n"
        "1 x PWR-C1-350WAC"
    )
    assert format_psus([
        {"name": "Switch 1 Power Supply 2", "productId": "PWR-2", "serialNumber": "2", "operationalStateCode": "OK"},
        {"name": "Switch 1 Power Supply A", "productId": "PWR-A", "serialNumber": "A", "operationalStateCode": "OK"},
    ]) == (
        "Switch 1 Power Supply A|PWR-A|A|OK\n"
        "Switch 1 Power Supply 2|PWR-2|2|OK"
    )
    assert format_psus([
        {"name": "Power Supply B", "productId": "PWR-B", "serialNumber": "B", "operationalStateCode": "OK"},
        {"name": "Power Supply A", "productId": "PWR-A", "serialNumber": "A", "operationalStateCode": "OK"},
    ]) == "Power Supply B|PWR-B|B|OK\nPower Supply A|PWR-A|A|OK"


def test_build_report_request_scopes_global_and_can_override():
    group = {"viewGroupId": "vg-1", "name": "Network Devices", "viewGroupVersion": "2.0.0", "dataCategory": "network"}
    view = {
        "viewId": "view-1",
        "name": "PoE",
        "formats": [{"formatType": "CSV", "name": "CSV"}],
        "filters": [{"name": "Location", "displayName": "Location", "type": "MULTI_SELECT_TREE", "required": True}],
        "fieldGroups": [{
            "fields": [{"name": "powerConsumedPercentage", "displayName": "Power Usage(%)"}],
        }],
    }
    body = build_report_request(group, view, "Global", "switch-power")
    assert body["view"]["filters"][0]["value"] == [{"value": "Global", "displayValue": "Global"}]
    assert body["view"]["format"]["formatType"] == "CSV"
    assert body["view"]["fieldGroups"] == [{
        "fieldGroupName": "response",
        "fieldGroupDisplayName": "response",
        "fields": [{"name": "powerConsumedPercentage", "displayName": "Power Usage(%)"}],
    }]
    assert body["schedule"] == {"type": "SCHEDULE_NOW"}

    other = build_report_request(group, view, "Global/Area", "switch-power")
    assert other["view"]["filters"][0]["value"][0]["value"] == "Global/Area"

    bare = build_report_request(group, {"viewId": "view-1", "name": "PoE"}, "Global", "switch-power")
    names = [field["name"] for field in bare["view"]["fieldGroups"][0]["fields"]]
    assert "powerConsumedPercentage" in names
    assert "powerBudget" in names


def test_attach_inventory_joins_model_and_psu(monkeypatch):
    headers = ["Device Name", "Management IP", "Power Budget", "Power Consumed", "Power Usage(%)", "Power Remaining"]
    rows = [{
        "Device Name": "bldg-EN-access.example.com",
        "Management IP": "10.1.1.1",
        "Power Budget": "925",
        "Power Consumed": "100",
        "Power Usage(%)": "10",
        "Power Remaining": "825",
    }]

    def mock_request(method, url, headers=None, params=None, verify=True, json=None):
        assert url.endswith("/equipment")
        return _MockResponse({"response": [{
            "name": "PSU 1",
            "productId": "PWR-C1-715WAC",
            "serialNumber": "PSU-SN",
            "operationalStateCode": "OK",
        }]})

    monkeypatch.setattr(device_power.requests, "request", mock_request)
    headers, rows = attach_inventory(headers, rows, [_switch()], "tok")
    assert headers[-6:] == ["platformId", "psu_slots", "psu_count", "psu_pid", "psus", "psu_error"]
    assert rows[0]["platformId"] == "1 x C9300-48P"
    assert rows[0]["psu_slots"] == 1
    assert rows[0]["psu_count"] == 1
    assert rows[0]["psu_pid"] == "1 x PWR-C1-715WAC"
    assert "PSU-SN" in rows[0]["psus"]
    assert rows[0]["psu_error"] == ""


def _stub_report_submit(monkeypatch, report_id="rep-1"):
    monkeypatch.setattr(
        device_power,
        "find_poe_view",
        lambda token, **_kwargs: (
            {"viewGroupId": "g", "name": "Network Devices"},
            {},
            {"viewId": "v", "name": "PoE"},
        ),
    )
    monkeypatch.setattr(device_power, "create_report", lambda token, body, **_kwargs: report_id)


def test_download_accepts_json_and_retries_406(monkeypatch):
    seen = []
    csv_text = "Device Name,Management IP\nbldg,10.1.1.1\n"

    def mock_request(method, url, headers=None, params=None, verify=True, json=None):
        seen.append(dict(headers))
        if len(seen) == 1:
            return _MockResponse(text="Http Error Code:406", status_code=406)
        return _MockResponse(text=csv_text, headers={"Content-Type": "application/octet-stream"})

    monkeypatch.setattr(device_power.requests, "request", mock_request)
    assert download_report_csv("tok", "rep-1", "exec-1") == csv_text
    assert seen[0]["Accept"] == "application/json"
    assert "text/csv" not in seen[0]["Accept"]
    assert seen[1]["Accept"] == "*/*"
    assert "Content-Type" not in seen[1]


def test_download_keeps_csv_labeled_as_json(monkeypatch):
    csv_text = "Device Name,Management IP\nbldg,10.1.1.1\n"

    def mock_request(method, url, headers=None, params=None, verify=True, json=None):
        assert headers["Accept"] == "application/json"
        return _MockResponse(text=csv_text, headers={"Content-Type": "application/json"})

    monkeypatch.setattr(device_power.requests, "request", mock_request)
    assert download_report_csv("tok", "rep-1", "exec-1") == csv_text


def test_failed_download_does_not_delete_report(monkeypatch, capsys):
    _stub_report_submit(monkeypatch)
    deleted = []
    monkeypatch.setattr(
        device_power,
        "wait_for_execution",
        lambda token, report_id, timeout, **_kwargs: "exec-1",
    )
    monkeypatch.setattr(device_power, "delete_report", lambda *args, **kwargs: deleted.append(args))

    def fail_download(token, report_id, execution_id, **_kwargs):
        raise Exception("Failed to download PoE report: HTTP 406 Http Error Code:406")

    monkeypatch.setattr(device_power, "download_report_csv", fail_download)
    monkeypatch.setattr(device_power, "get_all_devices", lambda token, **_kwargs: [])
    try:
        collect_report_context("tok")
        raised = False
    except Exception as exc:
        raised = "HTTP 406" in str(exc)
    assert raised
    assert deleted == []
    assert "Left PoE report rep-1 in place" in capsys.readouterr().out


def test_load_switch_psus_stops_between_devices(monkeypatch):
    calls = []
    stop = threading.Event()

    def mock_load(token, device_id, **_kwargs):
        calls.append(device_id)
        stop.set()
        return [], ""

    monkeypatch.setattr(device_power, "load_psus", mock_load)
    devices = [
        _switch(),
        _switch(id="sw-2", hostname="other.example.com", managementIpAddress="10.2.2.2"),
        _switch(id="rtr-1", hostname="wan.example.com", family="Routers", managementIpAddress="10.3.3.3"),
    ]
    cache = load_switch_psus("tok", devices, stop)
    assert calls == ["sw-1"]
    assert list(cache) == ["sw-1"]


def test_psus_load_while_report_waits(monkeypatch):
    started = threading.Event()
    _stub_report_submit(monkeypatch)

    def wait(token, report_id, timeout, **_kwargs):
        assert started.wait(2)
        return "exec-1"

    def mock_load(token, device_id, **_kwargs):
        started.set()
        return [{"name": "PSU 1", "productId": "PWR-C1-715WAC", "serialNumber": "PSU-SN", "operationalStateCode": "OK"}], ""

    monkeypatch.setattr(device_power, "wait_for_execution", wait)
    monkeypatch.setattr(device_power, "load_psus", mock_load)
    monkeypatch.setattr(
        device_power,
        "download_report_csv",
        lambda token, report_id, execution_id, **_kwargs: "Device Name,Management IP\na,10.1.1.1\n",
    )
    monkeypatch.setattr(device_power, "delete_report", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        device_power,
        "get_all_devices",
        lambda token, **_kwargs: [
            _switch(),
            _switch(id="rtr-1", hostname="wan.example.com", family="Routers", managementIpAddress="10.9.9.9"),
        ],
    )
    csv_text, _usage, devices, cache = collect_report_context("tok")
    assert "Device Name" in csv_text
    assert len(devices) == 2
    assert list(cache) == ["sw-1"]
    assert cache["sw-1"][0][0]["productId"] == "PWR-C1-715WAC"


def test_report_failure_stops_prefetch(monkeypatch):
    _stub_report_submit(monkeypatch)
    deleted = []
    monkeypatch.setattr(device_power, "delete_report", lambda *args, **kwargs: deleted.append(args))

    def wait(token, report_id, timeout, **_kwargs):
        raise Exception("PoE report failed: boom")

    def fake_load(token, devices, stop_event=None, **_kwargs):
        assert stop_event is not None
        assert stop_event.wait(2)
        return {}

    monkeypatch.setattr(device_power, "wait_for_execution", wait)
    monkeypatch.setattr(device_power, "load_switch_psus", fake_load)
    monkeypatch.setattr(
        device_power,
        "get_all_devices",
        lambda token, **_kwargs: [_switch(), _switch(id="sw-2")],
    )
    try:
        collect_report_context("tok")
        raised = False
    except Exception as exc:
        raised = "PoE report failed" in str(exc)
    assert raised
    assert deleted == []


def test_attach_inventory_uses_psu_cache(monkeypatch):
    headers = ["Device Name", "Management IP"]
    rows = [{"Device Name": "bldg-EN-access.example.com", "Management IP": "10.1.1.1"}]

    def mock_request(method, url, headers=None, params=None, verify=True, json=None):
        raise AssertionError(url)

    monkeypatch.setattr(device_power.requests, "request", mock_request)
    cache = {"sw-1": ([{
        "name": "PSU 1",
        "productId": "PWR-C1-715WAC",
        "serialNumber": "PSU-SN",
        "operationalStateCode": "OK",
    }], "")}
    headers, rows = attach_inventory(headers, rows, [_switch()], "tok", cache)
    assert rows[0]["psu_pid"] == "1 x PWR-C1-715WAC"
    assert rows[0]["platformId"] == "1 x C9300-48P"
    assert rows[0]["psu_count"] == 1
    assert rows[0]["psu_error"] == ""

    stack = [
        _switch(id="sw-1", platformId="C9300-48P"),
        _switch(id="sw-2", hostname="bldg-EN-access.example.com", platformId="C9300-48P", managementIpAddress="10.1.1.1"),
        _switch(id="sw-3", hostname="bldg-EN-access.example.com", platformId="C9300-24U", managementIpAddress="10.1.1.1"),
    ]
    cache["sw-2"] = ([{
        "name": "PSU 2",
        "productId": "PWR-C1-715WAC",
        "serialNumber": "SN2",
        "operationalStateCode": "OK",
    }], "")
    cache["sw-3"] = ([{
        "name": "PSU 3",
        "productId": "PWR-C1-350WAC",
        "serialNumber": "SN3",
        "operationalStateCode": "OK",
    }], "")
    _headers, stacked = attach_inventory(headers, rows, stack, "tok", cache)
    assert stacked[0]["platformId"] == "2 x C9300-48P\n1 x C9300-24U"
    assert stacked[0]["psu_pid"] == "2 x PWR-C1-715WAC\n1 x PWR-C1-350WAC"
    assert stacked[0]["psus"] == (
        "PSU 1|PWR-C1-715WAC|PSU-SN|OK\n"
        "PSU 2|PWR-C1-715WAC|SN2|OK\n"
        "PSU 3|PWR-C1-350WAC|SN3|OK"
    )


def test_export_xlsx_stores_number_columns_as_numbers(tmp_path):
    path = tmp_path / "numbers.xlsx"
    headers = ["Device Name", "Management IP", "Power Budget", "Note", "psu_count"]
    rows = [
        {
            "Device Name": "a",
            "Management IP": "10.1.1.1",
            "Power Budget": "99",
            "Note": "100",
            "psu_count": 2,
        },
        {
            "Device Name": "b",
            "Management IP": "10.2.2.2",
            "Power Budget": "1,000",
            "Note": "n/a",
            "psu_count": 10,
        },
        {
            "Device Name": "c",
            "Management IP": "10.3.3.3",
            "Power Budget": "1,825.5",
            "Note": "12",
            "psu_count": "",
        },
    ]
    assert export_xlsx(headers, rows, path)

    sheet = load_workbook(path).active
    budget = [sheet.cell(row, 3).value for row in range(2, 5)]
    assert budget == [99, 1000, 1825.5]
    assert [sheet.cell(row, 3).number_format for row in (2, 3)] == ["#,##0", "#,##0"]
    assert sheet.cell(4, 3).number_format == "#,##0.0"
    assert sheet.cell(2, 2).value == "10.1.1.1"
    assert [sheet.cell(row, 4).value for row in range(2, 5)] == ["100", "n/a", "12"]
    assert sheet.cell(2, 5).value == 2
    assert sheet.cell(4, 5).value is None


def test_main_writes_xlsx(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("power_report.get_token", lambda *args, **kwargs: "tok")
    csv_text = (
        "Device Name,Management IP,Power Budget,Power Consumed,Power Usage(%)\n"
        "bldg-EN-access.example.com,10.1.1.1,925,120.5,13\n"
    )
    cache = {"sw-1": ([{
        "name": "PSU 1",
        "productId": "PWR-C1-715WAC",
        "serialNumber": "PSU-SN",
        "operationalStateCode": "OK",
    }], "")}

    def mock_collect(token, site="Global", timeout=600, name=None, **_kwargs):
        assert site == "Global/Area"
        return csv_text, {"usage": "Power Usage(%)"}, [_switch()], cache

    monkeypatch.setattr("power_report.collect_report_context", mock_collect)
    rc = main(["-o", "site_power", "--site", "Global/Area"])
    assert rc == 0

    sheet = load_workbook(tmp_path / "site_power.xlsx").active
    headers = [cell.value for cell in next(sheet.iter_rows(min_row=1, max_row=1))]
    assert headers[headers.index("Power Usage(%)") + 1] == "Power Remaining"
    values = [cell.value for cell in next(sheet.iter_rows(min_row=2, max_row=2))]
    row = dict(zip(headers, values))
    assert row["Power Remaining"] == 804.5
    assert row["Power Budget"] == 925
    assert row["Management IP"] == "10.1.1.1"
    assert row["platformId"] == "1 x C9300-48P"
    assert row["psu_slots"] == 1
    assert row["psu_count"] == 1
    assert row["psu_pid"] == "1 x PWR-C1-715WAC"
    assert "PSU-SN" in row["psus"]


def test_main_prefixes_each_controller_and_continues(monkeypatch, tmp_path):
    from config import Controller

    site_a = Controller("site_a", "10.1.1.1", 443, "Basic YQ==", False)
    site_b = Controller("site_b", "10.2.2.2", 443, "Basic Yg==", False)
    monkeypatch.setattr("config.load_controllers", lambda path=None: [site_a, site_b])
    seen = []

    def fake_token(controller=None):
        seen.append(controller.name)
        if controller.name == "site_a":
            raise Exception("auth failed")
        return "tok"

    monkeypatch.setattr("power_report.get_token", fake_token)
    csv_text = (
        "Device Name,Management IP,Power Budget,Power Consumed,Power Usage(%)\n"
        "bldg-EN-access.example.com,10.1.1.1,925,120.5,13\n"
    )

    def mock_collect(token, site="Global", timeout=600, name=None, controller=None):
        return (
            csv_text,
            {"usage": "Power Usage(%)", "budget": "Power Budget", "consumed": "Power Consumed"},
            [],
            {},
        )

    monkeypatch.setattr("power_report.collect_report_context", mock_collect)
    monkeypatch.chdir(tmp_path)
    rc = main(["--all", "-o", "site_power"])
    assert rc == 1
    assert seen == ["site_a", "site_b"]
    assert (tmp_path / "site_b_site_power.xlsx").is_file()
    assert not (tmp_path / "site_a_site_power.xlsx").exists()
    assert not (tmp_path / "site_power.xlsx").exists()
