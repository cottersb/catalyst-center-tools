import csv
import json
from pathlib import Path

import pytest
import requests

from sites import (
    build_update_payload,
    extract_task_id,
    get_buildings,
    parse_building,
    update_building,
)
from update_buildings import (
    fields_changed,
    index_buildings,
    load_csv_rows,
    match_building,
    merge_update_fields,
)


def _building_site(
    site_id,
    name,
    hierarchy,
    address,
    latitude,
    longitude,
    country="United States",
):
    return {
        "id": site_id,
        "name": name,
        "siteNameHierarchy": hierarchy,
        "type": "building",
        "additionalInfo": [
            {
                "nameSpace": "Location",
                "attributes": {
                    "type": "building",
                    "address": address,
                    "latitude": str(latitude),
                    "longitude": str(longitude),
                    "country": country,
                },
            }
        ],
    }


class _MockResponse:
    def __init__(self, json_data, status_code=200, text=None):
        self._json = json_data
        self.status_code = status_code
        self.text = text if text is not None else json.dumps(json_data)

    def json(self):
        return self._json

    def raise_for_status(self):
        if not (200 <= self.status_code < 300):
            raise requests.exceptions.HTTPError(f"Status {self.status_code}")


def test_parse_building_extracts_location():
    raw = _building_site(
        "b1",
        "HQ",
        "Global/Region/Site/HQ",
        "123 Main St",
        37.4,
        -121.9,
    )
    parsed = parse_building(raw)
    assert parsed["site_id"] == "b1"
    assert parsed["name"] == "HQ"
    assert parsed["parent_name"] == "Global/Region/Site"
    assert parsed["address"] == "123 Main St"
    assert parsed["latitude"] == 37.4
    assert parsed["longitude"] == -121.9
    assert parsed["country"] == "United States"


def test_build_update_payload_shape():
    payload = build_update_payload(
        name="HQ",
        parent_name="Global/Region/Site",
        latitude=37.0,
        longitude=-122.0,
        address="1 Example Street",
        country="United States",
    )
    assert payload["type"] == "building"
    b = payload["site"]["building"]
    assert b["name"] == "HQ"
    assert b["parentName"] == "Global/Region/Site"
    assert b["latitude"] == 37.0
    assert b["longitude"] == -122.0
    assert b["address"].startswith("1 Example")
    assert b["country"] == "United States"


def test_get_buildings_pagination(monkeypatch):
    pages = {
        1: [_building_site(f"b{i}", f"B{i}", f"Global/B{i}", "A", 1.0, 2.0) for i in range(1, 501)],
        501: [_building_site("b501", "B501", "Global/B501", "A", 1.0, 2.0)],
    }

    def mock_get(url, headers=None, params=None, verify=True):
        offset = int(params.get("offset", 1))
        assert params.get("type") == "building"
        items = pages.get(offset, [])
        return _MockResponse({"response": items})

    monkeypatch.setattr(requests, "get", mock_get)
    buildings = get_buildings(token="t")
    assert len(buildings) == 501
    assert buildings[0]["site_id"] == "b1"
    assert buildings[-1]["site_id"] == "b501"


def test_update_building_put(monkeypatch):
    captured = {}

    def mock_put(url, headers=None, data=None, verify=True):
        captured["url"] = url
        captured["headers"] = headers
        captured["data"] = json.loads(data)
        return _MockResponse({
            "response": {"taskId": "task-1", "url": "/api/v1/task/task-1"},
        })

    monkeypatch.setattr(requests, "put", mock_put)
    payload = build_update_payload("HQ", "Global/Region", 1.0, 2.0, address="x", country="US")
    resp = update_building("tok", "site-123", payload)
    assert "site-123" in captured["url"]
    assert captured["headers"]["__persistbapioutput"] == "true"
    assert captured["headers"]["X-Auth-Token"] == "tok"
    assert captured["data"]["type"] == "building"
    assert extract_task_id(resp) == "task-1"


def test_match_and_merge_from_csv(tmp_path):
    buildings = [
        parse_building(
            _building_site(
                "id-1",
                "HQ",
                "Global/Region/Site/HQ",
                "Old Address",
                10.0,
                20.0,
                country="United States",
            )
        )
    ]
    by_id, by_hier, by_np = index_buildings(buildings)

    csv_path = tmp_path / "fix.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=[
            "site_id", "name", "parent_name", "site_name_hierarchy",
            "address", "latitude", "longitude", "country",
        ])
        writer.writeheader()
        writer.writerow({
            "site_id": "id-1",
            "name": "",
            "parent_name": "",
            "site_name_hierarchy": "",
            "address": "New Address",
            "latitude": "37.4",
            "longitude": "-121.9",
            "country": "United States",
        })

    rows = load_csv_rows(csv_path)
    matched = match_building(rows[0], by_id, by_hier, by_np)
    assert matched["site_id"] == "id-1"

    fields = merge_update_fields(rows[0], matched)
    assert fields["address"] == "New Address"
    assert fields["latitude"] == 37.4
    assert fields["name"] == "HQ"  # preserved from live
    assert fields["parent_name"] == "Global/Region/Site"

    changes = fields_changed(matched, fields)
    assert "address" in changes
    assert "latitude" in changes
    assert "longitude" in changes


def test_match_by_hierarchy():
    buildings = [
        parse_building(
            _building_site("id-2", "Branch", "Global/Region/Site/Branch", "A", 1.0, 2.0)
        )
    ]
    by_id, by_hier, by_np = index_buildings(buildings)
    row = {
        "site_id": "",
        "site_name_hierarchy": "Global/Region/Site/Branch",
        "name": "",
        "parent_name": "",
        "address": "B",
        "latitude": "3",
        "longitude": "4",
        "country": "",
    }
    assert match_building(row, by_id, by_hier, by_np)["site_id"] == "id-2"
