"""
CLI template audit across Catalyst Center deployments (Template Programmer).

Read-only. One baseline controller is compared with the other selected
controllers, inside one named Template Programmer project per controller:

  1. the project is found by name (the candidates come from audit_template_rules:
     --project, the config file, or TEMPLATE_PROJECT in controllers.env),
  2. the project's templates are listed (paged) and each name is reduced to a
     match key by removing the controller's own site code (its NAME),
  3. names that still contain the site code are naming findings,
  4. the baseline's keys missing on a controller are MISSING, a controller's keys
     the baseline lacks are EXTRA,
  5. for templates present on both, the latest committed version of each is read
     (latestVersion=true) and compared with audit_template_content.

Cell statuses of the template matrix: PRESENT, MISSING, EXTRA, ERROR (could not
be read or is ambiguous), N/A (the release does not serve the endpoint). One
failing controller or template is an ERROR and the run continues. Requests use
the pacing, retry and re-login of audit_engine.AuditClient.

Findings of a result: anything that is a FAIL or ERROR finding (naming,
missing, extra, differing content, unreadable data). LOW findings (differing
default values) are reported but are not findings. A run exits 0 whatever it
finds, and 1 when no controller could be read.
"""

from dataclasses import dataclass, field

import requests

import audit_engine
import audit_rules
import audit_template_content as content
import audit_template_rules as rules_mod
import catalyst_endpoints
import catalyst_shapes
import catalyst_versions
from audit_engine import AuditError, Observation, read, reply_json, reply_problem

PRESENT, MISSING, EXTRA, ERROR, NA = "PRESENT", "MISSING", "EXTRA", "ERROR", "N/A"
SAME, DIFFERS, LOW = "SAME", "DIFFERS", "LOW"
FAIL = "FAIL"
KINDS = ("naming", "missing", "extra", "content", "error")

PROGRESS_EVERY = 10
PROJECT_LIST_LIMIT = 8


# --- requests -------------------------------------------------------------------


def read_all(client, operation, params_for, **path_params):
    """
    Every record of a list operation. Paged variants (v2) are followed until a
    short page; v1 answers with the whole list. Returns (Observation with the
    records as body, variant).
    """
    first, variant = read(client, operation, params_for, **path_params)
    if first.status != "ok":
        return first, variant
    items = catalyst_shapes.listing(first.body)
    if variant is not None and variant.shape == "template_v2":
        url = catalyst_endpoints.endpoint_url(client.controller, operation, **path_params)
        offset, page = catalyst_endpoints.PAGE_START, items
        while len(page) >= catalyst_endpoints.PAGE_LIMIT:
            offset += catalyst_endpoints.PAGE_LIMIT
            try:
                response = client.get(url, params=params_for(variant, offset))
            except requests.exceptions.RequestException as exc:
                return Observation("error", message=f"request failed ({type(exc).__name__})"), variant
            bad = reply_problem(response)
            if bad is not None:
                return Observation("error", message=bad.message), variant
            parsed = reply_json(response)
            if parsed.status != "ok":
                return parsed, variant
            page = catalyst_shapes.listing(parsed.body)
            items = items + page
    return Observation("ok", body=items), variant


def _paged(base):
    def params_for(variant, offset):
        params = dict(base)
        if variant is not None and variant.shape == "template_v2":
            params.update({"offset": offset, "limit": catalyst_endpoints.PAGE_LIMIT})
        return params

    return params_for


# --- results ----------------------------------------------------------------------


@dataclass
class Cell:
    status: str
    name: str = ""
    note: str = ""
    content: str = ""  # "" | SAME | DIFFERS | LOW | ERROR | N/A
    content_note: str = ""
    digest: str = ""


@dataclass
class Finding:
    kind: str  # one of KINDS
    severity: str  # FAIL | ERROR
    controller: str
    key: str = ""
    template: str = ""
    detail: str = ""
    suggestion: str = ""
    release: str = ""
    match_key: str = ""


