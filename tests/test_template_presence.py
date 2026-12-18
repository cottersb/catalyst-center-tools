"""ACL entries and secret values in template bodies are compared by presence only."""

import json

import pytest
from openpyxl import load_workbook

import audit_rules
import audit_template_content as content
import audit_template_mask as mask
import audit_template_report as report
import audit_template_rules as rules
import catalyst_shapes
import settings_audit
from audit_helpers import FederationWorld, TemplateServer, controller_for
from audit_template_engine import DIFFERS, SAME, run_template_audit

TOKEN = mask.SECRET_TOKEN
PRESENT = mask.ACL_PRESENT
EMPTY = mask.ACL_EMPTY


# --- secret lines -----------------------------------------------------------------------


@pytest.mark.parametrize("line,expected", [
    ("enable secret 9 $9$abcDEF", f"enable secret {TOKEN}"),
    ("enable secret 5 $1$abc$def", f"enable secret {TOKEN}"),
    ("enable password 7 0822455D0A16", f"enable password {TOKEN}"),
    ("enable password hunter2", f"enable password {TOKEN}"),
    ("enable secret level 5 5 $1$abc", f"enable secret level 5 {TOKEN}"),
    ("username admin privilege 15 secret 9 $9$zzz", f"username admin privilege 15 secret {TOKEN}"),
    ("username bob password 0 hunter2", f"username bob password {TOKEN}"),
    ("username bob privilege 1 password 7 06070", f"username bob privilege 1 password {TOKEN}"),
    ("username tpl secret $adminSecret", f"username tpl secret {TOKEN}"),
    ("username tpl secret ${adminSecret} privilege 15", f"username tpl secret {TOKEN} privilege 15"),
    (" password 7 05080F1C2243", f" password {TOKEN}"),
    (" neighbor 192.0.2.1 password 7 0822", f" neighbor 192.0.2.1 password {TOKEN}"),
    ("snmp-server community PUBLICSTR RO 10", f"snmp-server community {TOKEN} RO 10"),
    ("snmp-server community $community RW", f"snmp-server community {TOKEN} RW"),
    ("snmp-server host 192.0.2.1 version 2c COMM123", f"snmp-server host 192.0.2.1 version 2c {TOKEN}"),
    ("snmp-server host 192.0.2.1 informs version 2c COMM123 udp-port 162",
     f"snmp-server host 192.0.2.1 informs version 2c {TOKEN} udp-port 162"),
    ("snmp-server host 192.0.2.1 traps COMM456", f"snmp-server host 192.0.2.1 traps {TOKEN}"),
    ("snmp-server host 192.0.2.1 COMM789", f"snmp-server host 192.0.2.1 {TOKEN}"),
    ("snmp-server host 192.0.2.1 version 3 auth monitor", "snmp-server host 192.0.2.1 version 3 auth monitor"),
    ("snmp-server user mon grp v3 auth sha AUTHPASS priv aes 128 PRIVPASS",
     f"snmp-server user mon grp v3 auth sha {TOKEN} priv aes 128 {TOKEN}"),
    ("snmp-server user mon grp v3 auth md5 AUTHPASS", f"snmp-server user mon grp v3 auth md5 {TOKEN}"),
    ("tacacs-server key 7 ABCDEF", f"tacacs-server key {TOKEN}"),
    ("tacacs-server host 192.0.2.1 key SHARED", f"tacacs-server host 192.0.2.1 key {TOKEN}"),
    ("radius-server host 192.0.2.5 auth-port 1812 key RADKEY",
     f"radius-server host 192.0.2.5 auth-port 1812 key {TOKEN}"),
    ("radius-server key 0 cisco", f"radius-server key {TOKEN}"),
    (" server-private 192.0.2.1 key 7 SRVKEY", f" server-private 192.0.2.1 key {TOKEN}"),
    (" key 7 0123456", f" key {TOKEN}"),
    (" key sharedvalue", f" key {TOKEN}"),
    (" key-string 7 06070", f" key-string {TOKEN}"),
    ("  key-string secret2", f"  key-string {TOKEN}"),
    (" pre-shared-key local 0 LOCALPSK", f" pre-shared-key local {TOKEN}"),
    (" pre-shared-key remote 6 REMOTEPSK", f" pre-shared-key remote {TOKEN}"),
    (" pre-shared-key address 192.0.2.9 key MYPSK", f" pre-shared-key address 192.0.2.9 key {TOKEN}"),
    ("crypto isakmp key MYPSK address 192.0.2.9", f"crypto isakmp key {TOKEN} address 192.0.2.9"),
    ("ntp authentication-key 1 md5 NTPKEY 7", f"ntp authentication-key 1 md5 {TOKEN}"),
    ("ntp authentication-key 2 md5 $ntpKey", f"ntp authentication-key 2 md5 {TOKEN}"),
    (" ip ospf authentication-key 7 abcd", f" ip ospf authentication-key {TOKEN}"),
    (" ip ospf message-digest-key 1 md5 7 abcdef", f" ip ospf message-digest-key 1 md5 {TOKEN}"),
    (" standby 1 authentication text hsrppass", f" standby 1 authentication text {TOKEN}"),
    (" standby 1 authentication hsrppass", f" standby 1 authentication {TOKEN}"),
    (" security wpa psk set-key ascii 0 WIFIPASS", f" security wpa psk set-key ascii {TOKEN}"),
    (" wpa-psk ascii 0 WIFIPASS", f" wpa-psk ascii {TOKEN}"),
    (' passphrase "my pass phrase"', f" passphrase {TOKEN}"),
    (" shared-secret 0 abc", f" shared-secret {TOKEN}"),
    ('#set($enablePassword = "literal")', f"#set($enablePassword = {TOKEN})"),
])
def test_secret_values_are_replaced_by_a_presence_token(line, expected):
    assert mask.mask_secrets(line) == expected


