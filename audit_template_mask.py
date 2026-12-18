"""
Presence-only normalization of template bodies: ACL entries and secret values.

Two things differ between sites on purpose and must not be findings:

  ACLs     The entries of an access list (permit/deny lines) differ from site to
           site. Each ACL is reduced to its header and one line saying whether
           it has entries, so an ACL that is missing on a controller or empty is
           still found but different entries are not.
  secrets  Passwords, keys, communities and similar values differ by design.
           The value is replaced by SECRET_TOKEN, so a line that is missing on
           one side is still found but different values are not. The values
           never reach a diff, a report or the console.

Both work on text lines, with no knowledge of the template language: Velocity
directives (lines starting with #) are never changed, and a template variable
used as a value ($name, ${name}) counts as a value.

The built-in patterns are SECRET_PATTERN_SOURCES and the ACL header patterns
below; the config file extends them ("template_ignore": acl_patterns,
secret_patterns, see audit_template_rules). Matching is case-insensitive.
"""

import re

import audit_rules

SECRET_TOKEN = "<secret configured>"
ACL_PRESENT = "<ACL entries present>"
ACL_EMPTY = "<ACL empty>"

_VALUE = r'(?:"[^"]*"|\S+)'
# An optional one-digit encryption type (0, 5, 6, 7, 8, 9) before the value.
_TYPED = rf"(?:\d\s+)?{_VALUE}"
_NOT_PART_OF_WORD = r"(?<![\w$%{}<-])"

# Lines that never hold a secret: comments, descriptions, negations, banners.
_SKIPPED_LINE = re.compile(r"(?i)^\s*(?:no\s|!|#|description\b|remark\b|banner\b|alias\b)")

# Each pattern's group "v" is the text that is replaced by SECRET_TOKEN.
SECRET_PATTERN_SOURCES = (
    # enable secret/password [level N] [type] value; username X password/secret [type] value;
    # line/neighbor/isis ... password value
    rf"{_NOT_PART_OF_WORD}(?:password|secret)\s+(?:level\s+\d+\s+)?(?P<v>{_TYPED})",
    # snmp-server community STRING [RO|RW] [acl]
    rf"^\s*snmp-server\s+community\s+(?P<v>{_VALUE})",
    # snmp-server host H [traps|informs] [version 1|2c] STRING ...
    rf"^\s*snmp-server\s+host\s+\S+\s+(?:\S+\s+)*?version\s+(?:1|2c)\s+(?P<v>{_VALUE})",
    rf"^\s*snmp-server\s+host\s+\S+\s+(?:(?:traps|informs)\s+)?(?!version\b|traps\b|informs\b)(?P<v>{_VALUE})",
    # snmp-server user NAME GROUP v3 ... auth sha PASS priv aes 128 PASS
    rf"^\s*snmp-server\s+user\b.*?\bauth\s+[\w-]+\s+(?P<v>{_VALUE})",
    rf"^\s*snmp-server\s+user\b.*?\bpriv\s+(?:[\w-]+\s+)?(?:(?:128|192|256)\s+)?(?P<v>{_VALUE})",
    # tacacs/radius keys on one line: tacacs-server key 7 X, radius-server host H key X, server-private H key 7 X
    rf"^\s*(?:tacacs-server|radius-server|server-private|server)\b.*?\s+key\s+(?P<v>{_TYPED})",
    # key-string [type] value (key chains)
    rf"{_NOT_PART_OF_WORD}key-string\s+(?:(?:text|encrypted|ascii|hex)\s+)?(?P<v>{_TYPED})",
    # pre-shared-key [local|remote|address A [mask]|hostname H] [key] [type] value (not "key-chain NAME")
    rf"{_NOT_PART_OF_WORD}pre-shared-key\b(?:\s+(?:local|remote|address\s+\S+(?:\s+\S+)?|hostname\s+\S+))*"
    rf"(?:\s+key)?\s+(?!key-chain\b)(?P<v>{_TYPED})",
    # crypto isakmp key [type] value address A
    rf"^\s*crypto\s+isakmp\s+key\s+(?P<v>{_TYPED})",
    # ntp authentication-key N md5 value [type]
    rf"^\s*ntp\s+authentication-key\s+\d+\s+[\w-]+\s+(?P<v>{_VALUE}(?:\s+\d)?)\s*$",
    # ip ospf authentication-key [type] value (the NTP form is the pattern above)
    rf"(?<!ntp ){_NOT_PART_OF_WORD}authentication-key\s+(?P<v>{_TYPED})",
    # ip ospf message-digest-key N md5 [type] value
    rf"{_NOT_PART_OF_WORD}message-digest-key\s+\d+\s+[\w-]+\s+(?P<v>{_TYPED})",
    # standby N authentication [text] value; vrrp N authentication text value
    rf"^\s*standby\s+\d+\s+authentication\s+(?:text\s+)?(?!md5\b)(?P<v>{_VALUE})",
    rf"{_NOT_PART_OF_WORD}authentication\s+text\s+(?P<v>{_VALUE})",
    # wireless: security wpa psk set-key ascii 0 PASS; wpa-psk ascii PASS; passphrase PASS
    rf"{_NOT_PART_OF_WORD}set-key\s+(?:ascii|hex)\s+(?P<v>{_TYPED})",
    rf"{_NOT_PART_OF_WORD}wpa-psk\s+(?:ascii|hex)\s+(?P<v>{_TYPED})",
    rf"{_NOT_PART_OF_WORD}passphrase\s+(?P<v>{_TYPED})",
    rf"{_NOT_PART_OF_WORD}shared-secret\s+(?P<v>{_TYPED})",
)
SECRET_PATTERNS = tuple(re.compile(source, re.IGNORECASE) for source in SECRET_PATTERN_SOURCES)