@dataclass
class RenamePair:
    """A baseline-only and a controller-only template that look like the same template."""

    controller: str
    base_key: str
    base_name: str
    key: str
    name: str
    confidence: str  # "high" | "medium"
    reason: str
    content: str = ""  # with --pair-renames: SAME | DIFFERS | LOW | ERROR | N/A


@dataclass
class ContentDiff:
    key: str
    controller: str
    template: str
    release: str
    difference: content.Difference
    baseline_hash: str = ""
    hash: str = ""


@dataclass
class Entry:
    name: str
    role: str  # "baseline" | "compared"
    release: str = ""
    project: str = ""
    note: str = ""
    ok: bool = False
    na: bool = False  # the release does not serve the template API
    templates: int = 0
    requests: int = 0
    retried: int = 0


@dataclass
class TemplateAuditResult:
    baseline: str
    naming_rules: tuple
    max_diff_lines: int = content.DEFAULT_MAX_DIFF_LINES
    ignore: object = rules_mod.DEFAULT_IGNORE
    entries: list = field(default_factory=list)
    keys: list = field(default_factory=list)  # (match key, display name)
    cells: dict = field(default_factory=dict)  # (match key, controller) -> Cell
    findings: list = field(default_factory=list)
    diffs: list = field(default_factory=list)
    renames: list = field(default_factory=list)  # RenamePair
    rename_notes: list = field(default_factory=list)  # (controller, text): not paired

    @property
    def controllers(self):
        return [entry.name for entry in self.entries]

    def problems(self):
        return [f for f in self.findings if f.severity in (FAIL, ERROR)]

    def counts(self):
        counts = {kind: 0 for kind in KINDS}
        for finding in self.problems():
            counts[finding.kind] += 1
        counts["low"] = len({(d.key, d.controller) for d in self.diffs if d.difference.severity == content.LOW})
        counts["renames"] = len(self.renames)
        counts["matched"] = sum(
            1 for (key, name), cell in self.cells.items()
            if name != self.baseline and cell.content in (SAME, DIFFERS, LOW)
        )
        return counts

    @property
    def has_findings(self):
        return bool(self.problems())

    @property
    def finding_count(self):
        return sum(1 for f in self.problems() if f.kind != "error")

    @property
    def error_count(self):
        return sum(1 for f in self.problems() if f.kind == "error")

    @property
    def unusable(self):
        """True when no controller's templates could be read (and not just N/A everywhere)."""
        if any(entry.ok for entry in self.entries):
            return False
        return not all(entry.na for entry in self.entries)

    @property
    def requests_made(self):
        return sum(e.requests for e in self.entries)

    @property
    def retried(self):
        return sum(e.retried for e in self.entries)


# --- one controller ---------------------------------------------------------------


@dataclass
class Source:
    controller: object
    entry: Entry
    client: object = None
    version: object = None
    listing: dict = field(default_factory=dict)  # match key -> record
    duplicates: dict = field(default_factory=dict)  # match key -> [names]
    cache: dict = field(default_factory=dict)  # match key -> (TemplateContent or None, message)
    ignore: object = rules_mod.DEFAULT_IGNORE


def _record(summary, code):
    name = summary["name"]
    return {
        "key": rules_mod.match_key(name, code),
        "display": rules_mod.display_name(name, code),
        "name": name,
        "id": summary["id"],
        "committed": summary["committed"],
        "composite": summary["composite"],
    }


def _group(records):
    listing, duplicates = {}, {}
    for record in records:
        key = record["key"]
        if key in listing:
            duplicates.setdefault(key, [listing[key]["name"]]).append(record["name"])
            continue
        listing[key] = record
    return listing, duplicates


