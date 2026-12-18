"""
Rules for the CLI template audit: site codes, match keys, naming standards and
which Template Programmer project each controller is audited in.

Site code. Each controller's NAME in controllers.env is its 4-letter site code.
Some template names contain it and some do not, so the code is removed from a
name before templates are matched across controllers (match_key) and before
possible-rename name similarity. A name that still carries it is not flagged by
default (naming standard below); the framework can still report it when the
rule mode is set to forbid.

The code counts as part of a name when it stands alone between separators or at
either end, ignoring case: "ABCD-Access", "Access_abcd_Base", "Access ABCD".
"ABCDE" and "XABCD" do not contain the code ABCD. The separators are '-', '_',
'.' and white space.

Naming standards live in DEFAULT_NAMING_RULES, the one place that lists them.
Violation flagging is off by default (mode "ignore"). A rule can be switched
with the "template_naming" object of the --config file:

  {"template_naming": {"site_code_in_name": "forbid"}}

To add a standard later, add a NamingRule to DEFAULT_NAMING_RULES and a check
function to CHECKS (a function of name and site code that returns None or a
Violation). Only "site_code_in_name" exists today.

Content normalization. Template bodies and parameter defaults are compared after
the site code and, by default, every IP address are replaced by a placeholder,
because addresses always differ between deployments. The "template_ignore"
object of the --config file changes that:

  {"template_ignore": {"ip_addresses": false, "patterns": ["vlan \\d+"]}}

ip_addresses (default true) masks IPv4 addresses (with an optional /prefix;
subnet and wildcard masks and the address part of host:port count too) and IPv6
addresses as <IP>. patterns are extra regular expressions (matched per line);
what they match is replaced by <IGNORED>.

ACL entries and secret values are compared by presence only, also by default
(audit_template_mask): an ACL is reduced to its header and "has entries", and the
value of a password, key or community line is replaced by <secret configured>.
Four more keys control that:

  {"template_ignore": {"acl_entries": true, "acl_patterns": ["^ip prefix-list \\S+$"],
                       "secrets": true, "secret_patterns": ["^\\s*my-token\\s+(\\S+)"]}}

acl_entries and secrets (default true) switch the behavior off with false.
acl_patterns are regular expressions for extra lines that start an ACL-like block
(the matching line is its header, the following indented lines its entries).
secret_patterns are regular expressions matched per line; the text of group 1
(the whole match without a group) is replaced by <secret configured>.
"""

import difflib
import ipaddress
import re
from dataclasses import dataclass, replace

import audit_rules
import audit_template_mask
from audit_engine import AuditError

SEPARATORS = r"[-_.\s]"
_SPLIT = re.compile(SEPARATORS + "+")


# --- site code in names -------------------------------------------------------


def _token(code):
    return rf"(?<![A-Za-z0-9]){re.escape(code)}(?![A-Za-z0-9])"


def contains_site_code(name, code):
    """True when the site code stands alone in the template name (any case)."""
    if not code:
        return False
    return re.search(_token(code), str(name or ""), re.IGNORECASE) is not None


def strip_site_code(name, code):
    """
    The name without the site code and the separators around it.

    "ABCD-Access-Base" -> "Access-Base"; "Access_abcd_Base" -> "Access_Base";
    "Access ABCD" -> "Access". Case and separators of the rest are kept.
    """
    text = str(name or "")
    if not code:
        return text
    pattern = re.compile(f"({SEPARATORS}*){_token(code)}({SEPARATORS}*)", re.IGNORECASE)

    def drop(match):
        if match.start() == 0 or match.end() == len(text):
            return ""
        return match.group(1) or match.group(2)

    return pattern.sub(drop, text).strip("-_. \t\r\n")


def match_key(name, code):
    """
    Key that is equal for the same template on different controllers: the name
    without the controller's own site code, lowercase, separators unified.
    """
    stripped = strip_site_code(name, code)
    tokens = [part for part in _SPLIT.split(stripped.casefold()) if part]
    return "-".join(tokens) or str(name or "").casefold()


# --- possible renames -----------------------------------------------------------

RENAME_RATIO = 0.85  # conservative: pairs only names that are nearly the same