@pytest.mark.parametrize("line", [
    "hostname ABCD-sw1",
    "no enable password",
    "no username bob secret 9 abc",
    "description Password reset ticket",
    " remark secret handshake",
    "banner motd ^ the password is secret ^",
    "! enable secret 9 $9$abc",
    "service password-encryption",
    "login authentication password-list",
    "aaa authentication login default group tacacs+ local",
    "key chain KEYS",
    " accept-lifetime local 00:00:00 Jan 1 2026 infinite",
    " mka pre-shared-key key-chain KEYS",
    " standby 1 authentication md5 key-chain KEYS",
    " snmp-server host 192.0.2.1 version 3 auth monitor",
    "snmp-server location Building 1",
    "ntp server 192.0.2.1 key 1",
    "#if ($useTacacs)",
    "## the secret is set elsewhere",
    '#set($vlan = "10")',
    "#end",
    "",
    " ip ospf authentication message-digest",
    " ip authentication key-chain eigrp 1 KEYS",
    "ip ssh version 2",
])
def test_lines_without_a_secret_value_are_unchanged(line):
    assert mask.mask_secrets(line) == line


def test_key_numbers_in_a_key_chain_are_not_secrets_but_aaa_keys_are():
    text = "\n".join([
        "key chain KC", " key 1", "  key-string 7 06070", " key 2", "  key-string other",
        "!", "radius server R1", " address ipv4 192.0.2.1", " key 12345", "#if ($x)", " key 7 AB", "#end",
    ])
    assert mask.mask_secrets(text).split("\n") == [
        "key chain KC", " key 1", f"  key-string {TOKEN}", " key 2", f"  key-string {TOKEN}",
        "!", "radius server R1", " address ipv4 192.0.2.1", f" key {TOKEN}", "#if ($x)", f" key {TOKEN}", "#end",
    ]


def test_masking_a_masked_text_changes_nothing():
    once = mask.mask_secrets("enable secret 9 abc\nsnmp-server community x RO\n key 7 abc")
    assert mask.mask_secrets(once) == once


def test_extra_secret_patterns_use_group_one_or_the_whole_match():
    extra = mask.compile_patterns([r"^\s*my-token\s+(\S+)", r"license-code-\w+"])
    text = "my-token ABC123 extra\nuse license-code-XYZ now\nhostname x"
    assert mask.mask_secrets(text, extra) == f"my-token {TOKEN} extra\nuse {TOKEN} now\nhostname x"


# --- ACLs -------------------------------------------------------------------------------


def test_named_acls_keep_their_header_and_lose_their_entries():
    text = "\n".join([
        "hostname sw", "ip access-list extended MGMT", " 10 permit tcp any any eq 22",
        " remark management", " 20 deny ip any any log", "ip access-list standard 10", " permit 192.0.2.1",
        "ipv6 access-list V6", " permit ipv6 any any", "mac access-list extended M", " permit any any",
        "interface Vlan1", " ip access-group MGMT in",
    ])
    assert mask.reduce_acls(text).split("\n") == [
        "hostname sw", "ip access-list extended MGMT", f" {PRESENT}", "ip access-list standard 10", f" {PRESENT}",
        "ipv6 access-list V6", f" {PRESENT}", "mac access-list extended M", f" {PRESENT}",
        "interface Vlan1", " ip access-group MGMT in",
    ]


def test_an_acl_without_entries_is_empty_whatever_it_holds_besides():
    text = "ip access-list extended A\nip access-list extended B\n remark only a remark\nhostname x"
    assert mask.reduce_acls(text).split("\n") == [
        "ip access-list extended A", f" {EMPTY}", "ip access-list extended B", f" {EMPTY}", "hostname x",
    ]


def test_numbered_acls_become_one_line_each():
    text = "\n".join([
        "access-list 10 permit 192.0.2.1", "hostname x", "access-list 100 remark web",
        "access-list 10 deny any", "access-list 100 permit tcp any any eq 80", "access-list 20 remark only",
    ])
    assert mask.reduce_acls(text).split("\n") == [
        f"access-list 10 {PRESENT}", "hostname x", f"access-list 100 {PRESENT}", f"access-list 20 {EMPTY}",
    ]


def test_unindented_entries_directives_and_other_lines_stay_correct():
    text = "\n".join([
        "ip access-list extended T", " statistics per-entry", "#foreach ($h in $hosts)",
        "permit ip host $h any", "#end", "", "interface Vlan1",
    ])
    assert mask.reduce_acls(text).split("\n") == [
        "ip access-list extended T", f" {PRESENT}", " statistics per-entry", "#foreach ($h in $hosts)", "#end", "",
        "interface Vlan1",
    ]


def test_blank_lines_inside_an_acl_do_not_matter():
    first = "ip access-list extended A\n permit ip any any\n\n deny ip any any\nhostname x"
    second = "ip access-list extended A\n permit ip any any\n deny ip any any\nhostname x"
    assert mask.reduce_acls(first) == mask.reduce_acls(second)