def _find_project(client, names):
    """
    (project dict, message, not served). The project is the one candidate that
    exists; not served is true when the release has no project list.
    """
    observation, _variant = read_all(client, "template_projects", _paged({}))
    if observation.status == "na":
        return None, f"project list not available: {observation.message}", True
    if observation.status != "ok":
        return None, f"could not list projects: {observation.message}", False
    projects = [catalyst_shapes.normalize_project(item) for item in observation.body]
    wanted = {name.casefold(): name for name in names}
    found = [p for p in projects if p["name"].casefold() in wanted and p["id"]]
    if not found:
        known = sorted({p["name"] for p in projects if p["name"]})
        shown = ", ".join(known[:PROJECT_LIST_LIMIT]) + (" ..." if len(known) > PROJECT_LIST_LIMIT else "")
        return None, (
            f"project not found (looked for: {', '.join(names)}; "
            f"{len(known)} project(s) exist{': ' + shown if known else ''})"
        ), False
    if len(found) > 1:
        return None, (
            f"more than one candidate project exists ({', '.join(p['name'] for p in found)}); "
            "name the one to audit with --project"
        ), False
    return found[0], "", False


def collect(controller, names, *, login, delay, retries, timeout, entry, log,
            ignore=rules_mod.DEFAULT_IGNORE):
    """
    Log in, find the project and list its templates. Never raises: a failure
    sets entry.note and leaves entry.ok false.
    """
    source = Source(controller, entry, ignore=ignore)
    code = controller.name
    source.client, source.version = audit_engine.open_client(
        controller, entry, login=login, delay=delay, retries=retries, timeout=timeout, log=log,
        purpose="templates",
    )
    if source.client is None:
        return source

    log(f"  {controller.name}: finding project {' / '.join(names)}")
    project, message, unserved = _find_project(source.client, names)
    if project is None:
        entry.note, entry.na = message, unserved
        log(f"  {controller.name}: {message}")
        return source
    entry.project = project["name"]

    log(f"  {controller.name}: listing templates in project {project['name']}")
    observation, _variant = read_all(
        source.client, "template_list",
        _paged({"projectId": project["id"], "includeVersionDetails": "true"}),
    )
    if observation.status != "ok":
        entry.na = observation.status == "na"
        entry.note = (
            f"template list not available: {observation.message}" if entry.na
            else f"could not list templates: {observation.message}"
        )
        log(f"  {controller.name}: {entry.note}")
        return source
    summaries = [catalyst_shapes.normalize_template_summary(i) for i in observation.body]
    records = [_record(s, code) for s in summaries if s["id"] and s["name"]]
    source.listing, source.duplicates = _group(records)
    entry.templates = len(records)
    entry.ok = True
    log(f"  {controller.name}: {len(records)} template(s)")
    return source


def _read_content(source, key):
    """TemplateContent of the latest committed version, cached. (content, message)."""
    if key in source.cache:
        return source.cache[key]
    record = source.listing[key]
    observation, _variant = read(
        source.client, "template_details",
        lambda variant, offset: {"latestVersion": "true"},
        missing_is_na=False, template_id=record["id"],
    )
    if observation.status != "ok":
        result = (None, observation.message)
    else:
        detail = catalyst_shapes.template_detail(observation.body)
        if detail is None:
            result = (None, "empty template reply")
        else:
            result = (content.parse_details(detail, source.controller.name, source.ignore), "")
    source.cache[key] = result
    return result


# --- the audit --------------------------------------------------------------------


def _add_naming(result, source, rules):
    code = source.controller.name
    for key, record in source.listing.items():
        for rule, violation in rules_mod.check_name(record["name"], code, rules):
            result.findings.append(Finding(
                "naming", FAIL, source.entry.name, record["display"], record["name"],
                f"{rule.label}: {violation.message}", violation.suggestion,
                source.entry.release, key,
            ))


def _add_duplicates(result, source):
    for key, names in source.duplicates.items():
        display = source.listing[key]["display"]
        detail = f"ambiguous: {len(names)} templates share the match key ({', '.join(names)})"
        result.cells[(key, source.entry.name)] = Cell(ERROR, source.listing[key]["name"], detail)
        result.findings.append(Finding(
            "error", ERROR, source.entry.name, display, source.listing[key]["name"], detail,
            release=source.entry.release,
        ))