# #set($enablePassword = "literal"): a literal assigned to a variable whose name looks secret.
_SET_SECRET = re.compile(
    r"""(?i)^\s*#set\s*\(\s*\$!?\{?\w*(?:password|secret|passphrase|community|psk|key)\w*\}?\s*=\s*"""
    r"""(?P<v>"[^"]*"|'[^']*'|[^\s)]+)"""
)

# "key [type] value" in an AAA server block; in a key chain "key N" is the key's number.
_BLOCK_KEY = re.compile(rf"(?i)^\s*key\s+(?P<v>{_TYPED})")
_KEY_CHAIN = re.compile(r"(?i)^\s*key\s+chain\b")
_KEY_CHAIN_MEMBER = re.compile(r"(?i)^\s*(?:key|key-string|accept-lifetime|send-lifetime|cryptographic-algorithm)\b")

ACL_RESERVED_NAMES = frozenset({
    "standard", "extended", "role-based", "resequence", "log", "log-update", "logging",
    "hardware", "persistent", "fragments", "match-local-traffic", "dynamic",
})
# Name is the rest of the line (may include spaces: "ACL - NTP"). Reserved
# command keywords (resequence, hardware, ...) are rejected in _named_acl_header
# by the first token, so "ip access-list resequence NAME ..." is not an ACL.
_ACL_NAMED = re.compile(
    r"(?i)^(?:ip|ipv6|mac)\s+access-list\s+(?:(?:standard|extended|role-based)\s+)?(?P<name>.+?)\s*$"
)
_ACL_NUMBERED = re.compile(r"(?i)^access-list\s+(?P<number>\d+)\s+(?P<rest>\S.*)$")
_ACE = re.compile(r"(?i)^\s*(?:\d+\s+)?(?:permit|deny|evaluate|dynamic)\b")
_REMARK = re.compile(r"(?i)^\s*(?:\d+\s+)?remark\b")
_DIRECTIVE = re.compile(r"^\s*#")

# Trailing date on an ACL name only (not template names): years 1900–2099.
# Separators between the basename and the date, and between date parts: `-`,
# `_`, `.`, whitespace, or glued (no separator). Optional case-insensitive v/V
# may sit before the date (after a separator, or glued: NAMEV2024.01.15).
_YEAR = r"(?:19|20)\d{2}"
_MONTH = r"(?:0[1-9]|1[0-2])"
_DAY = r"(?:0[1-9]|[12]\d|3[01])"
_SEP = r"[-_.\s]"
_LEAD = rf"(?:{_SEP}+[vV]?|[vV])?"  # sep(+optional v), glued V, or glued date
_YMD = rf"{_YEAR}{_SEP}+{_MONTH}{_SEP}+{_DAY}"
_MDY = rf"{_MONTH}{_SEP}+{_DAY}{_SEP}+{_YEAR}"
_COMPACT = rf"{_YEAR}{_MONTH}{_DAY}"
_TRAILING_ACL_DATE = re.compile(
    rf"(?:{_LEAD}(?:{_YMD}|{_MDY}|{_COMPACT}))$"
)


def compile_patterns(patterns):
    return tuple(re.compile(pattern, re.IGNORECASE) for pattern in patterns)


# --- secrets ------------------------------------------------------------------


def _spans(line, patterns):
    spans = []
    for pattern in patterns:
        for match in pattern.finditer(line):
            start, end = match.span("v") if "v" in pattern.groupindex else match.span()
            if end > start and not line.startswith(SECRET_TOKEN, start):
                spans.append((start, end))
    return spans


def _replace_spans(line, spans):
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    for start, end in reversed(merged):
        line = line[:start] + SECRET_TOKEN + line[end:]
    return line


