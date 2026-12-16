"""
Rules for the CLI template audit: site codes, match keys, naming standards and
which Template Programmer project each controller is audited in.

Site code. Each controller's NAME in controllers.env is its 4-letter site code.
Some template names contain it and some do not, so the code is removed from a
name before templates are matched across controllers (match_key), and a name
that still carries it is a naming finding (naming standard below).

The code counts as part of a name when it stands alone between separators or at
either end, ignoring case: "ABCD-Access", "Access_abcd_Base", "Access ABCD".
"ABCDE" and "XABCD" do not contain the code ABCD. The separators are '-', '_',
'.' and white space.

Naming standards live in DEFAULT_NAMING_RULES, the one place that lists them.
A rule can be switched with the "template_naming" object of the --config file:

  {"template_naming": {"site_code_in_name": "ignore"}}

To add a standard later, add a NamingRule to DEFAULT_NAMING_RULES and a check
function to CHECKS (a function of name and site code that returns None or a
Violation). Only "site_code_in_name" exists today.
"""

import re
from dataclasses import dataclass, replace

import audit_rules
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


def display_name(name, code):
    """The name shown as the match key in the report: the stripped name."""
    return strip_site_code(name, code) or str(name or "")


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
        mode="forbid",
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
