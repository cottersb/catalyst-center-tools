"""Site code handling, naming standards, project resolution and template content comparison."""

import pytest

import audit_rules
import audit_template_content as content
import audit_template_rules as rules
from audit_engine import AuditError
from config import Controller

CODE = "ABCD"


def controller(name, project=""):
    return Controller(name, f"{name.lower()}.example.test", 443, "Basic x", False,
                      template_project=project)


# --- site code in names ---------------------------------------------------------------


@pytest.mark.parametrize("name,expected", [
    ("ABCD-Access-Base", True),
    ("Access_abcd_Base", True),
    ("Access ABCD", True),
    ("abcd access", True),
    ("Access.ABCD.Base", True),
    ("ABCD", True),
    ("Access-Base", False),
    ("ABCDE-Access", False),
    ("XABCD-Access", False),
    ("Access-ABCD1", False),
    ("", False),
])
def test_contains_site_code(name, expected):
    assert rules.contains_site_code(name, CODE) is expected


@pytest.mark.parametrize("name,expected", [
    ("ABCD-Access-Base", "Access-Base"),
    ("Access_abcd_Base", "Access_Base"),
    ("Access-ABCD_Base", "Access-Base"),
    ("Access ABCD", "Access"),
    ("ABCD Access", "Access"),
    ("Access - ABCD - Base", "Access - Base"),
    ("Access-Base", "Access-Base"),
    ("ABCD-Access-ABCD-Base", "Access-Base"),
    ("ABCDE-Access", "ABCDE-Access"),
    ("ABCD", ""),
])
def test_strip_site_code(name, expected):
    assert rules.strip_site_code(name, CODE) == expected


def test_match_key_is_equal_across_controllers_and_separators():
    keys = {
        rules.match_key("ABCD-Access_Base", "ABCD"),
        rules.match_key("Access-Base", "EFGH"),
        rules.match_key("access base efgh", "EFGH"),
        rules.match_key("EFGH_ACCESS.BASE", "EFGH"),
    }
    assert keys == {"access-base"}


def test_match_key_of_a_name_that_is_only_the_code_is_not_empty():
    assert rules.match_key("ABCD", CODE) == "abcd"


def test_display_name_falls_back_to_the_name():
    assert rules.display_name("ABCD-Access", CODE) == "Access"
    assert rules.display_name("ABCD", CODE) == "ABCD"


# --- naming standards -----------------------------------------------------------------


def test_default_rule_does_not_flag_a_name_with_the_site_code():
    assert rules.describe_naming_rules(rules.DEFAULT_NAMING_RULES)[0][2] == "ignore"
    assert rules.check_name("ABCD-Access-Base", CODE, rules.DEFAULT_NAMING_RULES) == []
    assert rules.check_name("Access-Base", CODE, rules.DEFAULT_NAMING_RULES) == []


def test_naming_rule_can_be_switched_on_by_config():
    updated = rules.apply_naming_overrides({"site_code_in_name": "forbid"})
    found = rules.check_name("ABCD-Access-Base", CODE, updated)
    assert len(found) == 1
    rule, violation = found[0]
    assert rule.key == "site_code_in_name"
    assert "ABCD" in violation.message
    assert violation.suggestion == "Access-Base"
    assert rules.describe_naming_rules(updated)[0][2] == "forbid"
    assert rules.check_name("ABCD-Access", CODE, rules.DEFAULT_NAMING_RULES) == []


@pytest.mark.parametrize("overrides,message", [
    ({"nope": "ignore"}, "unknown naming rule"),
    ({"site_code_in_name": "require"}, "mode must be one of"),
    (["site_code_in_name"], "must be an object"),
])
def test_naming_overrides_are_validated(overrides, message):
    with pytest.raises(audit_rules.RulesError, match=message):
        rules.apply_naming_overrides(overrides)


def test_no_overrides_keep_the_defaults():
    assert rules.apply_naming_overrides(None) == rules.DEFAULT_NAMING_RULES


# --- projects ---------------------------------------------------------------------------


def test_projects_come_from_the_controller_block():
    resolved = rules.resolve_projects([controller("ABCD", "Project_A"), controller("EFGH", "Project_B")])
    assert resolved == {"ABCD": ["Project_A"], "EFGH": ["Project_B"]}


def test_cli_list_overrides_the_controller_value_and_the_config():
    cfg = {"template_projects": ["From_Config"]}
    resolved = rules.resolve_projects(
        [controller("ABCD", "Project_A")], ["Cli_One", " Cli_Two ", "Cli_One"], cfg,
    )
    assert resolved == {"ABCD": ["Cli_One", "Cli_Two"]}