@pytest.mark.parametrize("line", [
    "ip access-list resequence MGMT 10 10", "ip access-list log-update threshold 10",
    "ip access-list logging interval 10", "ip access-list extended", "no ip access-list extended OLD",
    "ip access-group MGMT in", "ip prefix-list P seq 5 permit 0.0.0.0/0", "route-map RM permit 10",
    "access-class 10 in", "interface Vlan1",
])
def test_other_lines_are_not_acls(line):
    assert mask.reduce_acls(line + "\n permit ip any any") == line + "\n permit ip any any"


def test_extra_acl_patterns_start_an_acl_like_block():
    extra = mask.compile_patterns([r"^object-group network \S+$"])
    text = "object-group network SERVERS\n permit host 192.0.2.1\nhostname x"
    assert mask.reduce_acls(text, extra).split("\n") == [
        "object-group network SERVERS", f" {PRESENT}", "hostname x",
    ]
    assert mask.reduce_acls(text) == text


@pytest.mark.parametrize("name,expected", [
    ("MGMT-2024-01-15", "MGMT"),
    ("MGMT_2024_01_15", "MGMT"),
    ("MGMT.2024.01.15", "MGMT"),
    ("MGMT-20240115", "MGMT"),
    ("MGMT_20240115", "MGMT"),
    ("MGMT-01-15-2024", "MGMT"),
    ("MGMT_01_15_2024", "MGMT"),
    ("FILTER.12.31.1999", "FILTER"),
    ("A-2099-12-31", "A"),
    ("MGMT-v2024-01-15", "MGMT"),
    ("MGMT-V2024-01-15", "MGMT"),
    ("MGMT_v2024_01_15", "MGMT"),
    ("MGMT.v2024.01.15", "MGMT"),
    ("MGMT-V2024.01.15", "MGMT"),
    ("MGMT_V2024.01.15", "MGMT"),
    ("MGMT.V2024.01.15", "MGMT"),
    ("MGMT V2024.01.15", "MGMT"),
    ("MGMT  V2024-01-15", "MGMT"),
    ("MGMT 2024 01 15", "MGMT"),
    ("MGMT 2024-01-15", "MGMT"),
    ("MGMT-2024.01.15", "MGMT"),
    ("MGMTV2024.01.15", "MGMT"),
    ("MGMTV2024-01-15", "MGMT"),
    ("MGMTV20240115", "MGMT"),
    ("MGMTV01.15.2024", "MGMT"),
    ("MGMT2024.01.15", "MGMT"),
    ("MGMT20240115", "MGMT"),
    ("FILTERV12.31.1999", "FILTER"),
    ("MGMT-v20240115", "MGMT"),
    ("MGMT_V20240115", "MGMT"),
    ("MGMT-v01-15-2024", "MGMT"),
    ("FILTER.V12.31.1999", "FILTER"),
    ("MGMT", "MGMT"),
    ("ACL - NTP - V2024.01.15", "ACL - NTP"),
    ("ACL - NTP - V2025.12.31", "ACL - NTP"),
    ("ACL - NTP - v2024-01-15", "ACL - NTP"),
    ("ACL - NTP - 20240115", "ACL - NTP"),
    ("ACL - NTP", "ACL - NTP"),
    ("FILTER - MGMT - 01.15.2024", "FILTER - MGMT"),
    ("MGMT-2024", "MGMT-2024"),
    ("MGMT-v2024", "MGMT-v2024"),
    ("MGMTV2024", "MGMTV2024"),
    ("MGMT-202401", "MGMT-202401"),
    ("MGMT-v2024-01-15-EXTRA", "MGMT-v2024-01-15-EXTRA"),
    ("MGMT-2024-01-15-EXTRA", "MGMT-2024-01-15-EXTRA"),
    ("MGMTV2024.01.15-EXTRA", "MGMTV2024.01.15-EXTRA"),
    ("2024-01-15", "2024-01-15"),
    ("V2024.01.15", "V2024.01.15"),
    ("MGMT-1899-01-15", "MGMT-1899-01-15"),
    ("MGMT-2100-01-15", "MGMT-2100-01-15"),
    ("MGMT-13-15-2024", "MGMT-13-15-2024"),
    ("MGMT-01-32-2024", "MGMT-01-32-2024"),
    ("MGMT-version", "MGMT-version"),
])
def test_strip_trailing_acl_date(name, expected):
    assert mask.strip_trailing_acl_date(name) == expected


def test_named_acl_headers_drop_trailing_dates():
    text = "\n".join([
        "ip access-list extended MGMT-2024-06-01", " permit tcp any any eq 22",
        "ipv6 access-list V6_v20240601", " permit ipv6 any any",
        "mac access-list extended M.V01.15.2024", " permit any any",
        "ip access-list extended FOOV2025.12.31", " permit ip any any",
        "ip access-list extended ACL - NTP - V2024.01.15", " permit udp any any eq ntp",
    ])
    assert mask.reduce_acls(text).split("\n") == [
        "ip access-list extended MGMT", f" {PRESENT}",
        "ipv6 access-list V6", f" {PRESENT}",
        "mac access-list extended M", f" {PRESENT}",
        "ip access-list extended FOO", f" {PRESENT}",
        "ip access-list extended ACL - NTP", f" {PRESENT}",
    ]


