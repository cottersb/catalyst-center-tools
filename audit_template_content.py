"""
Template content normalization and comparison for the CLI template audit.

A template read from the API (the latest committed version) is reduced to a
TemplateContent. Two of them are compared aspect by aspect:

  body              the CLI text, with the controller's site code replaced by a
                    placeholder, line endings unified, trailing white space and
                    surrounding blank lines removed. Differences are FAIL and
                    come with a unified diff (limited length) and a hash.
  parameters        the variable names. A name on one side only is FAIL.
  default values    the default of a variable both sides have. LOW: reported,
                    but they are not findings, because variable
                    bindings and defaults may differ legitimately.
  language, software type/variant/version, device types, composite and
  containing templates: FAIL when they differ.

Releases may differ. When an aspect's field is missing from the reply of one
side and the two controllers run different releases, that aspect is not compared
(N/A) instead of reported: the field may simply not exist on that release.

Addresses. Both bodies, and the parameter defaults, also have IP addresses
replaced by a placeholder (and any extra patterns of the config's
"template_ignore" object), so only the rest of the text is compared. See
audit_template_rules.IgnoreRules.

Secrets: template bodies can contain credentials. Diff lines have the value
after password, secret, community and similar words replaced with <redacted>,
and the defaults of variables whose names look secret are never shown. The
console never prints template text.
"""

import difflib
import hashlib
import re
from dataclasses import dataclass, field

import audit_rules
import audit_template_rules
import catalyst_shapes

PLACEHOLDER = "<SITE>"
FAIL, LOW = "FAIL", "LOW"
DEFAULT_MAX_DIFF_LINES = 40
HASH_LENGTH = 16

ATTRIBUTES = (
    ("language", "language"),
    ("softwareType", "software type"),
    ("softwareVariant", "software variant"),
    ("softwareVersion", "software version"),
)

_SECRET_LINE = re.compile(
    r"(?i)(?<!<)\b(password|secret|community|passphrase|key-string|pre-shared-key|privatekey|token)\b"
    r"(\s+(?:\d+\s+)?)(?!<secret configured>)(\S+)"
)
# A template variable ($name, ${name}) is not a secret value; "$9$..." is a hash.
_VARIABLE = re.compile(r"\$[A-Za-z{]")


def replace_site_code(text, code):
    """Text with every occurrence of the site code (any case) replaced by a placeholder."""
    if not code:
        return text
    return re.sub(re.escape(code), PLACEHOLDER, text, flags=re.IGNORECASE)


def normalize_body(text, code="", ignore=audit_template_rules.DEFAULT_IGNORE):
    """
    Comparable CLI text: unified line endings, no trailing white space, site code
    and addresses (per `ignore`) masked.
    """
    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    body = "\n".join(line.rstrip() for line in lines).strip("\n")
    return ignore.apply_body(replace_site_code(body, code))


