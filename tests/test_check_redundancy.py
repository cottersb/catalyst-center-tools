from check_redundancy import (
    classify_cdp_links,
    classify_role,
    evaluate_device,
    analyze_records,
)


def test_classify_role_requires_dashed_markers():
    assert classify_role("SITE-EN-01") == "EN"
    assert classify_role("site-in-dist-02.example.com") == "IN"
    assert classify_role("CORE-BN-A") == "BN"
    assert classify_role("EDGE-CP-01") == "CP"
    assert classify_role("AGG-DS-01") == "DS"
    assert classify_role("WAN-FR-01") == "FR"
    assert classify_role("DIST-DP-01") == "DP"
    # Bare tokens without -ROLE- dashes do not match
    assert classify_role("SITEEN01") is None
    assert classify_role("ACCESS-SW-01") is None


def test_en_uplinks_include_daisy_chain_in_dp_and_ds():
    cdp = [
        {"neighbor": "SITE-EN-02", "local_interface": "Gi1/0/1", "remote_interface": "Gi1/0/2"},
        {"neighbor": "SITE-IN-01", "local_interface": "Te1/1/1", "remote_interface": "Te1/1/1"},
        {"neighbor": "SITE-DP-01", "local_interface": "Te1/1/2", "remote_interface": "Te1/0/1"},
        {"neighbor": "SITE-DS-01", "local_interface": "Te1/1/3", "remote_interface": "Te1/0/1"},
        {"neighbor": "ap-3800.example.com", "local_interface": "Gi1/0/10", "remote_interface": "Gi0"},
    ]
    buckets = classify_cdp_links(cdp, "EN")
    assert len(buckets["uplinks"]) == 4
    assert {u["neighbor"] for u in buckets["uplinks"]} == {
        "SITE-EN-02",
        "SITE-IN-01",
        "SITE-DP-01",
        "SITE-DS-01",
    }
    assert buckets["interconnects"] == []
    assert len(buckets["unknown"]) == 1


def test_in_uplinks_to_bn_interconnects_to_in():
    cdp = [
        {"neighbor": "SITE-BN-01", "local_interface": "Te1/0/1", "remote_interface": "Te1/0/1"},
        {"neighbor": "SITE-BN-02", "local_interface": "Te1/0/2", "remote_interface": "Te1/0/1"},
        {"neighbor": "SITE-IN-02", "local_interface": "Te1/1/1", "remote_interface": "Te1/1/1"},
        {"neighbor": "SITE-EN-01", "local_interface": "Gi1/0/1", "remote_interface": "Te1/1/1"},
    ]
    buckets = classify_cdp_links(cdp, "IN")
    assert {u["neighbor"] for u in buckets["uplinks"]} == {"SITE-BN-01", "SITE-BN-02"}
    assert {i["neighbor"] for i in buckets["interconnects"]} == {"SITE-IN-02"}
    assert {o["neighbor"] for o in buckets["other_role"]} == {"SITE-EN-01"}


def test_bn_uplinks_to_fr_interconnects_to_bn():
    cdp = [
        {"neighbor": "SITE-FR-01", "local_interface": "Hu1/0/1", "remote_interface": "Hu1/0/1"},
        {"neighbor": "SITE-BN-02", "local_interface": "Hu1/0/2", "remote_interface": "Hu1/0/2"},
        {"neighbor": "SITE-IN-01", "local_interface": "Te1/0/1", "remote_interface": "Te1/0/1"},
    ]
    buckets = classify_cdp_links(cdp, "BN")
    assert len(buckets["uplinks"]) == 1
    assert buckets["uplinks"][0]["neighbor"] == "SITE-FR-01"
    assert len(buckets["interconnects"]) == 1
    assert buckets["interconnects"][0]["neighbor"] == "SITE-BN-02"
    assert len(buckets["other_role"]) == 1


def test_ds_and_cp_uplink_targets():
    ds = classify_cdp_links(
        [
            {"neighbor": "SITE-IN-01", "local_interface": "Te1/0/1", "remote_interface": "x"},
            {"neighbor": "SITE-BN-01", "local_interface": "Te1/0/2", "remote_interface": "x"},
        ],
        "DS",
    )
    assert len(ds["uplinks"]) == 2

    cp = classify_cdp_links(
        [
            {"neighbor": "SITE-BN-01", "local_interface": "Te1/0/1", "remote_interface": "x"},
            {"neighbor": "SITE-IN-01", "local_interface": "Te1/0/2", "remote_interface": "x"},
        ],
        "CP",
    )
    assert len(cp["uplinks"]) == 2