def _controller_error(result, source):
    entry = source.entry
    result.findings.append(Finding("error", ERROR, entry.name, detail=entry.note, release=entry.release))


def _compare_one(result, base, source, key, source_key=None, cell=None):
    """
    Content comparison of one matched template. A possible rename passes the
    template's key on this controller as source_key and its own cell.
    """
    name = source.entry.name
    source_key = source_key or key
    cell = cell or result.cells[(key, name)]
    base_content, base_message = _read_content(base, key)
    other_content, other_message = _read_content(source, source_key)
    problems = []
    if base_content is None:
        problems.append(f"baseline copy could not be read: {base_message}")
    if other_content is None:
        problems.append(f"could not read the template: {other_message}")
    if problems:
        cell.content, cell.content_note = ERROR, "; ".join(problems)
        result.findings.append(Finding(
            "error", ERROR, name, base.listing[key]["display"], cell.name, cell.content_note,
            release=source.entry.release,
        ))
        return
    cell.digest = content.short_hash(other_content.digest)
    differences, notes = content.compare_content(
        base_content, other_content,
        same_release=catalyst_versions.same_release(base.version, source.version),
        max_diff_lines=result.max_diff_lines,
        base_label=f"{base.entry.name} (baseline) {base.listing[key]['name']}",
        other_label=f"{name} {cell.name}",
    )
    cell.content_note = "; ".join(notes)
    display = base.listing[key]["display"]
    for difference in differences:
        result.diffs.append(ContentDiff(
            key, name, cell.name, source.entry.release, difference,
            content.short_hash(base_content.digest), content.short_hash(other_content.digest),
        ))
        if difference.severity == content.FAIL:
            result.findings.append(Finding(
                "content", FAIL, name, display, cell.name,
                f"{difference.aspect}: {difference.detail}", release=source.entry.release,
            ))
    if any(d.severity == content.FAIL for d in differences):
        cell.content = DIFFERS
    elif differences:
        cell.content = LOW
    elif notes and not (base_content.body or other_content.body):
        cell.content = NA
    else:
        cell.content = SAME
    if base.listing[key]["committed"] is False or source.listing[source_key]["committed"] is False:
        extra = "no committed version; the saved copy was compared"
        cell.content_note = f"{cell.content_note}; {extra}" if cell.content_note else extra


def _compare_pair(result, base, source, pair):
    """Content comparison of a possible rename (--pair-renames); the cells stay missing/extra."""
    cell = Cell(PRESENT, pair.name)
    _compare_one(result, base, source, pair.base_key, pair.key, cell)
    pair.content = cell.content


def _rename_text(pair, baseline_side):
    how = f"{pair.confidence} confidence: {pair.reason}"
    if baseline_side:
        return f"; possible rename: {pair.name!r} on this controller ({how})"
    return f"; possible rename of {pair.base_name!r} on the baseline ({how})"