def name_tokens(name, codes):
    """
    Lowercase words of a template name once every known site code and a trailing
    date/version suffix are removed (same trailing-date shapes as ACL names).
    """
    text = str(name or "")
    for code in codes:
        text = strip_site_code(text, code)
    text = audit_template_mask.strip_trailing_acl_date(text)
    return [part for part in _SPLIT.split(text.casefold()) if part]


def name_similarity(first, second, codes):
    """
    (score 0..1, reason) for two template names, ignoring every site code in
    `codes` and a trailing date/version suffix (VYYYY.MM.DD and related shapes).

    1.0 when the words are the same once those are removed (or the same words
    in another order); otherwise the similarity ratio of the remaining words.
    Names whose remaining numbers differ (vlan-10 and vlan-20) never count as
    similar. Match keys still keep trailing dates so dated names stay missing
    or extra; this only affects possible-rename pairing.
    """
    left, right = name_tokens(first, codes), name_tokens(second, codes)
    if not left or not right:
        return 0.0, ""
    if left == right:
        return 1.0, "same name once site codes and trailing dates are removed"
    if sorted(left) == sorted(right):
        return 1.0, "same words in another order"
    joined_left, joined_right = " ".join(left), " ".join(right)
    if re.findall(r"\d+", joined_left) != re.findall(r"\d+", joined_right):
        return 0.0, ""
    ratio = difflib.SequenceMatcher(None, joined_left, joined_right).ratio()
    return ratio, f"similar name ({ratio:.0%})"


def display_name(name, code):
    """The name shown as the match key in the report: the stripped name."""
    return strip_site_code(name, code) or str(name or "")


# --- content normalization ----------------------------------------------------

IP_PLACEHOLDER = "<IP>"
IGNORED_PLACEHOLDER = "<IGNORED>"

# Four dotted numbers that are not part of a longer dotted number or a word:
# 10.1.1.1, a mask such as 255.255.255.0 or a wildcard mask such as 0.0.0.255.
# Three-part versions (17.9.4), OIDs (1.3.6.1.4.1) and numbers inside words or
# versions written "v2.3.7.9" never match.
_IPV4 = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d{1,3}){3})(?:/\d{1,2})?(?!\w)(?!\.\d)")
_IPV6 = re.compile(r"(?<![\w:.])([0-9A-Fa-f:]{2,})(?:/\d{1,3})?(?![\w:])")
_RELEASE_WORD = re.compile(r"(?i)\b(?:version|release|ver)\W{0,3}$")


def _ipv4(match):
    octets = match.group(1).split(".")
    if any(int(octet) > 255 for octet in octets):
        return match.group(0)
    if _RELEASE_WORD.search(match.string[max(0, match.start() - 12):match.start()]):
        return match.group(0)
    return IP_PLACEHOLDER


def _ipv6(match):
    text = match.group(1)
    if text.count(":") < 2 or not re.search(r"[0-9A-Fa-f]", text):
        return match.group(0)
    try:
        ipaddress.IPv6Address(text)
    except ValueError:
        return match.group(0)
    return IP_PLACEHOLDER


def mask_ip_addresses(text):
    """Text with IPv4 and IPv6 addresses replaced by <IP> (a trailing /prefix goes with it)."""
    return _IPV4.sub(_ipv4, _IPV6.sub(_ipv6, str(text or "")))


@dataclass(frozen=True)
class IgnoreRules:
    """What is masked in template bodies and parameter defaults before comparing."""

    ip_addresses: bool = True
    patterns: tuple = ()
    acl_entries: bool = True
    acl_patterns: tuple = ()
    secrets: bool = True
    secret_patterns: tuple = ()

    def apply(self, text):
        if self.ip_addresses:
            text = mask_ip_addresses(text)
        for pattern in self.patterns:
            text = re.sub(pattern, IGNORED_PLACEHOLDER, text, flags=re.MULTILINE)
        return text

    def apply_body(self, text):
        """`apply`, after the secret values and the ACL entries of a template body are reduced."""
        if self.secrets:
            text = audit_template_mask.mask_secrets(
                text, audit_template_mask.compile_patterns(self.secret_patterns)
            )
        if self.acl_entries:
            text = audit_template_mask.reduce_acls(
                text, audit_template_mask.compile_patterns(self.acl_patterns)
            )
        return self.apply(text)

    def describe(self):
        parts = ["site code", "IP addresses" if self.ip_addresses else "IP addresses (off)"]
        parts.append("ACL entries (presence only)" if self.acl_entries else "ACL entries (off)")
        parts.append("secret values (presence only)" if self.secrets else "secret values (off)")
        if self.patterns:
            parts.append(f"{len(self.patterns)} extra pattern(s)")
        return ", ".join(parts)