def test_evaluate_device_pass_fail():
    one_uplink = [
        {"neighbor": "SITE-IN-01", "local_interface": "Te1/0/1", "remote_interface": "Te1/0/1"},
    ]
    fail = evaluate_device("SITE-EN-01", one_uplink, min_uplinks=2)
    assert fail["status"] == "FAIL"
    assert fail["uplink_count"] == 1
    assert fail["role"] == "EN"

    two_uplinks = one_uplink + [
        {"neighbor": "SITE-DP-01", "local_interface": "Te1/0/2", "remote_interface": "Te1/0/1"},
    ]
    ok = evaluate_device("SITE-EN-01", two_uplinks, min_uplinks=2)
    assert ok["status"] == "PASS"
    assert ok["uplink_count"] == 2


def test_bn_single_fr_fails_even_with_interconnect():
    """Interconnects must not count toward min uplinks."""
    cdp = [
        {"neighbor": "SITE-FR-01", "local_interface": "Hu1/0/1", "remote_interface": "Hu1/0/1"},
        {"neighbor": "SITE-BN-02", "local_interface": "Hu1/0/2", "remote_interface": "Hu1/0/2"},
        {"neighbor": "SITE-BN-03", "local_interface": "Hu1/0/3", "remote_interface": "Hu1/0/3"},
    ]
    result = evaluate_device("SITE-BN-01", cdp, min_uplinks=2)
    assert result["status"] == "FAIL"
    assert result["uplink_count"] == 1
    assert result["interconnect_count"] == 2


def test_analyze_records_from_command_runner_payload():
    records = [
        {
            "deviceUuid": "u1",
            "commandResponses": {
                "SUCCESS": {
                    "show cdp neighbors detail": (
                        "-------------------------\n"
                        "Device ID: SITE-IN-01\n"
                        "Interface: TenGigabitEthernet1/0/1,  "
                        "Port ID (outgoing port): TenGigabitEthernet1/0/1\n"
                        "-------------------------\n"
                        "Device ID: SITE-IN-02\n"
                        "Interface: TenGigabitEthernet1/0/2,  "
                        "Port ID (outgoing port): TenGigabitEthernet1/0/2\n"
                    ),
                },
                "FAILURE": {},
            },
        }
    ]
    uuid_to_device = {"u1": {"hostname": "SITE-EN-01", "id": "u1"}}
    summaries, link_rows, issues = analyze_records(
        records, uuid_to_device, min_uplinks=2
    )
    assert not issues
    assert summaries[0]["status"] == "PASS"
    assert summaries[0]["uplink_count"] == 2
    assert len(link_rows) == 2
    assert all(r["link_type"] == "uplink" for r in link_rows)


def _run_redundancy(monkeypatch, tmp_path, cdp_text, *flags):
    import check_redundancy
    from config import Controller

    device = {"id": "u1", "hostname": "SITE-EN-01"}
    record = {"deviceUuid": "u1", "commandResponses": {"SUCCESS": {"show cdp neighbors detail": cdp_text}}}
    controller = Controller("lab", "lab.example.test", 443, "Basic x", False)
    monkeypatch.setattr(check_redundancy, "login", lambda c: "tok")
    monkeypatch.setattr(check_redundancy, "scoped_inventory", lambda token, c, markers: [device])
    monkeypatch.setattr(check_redundancy, "run_commands_for_args", lambda *a, **k: [record])
    monkeypatch.chdir(tmp_path)
    args = check_redundancy.build_parser().parse_args(["-o", "out", *flags])
    return check_redundancy._run_one(args, controller, False)


def test_findings_exit_zero_unless_strict_and_a_clean_run_with_0(monkeypatch, tmp_path, capsys):
    one_uplink = (
        "Device ID: SITE-IN-01\nInterface: GigabitEthernet1/0/1,  "
        "Port ID (outgoing port): GigabitEthernet1/0/2\n"
    )
    assert _run_redundancy(monkeypatch, tmp_path, one_uplink) == 0
    assert capsys.readouterr().out.splitlines()[-1] == (
        "Audit complete: 1 finding reported (see the lists above). Exit status 0."
    )
    assert _run_redundancy(monkeypatch, tmp_path, one_uplink, "--fail-on-findings") == 2
    assert capsys.readouterr().out.splitlines()[-1] == (
        "Exit status 2: findings reported (see the lists above)"
    )
    two_uplinks = one_uplink + (
        "-------------------------\nDevice ID: SITE-IN-02\nInterface: GigabitEthernet1/0/3,  "
        "Port ID (outgoing port): GigabitEthernet1/0/4\n"
    )
    assert _run_redundancy(monkeypatch, tmp_path, two_uplinks) == 0
    assert _run_redundancy(monkeypatch, tmp_path, two_uplinks, "--strict") == 0
    assert (tmp_path / "out_summary.csv").is_file()