def test_spaced_acl_names_are_recognized_and_date_stripped():
    """ACL names with spaces (e.g. ACL - NTP) must still strip a trailing VYYYY.MM.DD."""
    assert mask.strip_trailing_acl_date("ACL - NTP - V2024.01.15") == "ACL - NTP"
    assert mask.strip_trailing_acl_date("ACL - NTP - V2025.12.31") == "ACL - NTP"
    assert mask.strip_trailing_acl_date("ACL - NTP") == "ACL - NTP"
    assert mask.strip_trailing_acl_date("FILTER - MGMT - 2024-06-01") == "FILTER - MGMT"
    assert mask._named_acl_header("ip access-list extended ACL - NTP - V2024.01.15") == (
        "ip access-list extended ACL - NTP"
    )
    assert mask._named_acl_header("ip access-list extended ACL - NTP") == (
        "ip access-list extended ACL - NTP"
    )
    # Reserved command forms stay non-ACL even when the rest of the line has spaces.
    assert mask._named_acl_header("ip access-list resequence ACL - NTP 10 10") is None
    assert mask.reduce_acls(
        "ip access-list resequence ACL - NTP 10 10\nhostname x"
    ) == "ip access-list resequence ACL - NTP 10 10\nhostname x"


def test_extra_acl_pattern_headers_keep_trailing_dates():
    extra = mask.compile_patterns([r"^object-group network \S+$"])
    text = "object-group network SERVERS-2024-01-15\n permit host 192.0.2.1\nhostname x"
    assert mask.reduce_acls(text, extra).split("\n") == [
        "object-group network SERVERS-2024-01-15", f" {PRESENT}", "hostname x",
    ]


def test_acls_that_differ_only_by_a_trailing_date_are_not_a_difference():
    left = "hostname ABCD-sw\nip access-list extended MGMT-2024-01-15\n permit ip 10.1.1.0 0.0.0.255 any\n"
    right = "hostname EFGH-sw\nip access-list extended MGMT-2025-03-01\n permit tcp host 192.0.2.7 any eq 22\n"
    assert compare(left, right)[2] == []
    compact = "hostname EFGH-sw\nip access-list extended MGMT_20250301\n deny ip any any\n"
    assert compare(left, compact)[2] == []


def test_spaced_acl_basename_matches_dated_variant():
    """Baseline 'ACL - NTP' pairs with 'ACL - NTP - VYYYY.MM.DD' on another controller."""
    baseline = (
        "hostname ABCD-sw\n"
        "ip access-list extended ACL - NTP\n"
        " permit udp any any eq ntp\n"
    )
    dated = (
        "hostname EFGH-sw\n"
        "ip access-list extended ACL - NTP - V2024.01.15\n"
        " permit udp host 192.0.2.1 any eq ntp\n"
    )
    assert compare(baseline, dated)[2] == []
    dotted_v = (
        "hostname EFGH-sw\n"
        "ip access-list extended ACL - NTP - V2025.12.31\n"
        " deny udp any any eq ntp\n"
    )
    assert compare(baseline, dotted_v)[2] == []
    hyphen_token = (
        "hostname EFGH-sw\n"
        "ip access-list extended ACL-NTP-V2024.01.15\n"
        " permit udp any any eq ntp\n"
    )
    # Different spacing in the basename is still a different name.
    assert [d.aspect for d in compare(baseline, hyphen_token)[2]] == ["body"]


def test_trailing_dates_with_and_without_v_still_match():
    without_v = "hostname ABCD-sw\nip access-list extended MGMT-2024-01-15\n permit ip 10.1.1.0 0.0.0.255 any\n"
    with_v = "hostname EFGH-sw\nip access-list extended MGMT-v2025-03-01\n permit tcp host 192.0.2.7 any eq 22\n"
    with_V = "hostname EFGH-sw\nip access-list extended MGMT_V20250301\n deny ip any any\n"
    glued_v = "hostname EFGH-sw\nip access-list extended MGMTV2025.03.01\n permit tcp host 192.0.2.7 any eq 22\n"
    glued_date = "hostname EFGH-sw\nip access-list extended MGMT20250301\n permit ip any any\n"
    assert compare(without_v, with_v)[2] == []
    assert compare(without_v, with_V)[2] == []
    assert compare(without_v, glued_v)[2] == []
    assert compare(without_v, glued_date)[2] == []
    # lowercase v and uppercase V both strip to the same base name
    left_v = "hostname ABCD-sw\nip access-list extended MGMT-v2024-01-15\n permit ip any any\n"
    right_V = "hostname EFGH-sw\nip access-list extended MGMT-V2025-06-01\n permit tcp any any\n"
    assert compare(left_v, right_V)[2] == []
    assert mask.strip_trailing_acl_date("ACL-v20240115") == mask.strip_trailing_acl_date("ACL-V20240115") == "ACL"
    assert mask.strip_trailing_acl_date("ACLV2024.01.15") == "ACL"
    # Whitespace separators work on the name string (IOS ACL names are one token, so
    # spaced dates appear in strip_trailing_acl_date rather than in header lines).
    assert mask.strip_trailing_acl_date("ACL 2024.01.15") == "ACL"
    assert mask.strip_trailing_acl_date("ACL 2024 01 15") == "ACL"
    assert mask.strip_trailing_acl_date("ACL V2024.01.15") == "ACL"
    assert mask.strip_trailing_acl_date("ACL2024.01.15") == "ACL"


def test_a_different_acl_base_name_is_still_a_difference():
    left = "hostname ABCD-sw\nip access-list extended MGMT-2024-01-15\n permit ip any any\n"
    right = "hostname EFGH-sw\nip access-list extended OTHER-2024-01-15\n permit ip any any\n"
    assert [d.aspect for d in compare(left, right)[2]] == ["body"]