def test_config_overrides_the_controller_value_per_controller_then_globally():
    cfg = {
        "template_projects": ["Global_List"],
        "controllers": {"EFGH": {"template_projects": "Own_Project"}},
    }
    resolved = rules.resolve_projects(
        [controller("ABCD", "Project_A"), controller("EFGH", "Project_B")], None, cfg,
    )
    assert resolved == {"ABCD": ["Global_List"], "EFGH": ["Own_Project"]}


def test_missing_project_names_every_controller_without_one():
    with pytest.raises(AuditError) as info:
        rules.resolve_projects([controller("ABCD", "Project_A"), controller("EFGH"), controller("IJKL")])
    message = str(info.value)
    assert "EFGH, IJKL" in message and "ABCD" not in message
    assert "TEMPLATE_PROJECT" in message and "--project" in message


@pytest.mark.parametrize("cfg", [{"template_projects": 5}, {"template_projects": [1]}])
def test_bad_config_projects_are_rejected(cfg):
    with pytest.raises(audit_rules.RulesError):
        rules.resolve_projects([controller("ABCD")], None, cfg)


# --- body normalization ---------------------------------------------------------------


def test_body_normalization_unifies_whitespace_and_masks_the_site_code():
    one = "\r\nhostname ABCD-sw1  \r\ninterface Vlan10\r\n ip address 10.0.0.1\t\r\n\r\n"
    two = "hostname efgh-sw1\ninterface Vlan10\n ip address 10.0.0.1\n"
    assert content.normalize_body(one, "ABCD") == content.normalize_body(two, "EFGH")
    assert content.normalize_body(one, "ABCD").startswith("hostname <SITE>-sw1")
    assert content.content_hash(content.normalize_body(one, "ABCD")) == content.content_hash(
        content.normalize_body(two, "EFGH")
    )


def test_a_real_difference_changes_the_hash():
    a = content.normalize_body("ntp server time-a.example.test", CODE)
    b = content.normalize_body("ntp server time-b.example.test", CODE)
    assert content.content_hash(a) != content.content_hash(b)
    assert len(content.short_hash(content.content_hash(a))) == content.HASH_LENGTH


def test_diff_is_limited_and_says_how_much_was_cut():
    base = "\n".join(f"line {i}" for i in range(100))
    other = "\n".join(f"changed {i}" for i in range(100))
    text, total = content.unified_diff(base, other, "a", "b", limit=10)
    lines = text.split("\n")
    assert total > 10
    assert len(lines) == 11
    assert lines[-1] == f"... {total - 10} more diff line(s) not shown"
    assert lines[0] == "--- a"


@pytest.mark.parametrize("line,expected", [
    ("+snmp-server community public RO", "+snmp-server community <redacted> RO"),
    ("-username admin privilege 15 secret 9 $9$abcdef", "-username admin privilege 15 secret 9 <redacted>"),
    ("+enable password hunter2", "+enable password <redacted>"),
    (" key chain one", " key chain one"),
    ("+snmp-server community $snmpCommunity RO", "+snmp-server community $snmpCommunity RO"),
    ("+ntp server 192.0.2.1", "+ntp server 192.0.2.1"),
])
def test_diff_lines_hide_secret_values(line, expected):
    assert content.redact_line(line) == expected


def test_diff_text_never_contains_a_secret():
    text, _ = content.unified_diff(
        "enable password firstvalue", "enable password secondvalue", "a", "b",
    )
    assert "firstvalue" not in text and "secondvalue" not in text
    assert "<redacted>" in text


# --- comparison -------------------------------------------------------------------------


def detail(code="ABCD", **overrides):
    base = {
        "name": "Access",
        "language": "VELOCITY",
        "softwareType": "IOS-XE",
        "softwareVariant": "XE",
        "softwareVersion": "17.9",
        "deviceTypes": [{"productFamily": "Switches and Hubs", "productSeries": "Cat 9300", "productType": ""}],
        "templateContent": f"hostname {code}-sw1\nvlan $vlan\n",
        "templateParams": [
            {"parameterName": "vlan", "defaultValue": "10"},
            {"parameterName": "snmpPassword", "defaultValue": "x"},
        ],
        "composite": False,
        "version": "2",
    }
    base.update(overrides)
    return base


def parsed(code="ABCD", **overrides):
    return content.parse_details(detail(code, **overrides), code)