def _pair_renames(base, source, codes):
    """
    Pair the templates only the baseline has with the ones only this controller
    has. Returns (RenamePair list, notes about candidates left unpaired).

    1. The same normalized body (site code and addresses masked) is the same
       template under another name: high confidence.
    2. Names that are the same words, or nearly the same text, once every site
       code of the run and a trailing date/version suffix are removed: medium
       confidence (so ACL - NTP pairs with ACL - NTP - VYYYY.MM.DD).

    Pairs are one to one. A template with several candidates is left unpaired
    and noted. Nothing here changes what is reported as missing or extra.
    """
    base_only = sorted(k for k in base.listing if k not in source.listing and k not in base.duplicates)
    peer_only = sorted(k for k in source.listing if k not in base.listing and k not in source.duplicates)
    if not base_only or not peer_only:
        return [], []
    name = source.entry.name
    pairs, notes = [], []
    taken_base, taken_peer = set(), set()

    def add(base_key, key, confidence, reason):
        pairs.append(RenamePair(
            name, base_key, base.listing[base_key]["name"], key, source.listing[key]["name"],
            confidence, reason,
        ))
        taken_base.add(base_key)
        taken_peer.add(key)

    def digests(side, keys):
        found = {}
        for key in keys:
            parsed, _message = _read_content(side, key)
            if parsed is not None and parsed.body:
                found.setdefault(parsed.digest, []).append(key)
        return found

    base_digests, peer_digests = digests(base, base_only), digests(source, peer_only)
    for digest in sorted(set(base_digests) & set(peer_digests)):
        left, right = base_digests[digest], peer_digests[digest]
        if len(left) == 1 and len(right) == 1:
            add(left[0], right[0], "high", "identical normalized body")
        else:
            taken_base.update(left)
            taken_peer.update(right)
            notes.append((name, (
                f"{len(left)} baseline template(s) and {len(right)} here have the same body; "
                "not paired: " + ", ".join(sorted(source.listing[k]["name"] for k in right))
            )))

    left_keys = [k for k in base_only if k not in taken_base]
    right_keys = [k for k in peer_only if k not in taken_peer]
    scores = {}
    for lk in left_keys:
        for rk in right_keys:
            score, reason = rules_mod.name_similarity(
                base.listing[lk]["name"], source.listing[rk]["name"], codes,
            )
            if score >= rules_mod.RENAME_RATIO:
                scores[(lk, rk)] = (score, reason)
    for lk in left_keys:
        options = sorted(rk for (a, rk) in scores if a == lk)
        if not options:
            continue
        rk = options[0]
        mutual = sorted(a for (a, b) in scores if b == rk)
        if len(options) == 1 and mutual == [lk]:
            add(lk, rk, "medium", scores[(lk, rk)][1])
        else:
            candidates = ", ".join(sorted(source.listing[o]["name"] for o in options))
            notes.append((name, (
                f"{base.listing[lk]['name']!r} has several possible renames here "
                f"({candidates}); not paired"
            )))
    return sorted(pairs, key=lambda p: p.base_key), notes


def _compare_controller(result, base, source, log, codes=(), pair_renames=False):
    name = source.entry.name
    base_keys, keys = set(base.listing), set(source.listing)
    renames, notes = _pair_renames(base, source, codes)
    result.renames.extend(renames)
    result.rename_notes.extend(notes)
    by_base = {p.base_key: p for p in renames}
    by_peer = {p.key: p for p in renames}
    for key in base.listing:
        if key in base.duplicates or key in source.duplicates:
            continue
        if key in keys:
            result.cells[(key, name)] = Cell(PRESENT, source.listing[key]["name"])
        else:
            result.cells[(key, name)] = Cell(MISSING)
            pair = by_base.get(key)
            result.findings.append(Finding(
                "missing", FAIL, name, base.listing[key]["display"], "",
                f"present on the baseline as {base.listing[key]['name']!r}, not found here"
                + (_rename_text(pair, True) if pair else ""),
                release=source.entry.release,
            ))
    for key, record in source.listing.items():
        if key in base_keys or key in source.duplicates:
            continue
        result.cells[(key, name)] = Cell(EXTRA, record["name"])
        pair = by_peer.get(key)
        result.findings.append(Finding(
            "extra", FAIL, name, record["display"], record["name"],
            "not present on the baseline" + (_rename_text(pair, False) if pair else ""),
            release=source.entry.release,
        ))
    if pair_renames:
        for pair in renames:
            _compare_pair(result, base, source, pair)
    for key in base.duplicates:
        if key in keys and key not in source.duplicates:
            result.cells[(key, name)] = Cell(ERROR, source.listing[key]["name"], "baseline match key is ambiguous")
    matched = [
        key for key in base.listing
        if key in keys and key not in base.duplicates and key not in source.duplicates
    ]
    log(f"  {name}: comparing the content of {len(matched)} matched template(s)")
    for index, key in enumerate(matched, start=1):
        _compare_one(result, base, source, key)
        if index % PROGRESS_EVERY == 0 or index == len(matched):
            log(f"  {name}: content compared {index}/{len(matched)}")