def test_empty_vs_present_still_differs_when_dates_differ():
    left = "hostname ABCD-sw\nip access-list extended MGMT-2024-01-15\n permit ip any any\n"
    right = "hostname EFGH-sw\nip access-list extended MGMT-2025-03-01\n remark only\n"
    (diff,) = compare(left, right)[2]
    assert diff.aspect == "body"
    assert f"- {PRESENT}" in diff.diff and f"+ {EMPTY}" in diff.diff


def test_template_match_keys_keep_trailing_dates():
    """Trailing-date stripping is for ACL names in bodies only, not template names."""
    assert rules.match_key("Core-2024-01-15", "ABCD") == "core-2024-01-15"
    assert rules.match_key("Core-2025-03-01", "EFGH") == "core-2025-03-01"
    assert rules.match_key("Core-2024-01-15", "ABCD") != rules.match_key("Core-2025-03-01", "EFGH")


# --- comparison -------------------------------------------------------------------------


def detail(text, default="10"):
    return {
        "name": "Core", "language": "VELOCITY", "softwareType": "IOS-XE", "softwareVariant": "XE",
        "softwareVersion": "17.9", "composite": False, "version": "1",
        "deviceTypes": [{"productFamily": "Switches and Hubs", "productSeries": "Cat 9300"}],
        "templateContent": text,
        "templateParams": [{"parameterName": "vlan", "defaultValue": default}],
    }


def compare(left, right, ignore=rules.DEFAULT_IGNORE):
    base = content.parse_details(detail(left), "ABCD", ignore)
    other = content.parse_details(detail(right), "EFGH", ignore)
    return base, other, content.compare_content(base, other)[0]


ACL_A = "hostname ABCD-sw\nip access-list extended MGMT\n permit ip 10.1.1.0 0.0.0.255 any\n deny ip any any\n"
ACL_B = "hostname EFGH-sw\nip access-list extended MGMT\n permit tcp host 192.0.2.7 any eq 22\n"


def test_different_entries_of_the_same_acl_are_not_a_difference():
    base, other, differences = compare(ACL_A, ACL_B)
    assert differences == []
    assert base.digest == other.digest


def test_entries_in_another_order_or_number_are_not_a_difference():
    _b, _o, differences = compare(
        "ip access-list extended MGMT\n 10 permit ip any any\n 20 deny ip any any\naccess-list 5 permit 1.1.1.1\n",
        "ip access-list extended MGMT\n deny ip any any\n permit ip any any\n permit tcp any any\n"
        "access-list 5 deny 2.2.2.2\naccess-list 5 permit 3.3.3.3\n",
    )
    assert differences == []


def test_a_missing_acl_is_a_difference():
    _b, _o, differences = compare(ACL_A, "hostname EFGH-sw\n")
    (diff,) = differences
    assert diff.aspect == "body"
    assert "-ip access-list extended MGMT" in diff.diff and f"- {PRESENT}" in diff.diff


def test_an_acl_with_another_name_or_type_is_a_difference():
    assert [d.aspect for d in compare(ACL_A, ACL_B.replace("MGMT", "OTHER"))[2]] == ["body"]
    assert [d.aspect for d in compare(ACL_A, ACL_B.replace("extended", "standard"))[2]] == ["body"]


def test_an_empty_acl_is_a_difference():
    (diff,) = compare(ACL_A, "hostname EFGH-sw\nip access-list extended MGMT\n remark nothing yet\n")[2]
    assert diff.aspect == "body"
    assert f"- {PRESENT}" in diff.diff and f"+ {EMPTY}" in diff.diff


def test_a_missing_numbered_acl_is_a_difference():
    assert compare("access-list 10 permit 1.1.1.1\n", "access-list 10 deny 2.2.2.2\n")[2] == []
    assert [d.aspect for d in compare("access-list 10 permit 1.1.1.1\n", "hostname x\n")[2]] == ["body"]
    assert [d.aspect for d in compare("access-list 10 permit 1.1.1.1\n", "access-list 10 remark x\n")[2]] == ["body"]


def test_other_differences_next_to_an_acl_are_still_reported():
    _b, _o, differences = compare(ACL_A + "ntp server time-a\n", ACL_B + "ntp server time-b\n")
    (diff,) = differences
    assert "-ntp server time-a" in diff.diff and "+ntp server time-b" in diff.diff
    assert "permit" not in diff.diff and "deny" not in diff.diff


def test_velocity_directives_and_variables_are_left_alone():
    left = (
        "#if ($acl)\nip access-list extended MGMT\n permit ip host $mgmtHost any\n#end\n"
        "enable secret 9 $9$abc\n#set($pw = $other)\nsnmp-server community $community RO\nvlan $vlan\n"
    )
    right = (
        "#if ($acl)\nip access-list extended MGMT\n#foreach ($h in $hosts)\n permit ip host $h any\n#end\n#end\n"
        "enable secret $enableSecret\n#set($pw = $other)\nsnmp-server community $otherName RO\nvlan $vlan\n"
    )
    left_body = content.parse_details(detail(left), "ABCD").body
    assert "#if ($acl)" in left_body and "vlan $vlan" in left_body and "#set($pw = $other)" in left_body
    assert "$mgmtHost" not in left_body and "$community" not in left_body
    differences = compare(left, right)[2]
    assert [d.aspect for d in differences] == ["body"]
    assert "#foreach ($h in $hosts)" in differences[0].diff
    assert "enable secret" not in differences[0].diff.replace(f"enable secret {TOKEN}", "")
    assert "vlan $vlan" in left_body