DEFAULT_IGNORE = IgnoreRules()


IGNORE_KEYS = ("ip_addresses", "patterns", "acl_entries", "acl_patterns", "secrets", "secret_patterns")


def _flag(value, key):
    flag = value.get(key, True)
    if not isinstance(flag, bool):
        raise audit_rules.RulesError(f'"template_ignore.{key}" must be true or false')
    return flag


def _pattern_list(value, key):
    patterns = value.get(key, [])
    if isinstance(patterns, str):
        patterns = [patterns]
    if not isinstance(patterns, list) or not all(isinstance(p, str) and p for p in patterns):
        raise audit_rules.RulesError(f'"template_ignore.{key}" must be a list of regular expressions')
    for pattern in patterns:
        try:
            re.compile(pattern)
        except re.error as exc:
            raise audit_rules.RulesError(f"template_ignore pattern {pattern!r} is not valid: {exc}")
    return tuple(patterns)


def apply_ignore_overrides(value):
    """IgnoreRules from the config "template_ignore" object (None = the defaults)."""
    if value is None:
        return DEFAULT_IGNORE
    if not isinstance(value, dict):
        raise audit_rules.RulesError(
            f'"template_ignore" must be an object with the keys {", ".join(IGNORE_KEYS)}'
        )
    unknown = sorted(set(value) - set(IGNORE_KEYS))
    if unknown:
        raise audit_rules.RulesError(
            f"unknown template_ignore key(s): {', '.join(unknown)}. Known: {', '.join(IGNORE_KEYS)}"
        )
    return IgnoreRules(
        ip_addresses=_flag(value, "ip_addresses"),
        patterns=_pattern_list(value, "patterns"),
        acl_entries=_flag(value, "acl_entries"),
        acl_patterns=_pattern_list(value, "acl_patterns"),
        secrets=_flag(value, "secrets"),
        secret_patterns=_pattern_list(value, "secret_patterns"),
    )


def describe_ignore_rules(ignore):
    """Rows of (setting, value, description) for display."""
    rows = [(
        "ip_addresses", "on" if ignore.ip_addresses else "off",
        "IPv4 (with /prefix, masks, host:port) and IPv6 addresses are replaced by "
        f"{IP_PLACEHOLDER} in template bodies and parameter defaults before comparing.",
    )]
    rows.append((
        "acl_entries", "on" if ignore.acl_entries else "off",
        "The entries (permit, deny, evaluate, dynamic and remark lines) of access lists in template bodies are "
        f"not compared: each ACL is reduced to its header and {audit_template_mask.ACL_PRESENT} or "
        f"{audit_template_mask.ACL_EMPTY}. A trailing date on a named ACL (YYYY-MM-DD, YYYYMMDD, "
        "MM-DD-YYYY; separators `-`/`_`/`.`/whitespace or glued; optional v/V) is stripped so dated "
        "names still match. A missing or empty "
        "ACL is a difference; different entries are not. Covers ip, ipv6 and mac access-list blocks and "
        "numbered access-list N lines.",
    ))
    for pattern in ignore.acl_patterns:
        rows.append(("acl pattern", pattern, "A line matching this regular expression starts an ACL-like block."))
    rows.append((
        "secrets", "on" if ignore.secrets else "off",
        f"The value of passwords, secrets, keys, communities and passphrases in template bodies is replaced by "
        f"{audit_template_mask.SECRET_TOKEN}: a line that is missing on one side is a difference, a different "
        "value is not. Values are never written to the report, the diffs or the console.",
    ))
    for pattern in ignore.secret_patterns:
        rows.append((
            "secret pattern", pattern,
            f"The text this regular expression matches (group 1, or all of it) is replaced by "
            f"{audit_template_mask.SECRET_TOKEN}.",
        ))
    for pattern in ignore.patterns:
        rows.append((
            "pattern", pattern, f"Text matching this regular expression is replaced by {IGNORED_PLACEHOLDER}.",
        ))
    return rows


