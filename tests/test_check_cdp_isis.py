from check_cdp_isis import (
    analyze_records,
    filter_scoped_devices,
    find_gaps_for_device,
    find_retry_uuids,
    hostname_in_scope,
    merge_records,
    normalize_hostname,
    normalize_interface,
    parse_cdp_neighbors_detail,
    parse_isis_neighbors,
    peer_in_scope,
    record_needs_retry,
)


CDP_DETAIL = """
-------------------------
Device ID: sw-en-01.lab.local
Entry address(es):
  IP address: 10.1.1.1
Platform: cisco C9300-48P,  Capabilities: Router Switch IGMP
Interface: GigabitEthernet1/0/1,  Port ID (outgoing port): GigabitEthernet1/0/2
Holdtime : 150 sec

-------------------------
Device ID: ap-3800.lab.local
Entry address(es):
  IP address: 10.1.1.50
Platform: cisco AIR,  Capabilities: Trans-Bridge
Interface: GigabitEthernet1/0/10,  Port ID (outgoing port): GigabitEthernet0
Holdtime : 120 sec

-------------------------
Device ID: SW-BN-02
Entry address(es):
  IP address: 10.1.1.2
Platform: cisco C9500,  Capabilities: Router Switch
Interface: TenGigabitEthernet1/1/1,  Port ID (outgoing port): TenGigabitEthernet1/1/1
Holdtime : 140 sec
"""

ISIS = """
Tag null:
System Id       Type Interface              IP Address      State Holdtime Circuit Id
SW-EN-01        L2   Gi1/0/1                10.1.1.1        UP    24       01
SW-CP-01        L2   Gi1/0/5                10.1.1.5        UP    22       02
"""


def test_hostname_markers():
    assert hostname_in_scope("SITE-EN-CORE-01")
    assert hostname_in_scope("site-in-dist-02.example.com")
    assert hostname_in_scope("x-cp-y")
    assert hostname_in_scope("a-bn-b")
    assert hostname_in_scope("SITE-DS-01")
    assert hostname_in_scope("site-ds-agg-02.example.com")
    assert not hostname_in_scope("ACCESS-SW-01")
    assert not hostname_in_scope("")


def test_normalize_interface():
    assert normalize_interface("GigabitEthernet1/0/1") == normalize_interface("Gi1/0/1")
    assert normalize_interface("Gig 1/0/1") == normalize_interface("gi1/0/1")
    assert normalize_interface("TenGigabitEthernet1/1/1") == normalize_interface("Te1/1/1")


def test_parse_cdp_detail():
    nbrs = parse_cdp_neighbors_detail(CDP_DETAIL)
    assert len(nbrs) == 3
    assert nbrs[0]["neighbor"] == "sw-en-01.lab.local"
    assert "GigabitEthernet1/0/1" in nbrs[0]["local_interface"]
    assert nbrs[2]["neighbor"] == "SW-BN-02"


def test_parse_isis():
    nbrs = parse_isis_neighbors(ISIS)
    assert len(nbrs) == 2
    assert normalize_hostname(nbrs[0]["system_id"]) == "SW-EN-01"
    assert normalize_interface(nbrs[0]["interface"]) == "gi1/0/1"
    assert nbrs[0]["state"] == "UP"


def test_find_gaps_cdp_without_isis():
    markers = ("-EN-", "-IN-", "-CP-", "-BN-")
    scoped_norms = {"SW-EN-01", "SW-BN-02", "LOCAL-EN-01", "SW-CP-01"}
    cdp = parse_cdp_neighbors_detail(CDP_DETAIL)
    isis = parse_isis_neighbors(ISIS)

    # LOCAL-EN-01 has CDP to SW-EN-01 on Gi1/0/1 WITH isis, and CDP to SW-BN-02 on Te WITHOUT isis
    gaps = find_gaps_for_device("LOCAL-EN-01", cdp, isis, markers, scoped_norms)
    assert len(gaps) == 1
    assert gaps[0]["cdp_neighbor"] == "SW-BN-02"
    assert "no ISIS" in gaps[0]["reason"] or "does not match" in gaps[0]["reason"]