def test_a_variable_name_that_changes_is_still_a_parameter_difference():
    base = content.parse_details(detail("enable secret $a\n"), "ABCD")
    other_detail = detail("enable secret $b\n")
    other_detail["templateParams"] = [{"parameterName": "other", "defaultValue": "1"}]
    other = content.parse_details(other_detail, "EFGH")
    assert [d.aspect for d in content.compare_content(base, other)[0]] == ["parameters"]


def test_secret_values_may_differ_but_a_missing_secret_is_a_difference():
    left = "hostname x\nenable secret 9 $9$firstvalue\nusername admin secret 9 $9$adminone\nsnmp-server community firstcomm RO\n"
    right = "hostname x\nenable secret 5 $1$secondvalue\nusername admin secret 0 admintwo\nsnmp-server community secondcomm RO\n"
    base, other, differences = compare(left, right)
    assert differences == [] and base.digest == other.digest
    assert not any(
        value in base.body + other.body for value in ("firstvalue", "secondvalue", "adminone", "admintwo", "firstcomm")
    )

    (diff,) = compare(left, right.replace("enable secret 5 $1$secondvalue\n", ""))[2]
    assert diff.aspect == "body"
    assert f"-enable secret {TOKEN}" in diff.diff
    assert "firstvalue" not in diff.diff and "secondvalue" not in diff.diff


def test_a_secret_missing_in_one_line_form_is_still_found():
    (diff,) = compare("username admin secret 9 abc\n", "username admin\n")[2]
    assert f"-username admin secret {TOKEN}" in diff.diff and "+username admin" in diff.diff


def test_secret_values_never_reach_a_diff_even_next_to_other_changes():
    _b, _o, differences = compare(
        "enable secret 9 firstvalue\nhostname one\n", "enable secret 9 secondvalue\nhostname two\n"
    )
    (diff,) = differences
    assert "firstvalue" not in diff.diff and "secondvalue" not in diff.diff
    assert "-hostname one" in diff.diff


def test_the_diff_never_doubles_the_redaction_of_the_presence_token():
    text, _ = content.unified_diff(f"enable secret {TOKEN}\na", f"enable secret {TOKEN}\nb", "x", "y")
    assert TOKEN in text and "<redacted>" not in text


def test_turning_the_behaviors_off_compares_entries_and_values_again():
    off = rules.apply_ignore_overrides({"acl_entries": False, "secrets": False})
    _b, _o, differences = compare(ACL_A, ACL_B, off)
    assert [d.aspect for d in differences] == ["body"]
    (diff,) = compare("enable secret 9 firstvalue\n", "enable secret 9 secondvalue\n", off)[2]
    assert "firstvalue" not in diff.diff and "secondvalue" not in diff.diff and "<redacted>" in diff.diff
    only_acl = rules.apply_ignore_overrides({"secrets": False})
    assert compare(ACL_A, ACL_B, only_acl)[2] == []
    assert compare("enable secret 9 a\n", "enable secret 9 b\n", only_acl)[2] != []
    only_secret = rules.apply_ignore_overrides({"acl_entries": False})
    assert compare(ACL_A, ACL_B, only_secret)[2] != []
    assert compare("enable secret 9 a\n", "enable secret 9 b\n", only_secret)[2] == []


def test_extra_patterns_from_the_config_apply():
    ignore = rules.apply_ignore_overrides({
        "secret_patterns": [r"^my-token\s+(\S+)"], "acl_patterns": [r"^object-group network \S+$"],
    })
    assert compare("my-token one\n", "my-token two\n", ignore)[2] == []
    assert compare("my-token one\n", "hostname x\n", ignore)[2] != []
    assert compare("my-token one\n", "my-token two\n")[2] != []
    assert compare("object-group network S\n permit host 1.1.1.1\n", "object-group network S\n permit host 2.2.2.2\n", ignore)[2] == []
    assert compare("object-group network S\n permit host 1.1.1.1\n", "hostname x\n", ignore)[2] != []


def test_parameter_defaults_are_not_changed_by_the_new_masking():
    base = content.parse_details(detail("x\n", default="access-list 10 permit any"), "ABCD")
    assert base.parameters["vlan"] == "access-list 10 permit any"


# --- the rules --------------------------------------------------------------------------


def test_defaults_are_on_and_described():
    assert rules.DEFAULT_IGNORE.acl_entries and rules.DEFAULT_IGNORE.secrets
    assert "ACL entries (presence only)" in rules.DEFAULT_IGNORE.describe()
    assert "secret values (presence only)" in rules.DEFAULT_IGNORE.describe()
    rows = {name: (value, text) for name, value, text in rules.describe_ignore_rules(rules.DEFAULT_IGNORE)}
    assert rows["acl_entries"][0] == "on" and rows["secrets"][0] == "on"
    assert PRESENT in rows["acl_entries"][1] and TOKEN in rows["secrets"][1]
    assert "trailing date" in rows["acl_entries"][1]
    off = rules.apply_ignore_overrides({"acl_entries": False, "secrets": False})
    assert "ACL entries (off)" in off.describe() and "secret values (off)" in off.describe()
    assert {n: v for n, v, _ in rules.describe_ignore_rules(off)}["secrets"] == "off"