def run_template_audit(baseline, others, projects, naming_rules, *, login,
                       delay=audit_engine.DEFAULT_DELAY, retries=audit_engine.DEFAULT_RETRIES,
                       timeout=audit_engine.DEFAULT_TIMEOUT,
                       max_diff_lines=content.DEFAULT_MAX_DIFF_LINES, ignore=rules_mod.DEFAULT_IGNORE,
                       pair_renames=False, log=print):
    """
    Compare the templates of others with the baseline controller's.

    projects maps each controller name to its candidate project names. Raises
    AuditError when the audit cannot start.

    Templates only one side has are also checked for possible renames (see
    _pair_renames); with pair_renames the content of each pair is compared too.
    """
    others = [c for c in others if c.name != baseline.name]
    if not others:
        raise AuditError("select at least one controller besides the baseline")
    ordered = [baseline] + others
    codes = [controller.name for controller in ordered]
    for controller in ordered:
        if not projects.get(controller.name):
            raise AuditError(f"no template project is set for {controller.name}")

    result = TemplateAuditResult(
        baseline=baseline.name, naming_rules=tuple(naming_rules), max_diff_lines=max_diff_lines,
        ignore=ignore,
    )
    sources = []
    base = None
    for index, controller in enumerate(ordered):
        is_baseline = index == 0
        entry = Entry(controller.name, "baseline" if is_baseline else "compared")
        result.entries.append(entry)
        log(f"[{index + 1}/{len(ordered)}] {controller.name}" + (" (baseline)" if is_baseline else ""))
        source = collect(
            controller, projects[controller.name], login=login, delay=delay, retries=retries,
            timeout=timeout, entry=entry, log=log, ignore=ignore,
        )
        sources.append(source)
        if not source.entry.ok:
            if not entry.na:
                _controller_error(result, source)
            if is_baseline:
                base = source
            continue
        _add_naming(result, source, naming_rules)
        _add_duplicates(result, source)
        if is_baseline:
            base = source
            for key, record in source.listing.items():
                if key not in source.duplicates:
                    result.cells[(key, controller.name)] = Cell(PRESENT, record["name"])
        elif base.entry.ok:
            _compare_controller(result, base, source, log, codes, pair_renames)
        else:
            reason = (
                "baseline release does not serve the template API" if base.entry.na
                else "baseline could not be read"
            )
            for key, record in source.listing.items():
                result.cells.setdefault(
                    (key, controller.name), Cell(PRESENT, record["name"], f"not compared: {reason}"),
                )

    _finish(result, sources, base)
    return result


def _finish(result, sources, base):
    """Matrix keys in order, and ERROR cells for controllers that could not be read."""
    for source in sources:
        if source.client is not None:
            source.entry.requests = source.client.requests_made
            source.entry.retried = source.client.retried
    seen = {}
    for source in [base] + [s for s in sources if s is not base]:
        for key, record in source.listing.items():
            seen.setdefault(key, record["display"])
    ordered = sorted(seen.items(), key=lambda item: (item[1].casefold(), item[0]))
    base_first = [item for item in ordered if item[0] in base.listing]
    rest = [item for item in ordered if item[0] not in base.listing]
    result.keys = base_first + rest
    for source in sources:
        if source.entry.ok:
            continue
        for key, _display in result.keys:
            if source.entry.na:
                cell = Cell(NA, note=source.entry.note)
            else:
                cell = Cell(ERROR, note=f"controller could not be read: {source.entry.note}")
            result.cells.setdefault((key, source.entry.name), cell)


if __name__ == "__main__":
    raise SystemExit(audit_rules.library_notice("audit_template_engine.py"))