def test_ap_neighbor_ignored():
    markers = ("-EN-", "-IN-", "-CP-", "-BN-")
    scoped_norms = {"LOCAL-EN-01"}
    cdp = parse_cdp_neighbors_detail(CDP_DETAIL)
    # Only AP would be ignored; EN and BN are in scope by marker on peer name
    assert peer_in_scope("ap-3800.lab.local", markers, scoped_norms) is False
    assert peer_in_scope("sw-en-01.lab.local", markers, scoped_norms) is True


def test_filter_scoped_devices():
    devices = [
        {"hostname": "SITE-EN-01", "id": "1"},
        {"hostname": "SITE-ACCESS-01", "id": "2"},
        {"hostname": "SITE-BN-CORE", "id": "3"},
        {"hostname": "SITE-DS-01", "id": "4"},
    ]
    scoped = filter_scoped_devices(devices)
    assert {d["hostname"] for d in scoped} == {"SITE-EN-01", "SITE-BN-CORE", "SITE-DS-01"}


def test_record_needs_retry_ping_reachable():
    bad = {
        "deviceUuid": "u1",
        "commandResponses": {
            "SUCCESS": {},
            "FAILURE": {
                "show cdp neighbors detail": (
                    "Device is not accessible due to not being ping reachable"
                ),
            },
        },
    }
    assert record_needs_retry(bad) is True

    good = {
        "deviceUuid": "u2",
        "commandResponses": {
            "SUCCESS": {
                "show cdp neighbors detail": "Device ID: x\nInterface: Gi1/0/1,  Port ID (outgoing port): Gi1/0/2",
                "show isis neighbors": (
                    "System Id       Type Interface   IP Address      State Holdtime Circuit Id\n"
                    "SW-EN-01        L2   Gi1/0/1     10.0.0.1        UP    25       01\n"
                ),
            },
            "FAILURE": {},
        },
    }
    assert record_needs_retry(good) is False


def test_find_retry_uuids_includes_missing_and_failed():
    requested = ["a", "b", "c"]
    records = [
        {
            "deviceUuid": "a",
            "commandResponses": {
                "SUCCESS": {
                    "show cdp neighbors detail": "Device ID: x\nInterface: Gi1/0/1,  Port ID (outgoing port): Gi1/0/2",
                    "show isis neighbors": (
                        "System Id       Type Interface   IP Address      State Holdtime Circuit Id\n"
                        "SW-EN-01        L2   Gi1/0/1     10.0.0.1        UP    25       01\n"
                    ),
                },
                "FAILURE": {},
            },
        },
        {
            "deviceUuid": "b",
            "commandResponses": {
                "SUCCESS": {},
                "FAILURE": {
                    "show cdp neighbors detail": "Device is not accessible due to being ping reachable",
                },
            },
        },
    ]
    # c missing entirely; b failed
    assert find_retry_uuids(records, requested) == ["b", "c"]


def test_merge_records_prefers_retry():
    base = [{"deviceUuid": "a", "v": 1}, {"deviceUuid": "b", "v": 1}]
    retry = [{"deviceUuid": "b", "v": 2}]
    merged = {r["deviceUuid"]: r["v"] for r in merge_records(base, retry)}
    assert merged == {"a": 1, "b": 2}


def test_analyze_records_end_to_end():
    markers = ("-EN-", "-IN-", "-CP-", "-BN-")
    devices = {
        "uuid-1": {"hostname": "LOCAL-EN-01", "id": "uuid-1"},
    }
    record = {
        "deviceUuid": "uuid-1",
        "commandResponses": {
            "SUCCESS": {
                "show cdp neighbors detail": CDP_DETAIL,
                "show isis neighbors": ISIS,
            },
            "FAILURE": {},
        },
    }
    scoped_norms = {"LOCAL-EN-01", "SW-EN-01", "SW-BN-02", "SW-CP-01"}
    gaps, summaries, issues = analyze_records([record], devices, markers, scoped_norms)
    assert summaries[0]["gaps"] == 1
    assert gaps[0]["local_hostname"] == "LOCAL-EN-01"
    assert gaps[0]["cdp_neighbor"] == "SW-BN-02"
    assert not issues