@pytest.mark.parametrize("value", [
    {"acl_entries": "yes"}, {"secrets": 1}, {"acl_patterns": [1]}, {"secret_patterns": ["("]},
    {"acl_patterns": ""}, {"secret_patterns": {"a": "b"}}, {"acl_patterns": ["ok", ""]},
])
def test_invalid_presence_settings_are_rejected(value):
    with pytest.raises(audit_rules.RulesError):
        rules.apply_ignore_overrides(value)


def test_a_single_pattern_string_is_accepted():
    ignore = rules.apply_ignore_overrides({"secret_patterns": r"^x (\S+)", "acl_patterns": r"^y$"})
    assert ignore.secret_patterns == (r"^x (\S+)",) and ignore.acl_patterns == (r"^y$",)


# --- audit, report, console -------------------------------------------------------------


@pytest.fixture
def pair(monkeypatch):
    import requests
    from urllib.parse import urlparse

    servers = {code: TemplateServer("3.1.6", code) for code in ("ABCD", "EFGH")}
    controllers = {code: controller_for("3.1.6", name=code) for code in servers}
    monkeypatch.setattr(
        requests, "get", lambda url, **kw: servers[urlparse(url).hostname.split(".")[0].upper()].get(url, **kw)
    )
    return servers, controllers


def audit(pair, **kwargs):
    servers, controllers = pair
    return run_template_audit(
        controllers["ABCD"], [controllers["EFGH"]], {c: ["Project_A"] for c in controllers},
        rules.DEFAULT_NAMING_RULES, login=lambda c: "tok", delay=0, retries=0, log=lambda *_: None, **kwargs,
    )


def test_acl_entries_and_secret_values_are_no_findings(pair):
    servers, _ = pair
    servers["ABCD"].add("Core", ACL_A + "enable secret 9 $9$firstvalue\n")
    servers["EFGH"].add("Core", ACL_B + "enable secret 9 $9$secondvalue\n")
    result = audit(pair)
    assert result.problems() == [] and result.diffs == []
    assert result.cells[("core", "EFGH")].content == SAME
    assert not result.has_findings


def test_dated_acl_names_across_controllers_are_no_findings(pair):
    servers, _ = pair
    servers["ABCD"].add(
        "Core",
        "hostname ABCD-sw\nip access-list extended MGMT-2024-01-15\n permit ip 10.1.1.0 0.0.0.255 any\n",
    )
    servers["EFGH"].add(
        "Core",
        "hostname EFGH-sw\nip access-list extended MGMT_20250301\n permit tcp host 192.0.2.7 any eq 22\n",
    )
    result = audit(pair)
    assert result.problems() == [] and result.diffs == []
    assert result.cells[("core", "EFGH")].content == SAME


def test_template_names_with_dates_stay_missing_and_extra(pair):
    servers, _ = pair
    servers["ABCD"].add("Core-2024-01-15", "hostname ABCD-sw\n")
    servers["EFGH"].add("Core-2025-03-01", "hostname EFGH-sw\n")
    result = audit(pair)
    assert result.cells[("core-2024-01-15", "EFGH")].status == "MISSING"
    assert result.cells[("core-2025-03-01", "EFGH")].status == "EXTRA"
    assert {f.kind for f in result.problems()} >= {"missing", "extra"}


def test_a_missing_or_empty_acl_and_a_missing_secret_are_findings(pair):
    servers, _ = pair
    servers["ABCD"].add("Missing-Acl", ACL_A)
    servers["EFGH"].add("Missing-Acl", "hostname EFGH-sw\n")
    servers["ABCD"].add("Empty-Acl", ACL_A)
    servers["EFGH"].add("Empty-Acl", "hostname EFGH-sw\nip access-list extended MGMT\n")
    servers["ABCD"].add("Missing-Secret", "hostname ABCD-sw\nusername admin secret 9 firstvalue\n")
    servers["EFGH"].add("Missing-Secret", "hostname EFGH-sw\n")
    servers["ABCD"].add("Fine", ACL_A + "tacacs-server key 7 aaa\n")
    servers["EFGH"].add("Fine", ACL_B + "tacacs-server key 7 bbb\n")
    result = audit(pair)
    assert sorted(
        key for key in ("missing-acl", "empty-acl", "missing-secret", "fine")
        if result.cells[(key, "EFGH")].content == DIFFERS
    ) == ["empty-acl", "missing-acl", "missing-secret"]
    assert result.cells[("fine", "EFGH")].content == SAME
    assert result.has_findings and len(result.diffs) == 3


def test_templates_that_differ_only_in_acl_entries_and_secrets_are_a_high_confidence_rename(pair):
    servers, _ = pair
    servers["ABCD"].add("Old-Name", ACL_A + "enable secret 9 firstvalue\n")
    servers["EFGH"].add("New-Name", ACL_B + "enable secret 9 secondvalue\n")
    result = audit(pair)
    assert len(result.renames) == 1
    assert result.renames[0].confidence == "high"


