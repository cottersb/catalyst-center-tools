"""Tests for shared command-runner resync/retry helpers in run_commands."""

from run_commands import (
    find_retry_uuids,
    merge_records,
    record_needs_retry,
)

EXPECTED = [
    "show cdp neighbors detail",
    "show isis neighbors",
]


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
    assert record_needs_retry(bad, expected_commands=EXPECTED) is True

    good = {
        "deviceUuid": "u2",
        "commandResponses": {
            "SUCCESS": {
                "show cdp neighbors detail": (
                    "Device ID: x\nInterface: Gi1/0/1,  Port ID (outgoing port): Gi1/0/2"
                ),
                "show isis neighbors": (
                    "System Id       Type Interface   IP Address      State Holdtime Circuit Id\n"
                    "SW-EN-01        L2   Gi1/0/1     10.0.0.1        UP    25       01\n"
                ),
            },
            "FAILURE": {},
        },
    }
    assert record_needs_retry(good, expected_commands=EXPECTED) is False


def test_record_needs_retry_missing_expected_command():
    partial = {
        "deviceUuid": "u3",
        "commandResponses": {
            "SUCCESS": {
                "show cdp neighbors detail": "Device ID: x\nInterface: Gi1/0/1,  Port ID (outgoing port): Gi1/0/2",
            },
            "FAILURE": {},
        },
    }
    assert record_needs_retry(partial, expected_commands=EXPECTED) is True
    # Without expected_commands, missing SUCCESS keys alone do not force retry
    assert record_needs_retry(partial) is False


def test_find_retry_uuids_includes_missing_and_failed():
    requested = ["a", "b", "c"]
    records = [
        {
            "deviceUuid": "a",
            "commandResponses": {
                "SUCCESS": {
                    "show cdp neighbors detail": (
                        "Device ID: x\nInterface: Gi1/0/1,  Port ID (outgoing port): Gi1/0/2"
                    ),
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
                    "show cdp neighbors detail": (
                        "Device is not accessible due to being ping reachable"
                    ),
                },
            },
        },
    ]
    # c missing entirely; b failed
    assert find_retry_uuids(records, requested, expected_commands=EXPECTED) == [
        "b",
        "c",
    ]


def test_merge_records_prefers_retry():
    base = [{"deviceUuid": "a", "v": 1}, {"deviceUuid": "b", "v": 1}]
    retry = [{"deviceUuid": "b", "v": 2}]
    merged = {r["deviceUuid"]: r["v"] for r in merge_records(base, retry)}
    assert merged == {"a": 1, "b": 2}