def mask_secrets(text, extra_patterns=()):
    """
    Text with the value of every secret-bearing line replaced by SECRET_TOKEN.

    extra_patterns are compiled regular expressions; the text of their first
    group (the whole match when they have none) is the value that is replaced.
    """
    out = []
    in_key_chain = False
    for line in str(text or "").split("\n"):
        stripped = line.strip()
        if _KEY_CHAIN.match(line):
            in_key_chain = True
        elif stripped == "!" or (
            in_key_chain and stripped and not line[0].isspace() and not _DIRECTIVE.match(line)
            and not _KEY_CHAIN_MEMBER.match(line)
        ):
            in_key_chain = False
        if _SET_SECRET.match(line):
            out.append(_replace_spans(line, _spans(line, (_SET_SECRET,))))
            continue
        if not stripped or _SKIPPED_LINE.match(line):
            out.append(line)
            continue
        spans = _spans(line, SECRET_PATTERNS)
        if not in_key_chain:
            spans += _spans(line, (_BLOCK_KEY,))
        for pattern in extra_patterns:
            for match in pattern.finditer(line):
                start, end = match.span(1) if pattern.groups else match.span()
                if end > start and not line.startswith(SECRET_TOKEN, start):
                    spans.append((start, end))
        out.append(_replace_spans(line, spans) if spans else line)
    return "\n".join(out)


# --- ACLs ---------------------------------------------------------------------


def strip_trailing_acl_date(name):
    """
    ACL name with a trailing date suffix removed, if present.

    Only the end of the name is considered. Separators between the basename and
    the date, and between date parts, may be `-`, `_`, `.`, whitespace, or
    absent (glued). An optional case-insensitive `v`/`V` may precede the date
    (`NAME-v2024-01-15`, `NAME V2024.01.15`, `NAMEV2024.01.15`, `NAME2024.01.15`,
    `NAME20240115`). Date shapes: YYYY-MM-DD, MM-DD-YYYY, or YYYYMMDD.

    Years 1900–2099; months 01–12; days 01–31. Mid-name dates, incomplete
    suffixes, and a name that is only a date are left alone. Template names are
    not passed here.
    """
    text = str(name or "")
    stripped = _TRAILING_ACL_DATE.sub("", text)
    return stripped if stripped else text


def _named_acl_header(line):
    """Header line for a named access-list with any trailing date on the name stripped."""
    match = _ACL_NAMED.match(line)
    if not match:
        return None
    name = match.group("name")
    first = name.split(None, 1)[0].lower()
    if first in ACL_RESERVED_NAMES:
        return None
    stripped = strip_trailing_acl_date(name)
    if stripped == name:
        return line
    return line[:match.start("name")] + stripped + line[match.end("name"):]


def _acl_header(line, extra_patterns):
    """The header text of a named ACL (or ACL-like block) that starts at this line, else None."""
    named = _named_acl_header(line)
    if named is not None:
        return named
    if line.strip() and any(pattern.search(line) for pattern in extra_patterns):
        return line
    return None


def _continues_block(line):
    """True for the lines that belong to a named ACL block after its header."""
    if not line.strip() or _DIRECTIVE.match(line):
        return True
    return line[0].isspace() or bool(_ACE.match(line) or _REMARK.match(line))


def reduce_acls(text, extra_patterns=()):
    """
    Text with every ACL reduced to its header and a presence line.

    A named ACL (ip/ipv6/mac access-list [standard|extended|role-based] NAME) keeps
    its header line followed by ACL_PRESENT or ACL_EMPTY; NAME may include spaces
    (for example "ACL - NTP"). A trailing date on the name (YYYY-MM-DD, YYYYMMDD,
    MM-DD-YYYY and separator variants, with an optional leading v/V) is stripped
    so periodically dated ACL names still match. Its permit, deny, evaluate,
    dynamic and remark lines are dropped, as are its sequence numbers. Other
    lines inside the block (a statistics line, a Velocity directive) stay and
    blank lines inside it are dropped. Numbered ACLs (access-list N ...) become
    one line "access-list N" plus the presence token at the place of the first
    entry. Extra acl_patterns headers are not date-stripped.
    """
    lines = str(text or "").split("\n")
    numbered = {}
    for line in lines:
        match = _ACL_NUMBERED.match(line)
        if match:
            entry = numbered.setdefault(match.group("number"), [False])
            if not _REMARK.match(match.group("rest")):
                entry[0] = True

    out = []
    done = set()
    index = 0
    while index < len(lines):
        line = lines[index]
        header = _acl_header(line, extra_patterns)
        if header is not None:
            index += 1
            entries = 0
            kept = []
            trailing_blank = False
            while index < len(lines) and _continues_block(lines[index]):
                member = lines[index]
                trailing_blank = not member.strip()
                if _ACE.match(member):
                    entries += 1
                elif member.strip() and not _REMARK.match(member):
                    kept.append(member)
                index += 1
            out.append(header)
            out.append(f" {ACL_PRESENT if entries else ACL_EMPTY}")
            out.extend(kept)
            if trailing_blank:
                out.append("")
            continue
        match = _ACL_NUMBERED.match(line)
        if match:
            number = match.group("number")
            if number not in done:
                done.add(number)
                out.append(f"access-list {number} {ACL_PRESENT if numbered[number][0] else ACL_EMPTY}")
            index += 1
            continue
        out.append(line)
        index += 1
    return "\n".join(out)


if __name__ == "__main__":
    raise SystemExit(audit_rules.library_notice("audit_template_mask.py"))