def test_the_report_never_contains_a_secret_and_states_the_rules(pair, tmp_path):
    servers, _ = pair
    servers["ABCD"].add("Core", "hostname ABCD-sw\nusername admin secret 9 firstvalue\nsnmp-server community firstcomm RO\n")
    servers["EFGH"].add("Core", "hostname EFGH-sw\nusername admin secret 9 secondvalue\n")
    result = audit(pair)
    path = tmp_path / "r.xlsx"
    assert report.write_template_workbook(result, path)
    book = load_workbook(path)
    text = json.dumps([[list(row) for row in book[name].iter_rows(values_only=True)] for name in book.sheetnames])
    for value in ("firstvalue", "secondvalue", "firstcomm"):
        assert value not in text
    assert f"-snmp-server community {TOKEN} RO" in text
    summary = {row[0]: row[1] for row in book["Summary"].iter_rows(values_only=True) if row[0]}
    assert "ACL entries (presence only)" in summary["Content normalization"]
    assert "secret values (presence only)" in summary["Content normalization"]
    rule_rows = {row[0]: row for row in book["Rules"].iter_rows(values_only=True) if row[0]}
    assert rule_rows["content: acl_entries"][2] == "on" and rule_rows["content: secrets"][2] == "on"
    assert PRESENT in rule_rows["content: acl_entries"][1] and TOKEN in rule_rows["content: secrets"][1]


# --- through the command line -----------------------------------------------------------


@pytest.fixture
def fleet(monkeypatch, tmp_path):
    return FederationWorld(monkeypatch, tmp_path)


def run(fleet, *extra):
    return settings_audit.main(
        ["--templates-only", "--baseline-controller", "ABCD", "--all", "-o", fleet.out(), *extra]
    )


def test_the_console_never_prints_a_secret_and_findings_exit_zero(fleet, capsys):
    a = fleet.add("ABCD")
    b = fleet.add("EFGH")
    a.add("Shared", "hostname ABCD-sw\n" + ACL_A + "enable secret 9 firstvalue\nusername u password 7 onehash\n")
    b.add("Shared", "hostname EFGH-sw\n" + ACL_B + "enable secret 9 secondvalue\n")
    assert run(fleet) == 0
    captured = capsys.readouterr()
    out = captured.out + captured.err
    assert "ACL entries (presence only)" in out and "secret values (presence only)" in out
    assert "content diffs 1" in out
    for value in ("firstvalue", "secondvalue", "onehash"):
        assert value not in out
    workbook = next(fleet.tmp_path.glob("*.xlsx"), None) or next(fleet.tmp_path.rglob("*.xlsx"))
    book = load_workbook(workbook)
    text = json.dumps([[list(row) for row in book[name].iter_rows(values_only=True)] for name in book.sheetnames])
    assert "firstvalue" not in text and "onehash" not in text and f"-username u password {TOKEN}" in text


def test_the_config_file_switches_and_extends_the_behaviors(fleet, capsys):
    a = fleet.add("ABCD")
    b = fleet.add("EFGH")
    a.add("Shared", "hostname ABCD-sw\n" + ACL_A + "enable secret 9 firstvalue\nlicense-key AAA\n")
    b.add("Shared", "hostname EFGH-sw\n" + ACL_B + "enable secret 9 secondvalue\nlicense-key BBB\n")
    cfg = fleet.tmp_path / "audit.json"

    cfg.write_text(json.dumps({"template_ignore": {"secret_patterns": [r"^license-key (\S+)"]}}))
    assert run(fleet, "--config", str(cfg)) == 0
    assert "Audit complete: no findings" in capsys.readouterr().out

    cfg.write_text(json.dumps({"template_ignore": {"acl_entries": False, "secret_patterns": [r"^license-key (\S+)"]}}))
    assert run(fleet, "--config", str(cfg)) == 0
    out = capsys.readouterr().out
    assert "ACL entries (off)" in out and "content diffs 1" in out

    cfg.write_text(json.dumps({"template_ignore": {"secrets": False, "secret_patterns": []}}))
    assert run(fleet, "--config", str(cfg)) == 0
    out = capsys.readouterr().out
    assert "secret values (off)" in out and "content diffs 1" in out
    assert "firstvalue" not in out and "secondvalue" not in out


def test_a_bad_presence_setting_is_a_usage_error(fleet, capsys):
    fleet.add("ABCD")
    fleet.add("EFGH")
    cfg = fleet.tmp_path / "audit.json"
    cfg.write_text(json.dumps({"template_ignore": {"secret_patterns": ["("]}}))
    assert run(fleet, "--config", str(cfg)) == 1
    assert "template_ignore pattern" in capsys.readouterr().err


# --- settings audit ---------------------------------------------------------------------


def test_settings_secrets_are_compared_by_presence_only():
    def value(body):
        return catalyst_shapes.setting_value({"response": {"aaaNetwork": body}}, ["aaaNetwork"])[0]

    first = value({"serverType": "AAA", "sharedSecret": "first-secret", "snmpCommunity": "pub1"})
    second = value({"serverType": "AAA", "sharedSecret": "second-secret", "snmpCommunity": "pub2"})
    assert first == second == {
        "serverType": "AAA", "sharedSecret": catalyst_shapes.SECRET_PRESENT,
        "snmpCommunity": catalyst_shapes.SECRET_PRESENT,
    }
    assert "first-secret" not in json.dumps(first) and "pub1" not in json.dumps(first)
    missing = value({"serverType": "AAA", "sharedSecret": "", "snmpCommunity": "pub2"})
    assert missing == {"serverType": "AAA", "snmpCommunity": catalyst_shapes.SECRET_PRESENT}
    assert missing != second
    nested = value({"servers": [{"ip": "192.0.2.1", "sharedSecret": "abc"}, {"ip": "192.0.2.2", "password": "def"}]})
    assert nested == {"servers": [
        {"ip": "192.0.2.1", "sharedSecret": catalyst_shapes.SECRET_PRESENT},
        {"ip": "192.0.2.2", "password": catalyst_shapes.SECRET_PRESENT},
    ]}
    assert catalyst_shapes.SECRET_PRESENT == TOKEN