def compare(base, other, **kwargs):
    kwargs.setdefault("same_release", True)
    return content.compare_content(base, other, **kwargs)


def test_identical_templates_with_different_site_codes_have_no_differences():
    other = parsed("EFGH", templateContent="hostname efgh-sw1\r\nvlan $vlan  \r\n")
    differences, notes = compare(parsed(), other)
    assert differences == [] and notes == []


def test_body_difference_is_a_failure_with_a_diff_and_hashes():
    other = parsed("EFGH", templateContent="hostname EFGH-sw1\nvlan $vlan\nntp server time-b.example.test\n")
    differences, _ = compare(parsed(), other)
    (body,) = differences
    assert (body.aspect, body.severity) == ("body", content.FAIL)
    assert "+ntp server time-b.example.test" in body.diff
    assert body.baseline_value != body.value


def test_parameter_names_missing_and_extra_are_failures():
    other = parsed("EFGH", templateParams=[
        {"parameterName": "vlan", "defaultValue": "10"},
        {"parameterName": "snmpPassword", "defaultValue": "x"},
        {"parameterName": "gateway", "defaultValue": ""},
    ])
    differences, _ = compare(parsed(), other)
    (params,) = differences
    assert params.aspect == "parameters" and params.severity == content.FAIL
    assert "only here: gateway" in params.detail
    missing, _ = compare(other, parsed())
    assert "missing here: gateway" in missing[0].detail


def test_default_values_are_low_severity_and_secret_defaults_are_hidden():
    other = parsed("EFGH", templateParams=[
        {"parameterName": "vlan", "defaultValue": "20"},
        {"parameterName": "snmpPassword", "defaultValue": "different-secret"},
    ])
    differences, _ = compare(parsed(), other)
    (defaults,) = differences
    assert (defaults.aspect, defaults.severity) == ("default values", content.LOW)
    assert "vlan: '10' vs '20'" in defaults.detail
    assert "snmpPassword: differs (value hidden)" in defaults.detail
    assert "different-secret" not in defaults.detail


def test_default_value_with_a_site_code_is_not_a_difference():
    base = parsed("ABCD", templateParams=[{"parameterName": "host", "defaultValue": "ABCD-sw1"}])
    other = parsed("EFGH", templateParams=[{"parameterName": "host", "defaultValue": "efgh-sw1"}])
    assert compare(base, other)[0] == []


def test_attribute_and_device_type_differences_are_failures():
    other = parsed(
        "EFGH", language="JINJA", softwareVersion="17.12",
        deviceTypes=[{"productFamily": "Routers", "productSeries": "ISR 4000", "productType": ""}],
    )
    differences, _ = compare(parsed(), other)
    assert {d.aspect for d in differences} == {"language", "software version", "device types"}
    assert all(d.severity == content.FAIL for d in differences)


def test_language_compare_ignores_case():
    assert compare(parsed(), parsed("EFGH", language="velocity"))[0] == []


def test_composite_templates_compare_their_containing_templates_by_match_key():
    base = parsed(composite=True, templateContent="", containingTemplates=[{"name": "ABCD-One"}, {"name": "Two"}])
    same = parsed("EFGH", composite=True, templateContent="", containingTemplates=[{"name": "Two"}, {"name": "EFGH_One"}])
    other = parsed("EFGH", composite=True, templateContent="", containingTemplates=[{"name": "Three"}])
    assert compare(base, same)[0] == []
    (difference,) = compare(base, other)[0]
    assert difference.aspect == "containing templates"


def test_field_missing_on_another_release_is_not_compared():
    newer = parsed()
    older_detail = detail("EFGH")
    del older_detail["softwareVariant"]
    older = content.parse_details(older_detail, "EFGH")
    differences, notes = compare(newer, older, same_release=False)
    assert differences == []
    assert notes == ["software variant: field not in the reply of one release"]


def test_field_missing_on_the_same_release_is_a_difference():
    older_detail = detail("EFGH")
    del older_detail["softwareVariant"]
    older = content.parse_details(older_detail, "EFGH")
    differences, notes = compare(parsed(), older, same_release=True)
    assert [d.aspect for d in differences] == ["software variant"]
    assert notes == []


def test_example_config_template_keys_are_valid():
    cfg = audit_rules.load_config("audit.example.json")
    assert cfg["template_projects"] == ["Example Project"]
    naming = rules.apply_naming_overrides(cfg["template_naming"])
    assert {r.key: r.mode for r in naming} == {"site_code_in_name": "ignore"}