def content_hash(text):
    """SHA-256 of normalized text, as hex."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def short_hash(digest):
    return digest[:HASH_LENGTH]


def redact_line(line):
    """The line with the value after a secret-looking word hidden."""
    def hide(match):
        if _VARIABLE.match(match.group(3)):
            return match.group(0)
        return f"{match.group(1)}{match.group(2)}<redacted>"

    return _SECRET_LINE.sub(hide, line)


def unified_diff(base, other, base_label, other_label, limit=DEFAULT_MAX_DIFF_LINES):
    """
    Unified diff of two normalized bodies, at most `limit` lines, secrets hidden.
    Returns (text, total_lines).
    """
    lines = list(difflib.unified_diff(
        base.split("\n"), other.split("\n"),
        fromfile=base_label, tofile=other_label, lineterm="", n=2,
    ))
    total = len(lines)
    shown = [redact_line(line) for line in lines[:max(limit, 1)]]
    if total > len(shown):
        shown.append(f"... {total - len(shown)} more diff line(s) not shown")
    return "\n".join(shown), total


@dataclass
class TemplateContent:
    """One template's comparable content. `present` holds the reply's own field names."""

    present: frozenset = frozenset()
    attributes: dict = field(default_factory=dict)
    device_types: tuple = ()
    composite: bool = False
    containing: tuple = ()
    body: str = ""
    parameters: dict = field(default_factory=dict)
    secret_parameters: frozenset = frozenset()
    version: str = ""
    digest: str = ""


def _device_types(value):
    rows = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        parts = [str(item.get(k) or "").strip() for k in ("productFamily", "productSeries", "productType")]
        rows.append(" / ".join(p for p in parts if p))
    return tuple(sorted(r for r in rows if r))


def _default(value, code, ignore):
    text = "" if value is None else str(value)
    return ignore.apply(replace_site_code(text.strip(), code))


def parse_details(detail, code="", ignore=audit_template_rules.DEFAULT_IGNORE):
    """TemplateContent from a template details reply (a dict)."""
    detail = detail if isinstance(detail, dict) else {}
    parameters = {}
    secret = set()
    raw_params = detail.get("templateParams")
    for item in raw_params if isinstance(raw_params, list) else []:
        if not isinstance(item, dict) or not item.get("parameterName"):
            continue
        name = replace_site_code(str(item["parameterName"]), code)
        parameters[name] = _default(item.get("defaultValue"), code, ignore)
        if catalyst_shapes.is_secret_name(name):
            secret.add(name)
    containing = []
    raw_containing = detail.get("containingTemplates")
    for item in raw_containing if isinstance(raw_containing, list) else []:
        if isinstance(item, dict) and item.get("name"):
            containing.append(audit_template_rules.match_key(item["name"], code))
    body = normalize_body(detail.get("templateContent"), code, ignore)
    return TemplateContent(
        present=frozenset(detail),
        attributes={key: str(detail.get(key) or "").strip() for key, _label in ATTRIBUTES},
        device_types=_device_types(detail.get("deviceTypes")),
        composite=bool(detail.get("composite")),
        containing=tuple(sorted(containing)),
        body=body,
        parameters=parameters,
        secret_parameters=frozenset(secret),
        version=str(detail.get("version") or ""),
        digest=content_hash(body),
    )


@dataclass
class Difference:
    aspect: str
    severity: str
    detail: str
    baseline_value: str = ""
    value: str = ""
    diff: str = ""


def _listed(names, limit=8):
    names = sorted(names)
    text = ", ".join(names[:limit])
    return text + (f" (+{len(names) - limit} more)" if len(names) > limit else "")


def _comparable(field_name, base, other, comparable_releases):
    """False when the field is missing from one reply and the releases differ."""
    if comparable_releases:
        return True
    return field_name in base.present and field_name in other.present


def compare_content(base, other, *, same_release=True, max_diff_lines=DEFAULT_MAX_DIFF_LINES,
                    base_label="baseline", other_label="this controller"):
    """
    (differences, notes) of other against base.

    notes list the aspects not compared because a release does not serve the
    field. Neither list carries secrets.
    """
    differences = []
    notes = []

    for key, label in ATTRIBUTES:
        if not _comparable(key, base, other, same_release):
            notes.append(f"{label}: field not in the reply of one release")
            continue
        left, right = base.attributes.get(key, ""), other.attributes.get(key, "")
        if left.casefold() != right.casefold():
            differences.append(Difference(label, FAIL, f"{label} differs", left, right))

    if not _comparable("deviceTypes", base, other, same_release):
        notes.append("device types: field not in the reply of one release")
    elif base.device_types != other.device_types:
        differences.append(Difference(
            "device types", FAIL, "device types differ",
            "; ".join(base.device_types), "; ".join(other.device_types),
        ))

    if not _comparable("composite", base, other, same_release):
        notes.append("composite: field not in the reply of one release")
    elif base.composite != other.composite:
        differences.append(Difference(
            "composite", FAIL, "composite flag differs", str(base.composite).lower(),
            str(other.composite).lower(),
        ))
    if base.composite and other.composite and base.containing != other.containing:
        differences.append(Difference(
            "containing templates", FAIL, "containing templates differ",
            ", ".join(base.containing), ", ".join(other.containing),
        ))

    if not _comparable("templateContent", base, other, same_release):
        notes.append("body: field not in the reply of one release")
    elif base.digest != other.digest:
        diff, total = unified_diff(base.body, other.body, base_label, other_label, max_diff_lines)
        differences.append(Difference(
            "body", FAIL, f"template body differs ({total} diff line(s))",
            short_hash(base.digest), short_hash(other.digest), diff,
        ))

    if not _comparable("templateParams", base, other, same_release):
        notes.append("parameters: field not in the reply of one release")
    else:
        names_base, names_other = set(base.parameters), set(other.parameters)
        missing, extra = names_base - names_other, names_other - names_base
        if missing or extra:
            parts = []
            if missing:
                parts.append(f"missing here: {_listed(missing)}")
            if extra:
                parts.append(f"only here: {_listed(extra)}")
            differences.append(Difference(
                "parameters", FAIL, "; ".join(parts),
                _listed(names_base), _listed(names_other),
            ))
        changed = sorted(
            name for name in names_base & names_other
            if base.parameters[name] != other.parameters[name]
        )
        if changed:
            shown = []
            for name in changed[:8]:
                if name in base.secret_parameters or name in other.secret_parameters:
                    shown.append(f"{name}: differs (value hidden)")
                else:
                    shown.append(f"{name}: {base.parameters[name]!r} vs {other.parameters[name]!r}")
            more = f" (+{len(changed) - 8} more)" if len(changed) > 8 else ""
            differences.append(Difference(
                "default values", LOW,
                f"{len(changed)} default value(s) differ: " + "; ".join(shown) + more,
            ))
    return differences, notes


if __name__ == "__main__":
    raise SystemExit(audit_rules.library_notice("audit_template_content.py"))