# --- naming standards ---------------------------------------------------------


@dataclass(frozen=True)
class Violation:
    message: str
    suggestion: str = ""


@dataclass(frozen=True)
class NamingRule:
    key: str
    label: str
    mode: str
    modes: tuple
    description: str

    @property
    def active(self):
        return self.mode != "ignore"


def check_site_code_in_name(name, code):
    if not contains_site_code(name, code):
        return None
    suggestion = strip_site_code(name, code)
    return Violation(
        f"template name contains the site code {code}",
        suggestion or "(nothing is left after removing the site code)",
    )


DEFAULT_NAMING_RULES = (
    NamingRule(
        key="site_code_in_name",
        label="Site code in template name",
        mode="ignore",
        modes=("forbid", "ignore"),
        description="Template names must not contain the controller's site code (its NAME).",
    ),
)

CHECKS = {"site_code_in_name": check_site_code_in_name}


def apply_naming_overrides(overrides, rules=DEFAULT_NAMING_RULES):
    """Naming rules with the modes from the config "template_naming" object."""
    if overrides is None:
        return tuple(rules)
    if not isinstance(overrides, dict):
        raise audit_rules.RulesError('"template_naming" must be an object of rule name to mode')
    by_key = {rule.key: rule for rule in rules}
    unknown = sorted(set(overrides) - set(by_key))
    if unknown:
        raise audit_rules.RulesError(
            f"unknown naming rule(s): {', '.join(unknown)}. Known: {', '.join(sorted(by_key))}"
        )
    result = []
    for rule in rules:
        mode = overrides.get(rule.key, rule.mode)
        if mode not in rule.modes:
            raise audit_rules.RulesError(
                f"naming rule {rule.key!r}: mode must be one of {', '.join(rule.modes)}"
            )
        result.append(replace(rule, mode=mode))
    return tuple(result)


def check_name(name, code, rules):
    """(rule, Violation) for each active naming rule the name breaks."""
    found = []
    for rule in rules:
        if not rule.active:
            continue
        violation = CHECKS[rule.key](name, code)
        if violation is not None:
            found.append((rule, violation))
    return found


def describe_naming_rules(rules):
    """Rows of (key, label, mode, description) for display."""
    return [(r.key, r.label, r.mode, r.description) for r in rules]


# --- projects -----------------------------------------------------------------


def _config_projects(value, label):
    if value is None:
        return None
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise audit_rules.RulesError(f'config "{label}" must be a string or a list of strings')
    names = [v.strip() for v in value if v.strip()]
    return names or None


def resolve_projects(controllers, cli_projects=None, cfg=None):
    """
    Candidate project names per controller, by controller name.

    Order of precedence: the --project list, then the config file's
    controllers.NAME.template_projects, then its top-level template_projects,
    then the controller's TEMPLATE_PROJECT. Raises AuditError naming every
    controller that ends up with none.
    """
    cfg = cfg or {}
    sections = cfg.get("controllers") or {}
    cli = [p.strip() for p in cli_projects or [] if p and p.strip()] or None
    top = _config_projects(cfg.get("template_projects"), "template_projects")
    resolved = {}
    missing = []
    for controller in controllers:
        section = sections.get(controller.name) or {}
        own = _config_projects(
            section.get("template_projects"), f"controllers.{controller.name}.template_projects"
        ) if isinstance(section, dict) else None
        names = cli or own or top
        if not names and controller.template_project:
            names = [controller.template_project]
        if not names:
            missing.append(controller.name)
            continue
        resolved[controller.name] = list(dict.fromkeys(names))
    if missing:
        raise AuditError(
            f"no template project is set for: {', '.join(missing)}. The template audit only "
            "reads one Template Programmer project. Set TEMPLATE_PROJECT=NAME in that "
            "controller's block in controllers.env, or pass --project NAME (repeat for more "
            'than one valid name), or set "template_projects" in the --config file.'
        )
    return resolved


if __name__ == "__main__":
    raise SystemExit(audit_rules.library_notice("audit_template_rules.py"))
