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

Exit status of a result: 2 when anything is a FAIL or ERROR finding (naming,
missing, extra, differing content, unreadable data), else 0. LOW findings
(differing default values) are reported but do not change it.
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
from audit_engine import AuditClient, AuditError, Observation

PRESENT, MISSING, EXTRA, ERROR, NA = "PRESENT", "MISSING", "EXTRA", "ERROR", "N/A"
SAME, DIFFERS, LOW = "SAME", "DIFFERS", "LOW"
FAIL = "FAIL"
KINDS = ("naming", "missing", "extra", "content", "error")

PROGRESS_EVERY = 10
PROJECT_LIST_LIMIT = 8


# --- requests -------------------------------------------------------------------


def _problem(response):
    """Observation for a reply that is not a usable 2xx."""
    status = response.status_code
    if catalyst_endpoints.is_missing(response):
        return Observation("na", message=f"endpoint not served (HTTP {status})")
    if not 200 <= status < 300:
        detail = audit_engine._api_message(response)
        return Observation("error", message=f"HTTP {status}" + (f": {detail}" if detail else ""))
    return None


def _json(response):
    try:
        return Observation("ok", body=response.json())
    except ValueError:
        return Observation("error", message="response was not JSON")


def read(client, operation, params_for, *, missing_is_na=True, **path_params):
    """
    GET one operation through the version registry. Never raises.

    params_for(variant, offset) gives the query for the variant that answers
    (offset is the 1-based first record of a page). Returns (Observation,
    variant); the observation's body is the parsed first page.
    """
    controller = client.controller
    try:
        response, variant = catalyst_endpoints.call_variants(
            controller, operation,
            lambda url, v: client.get(url, params=params_for(v, catalyst_endpoints.PAGE_START)),
            **path_params,
        )
    except catalyst_endpoints.EndpointUnavailable as exc:
        return Observation("na", message=str(exc)), None
    except requests.exceptions.RequestException as exc:
        return Observation("error", message=f"request failed ({type(exc).__name__})"), None
    except Exception as exc:
        return Observation("error", message=f"{type(exc).__name__}: {str(exc)[:160]}"), None
    bad = _problem(response)
    if bad is not None:
        if bad.status == "na" and not missing_is_na:
            bad = Observation("error", message=bad.message.replace("endpoint not served", "not found"))
        return bad, variant
    return _json(response), variant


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
            bad = _problem(response)
            if bad is not None:
                return Observation("error", message=bad.message), variant
            parsed = _json(response)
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
    entries: list = field(default_factory=list)
    keys: list = field(default_factory=list)  # (match key, display name)
    cells: dict = field(default_factory=dict)  # (match key, controller) -> Cell
    findings: list = field(default_factory=list)
    diffs: list = field(default_factory=list)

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
        counts["matched"] = sum(
            1 for (key, name), cell in self.cells.items()
            if name != self.baseline and cell.content in (SAME, DIFFERS, LOW)
        )
        return counts

    @property
    def exit_status(self):
        return 2 if self.problems() else 0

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


def collect(controller, names, *, login, delay, retries, timeout, entry, log):
    """
    Log in, find the project and list its templates. Never raises: a failure
    sets entry.note and leaves entry.ok false.
    """
    source = Source(controller, entry)
    code = controller.name
    log(f"  {controller.name}: logging in")
    try:
        token = login(controller)
    except Exception as exc:
        entry.note = f"login failed: {str(exc)[:160]}"
        log(f"  {controller.name}: {entry.note}")
        return source
    source.version = controller.version
    entry.release = f"{source.version.text} ({source.version.source})"
    log(f"  {controller.name}: release {entry.release}")
    source.client = AuditClient(
        controller, token, delay=delay, retries=retries, timeout=timeout,
        refresh=lambda: login(controller),
    )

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


def _same_release(left, right):
    if left.version is None or right.version is None:
        return True
    return catalyst_versions.compare(left.version.number, right.version.number) == 0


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
            result = (content.parse_details(detail, source.controller.name), "")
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


def _compare_one(result, base, source, key):
    """Content comparison of one matched template."""
    name = source.entry.name
    cell = result.cells[(key, name)]
    base_content, base_message = _read_content(base, key)
    other_content, other_message = _read_content(source, key)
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
        same_release=_same_release(base, source),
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
    if base.listing[key]["committed"] is False or source.listing[key]["committed"] is False:
        extra = "no committed version; the saved copy was compared"
        cell.content_note = f"{cell.content_note}; {extra}" if cell.content_note else extra


def _compare_controller(result, base, source, log):
    name = source.entry.name
    base_keys, keys = set(base.listing), set(source.listing)
    for key in base.listing:
        if key in base.duplicates or key in source.duplicates:
            continue
        if key in keys:
            result.cells[(key, name)] = Cell(PRESENT, source.listing[key]["name"])
        else:
            result.cells[(key, name)] = Cell(MISSING)
            result.findings.append(Finding(
                "missing", FAIL, name, base.listing[key]["display"], "",
                f"present on the baseline as {base.listing[key]['name']!r}, not found here",
                release=source.entry.release,
            ))
    for key, record in source.listing.items():
        if key in base_keys or key in source.duplicates:
            continue
        result.cells[(key, name)] = Cell(EXTRA, record["name"])
        result.findings.append(Finding(
            "extra", FAIL, name, record["display"], record["name"],
            "not present on the baseline", release=source.entry.release,
        ))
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
                       max_diff_lines=content.DEFAULT_MAX_DIFF_LINES, log=print):
    """
    Compare the templates of others with the baseline controller's.

    projects maps each controller name to its candidate project names. Raises
    AuditError when the audit cannot start.
    """
    others = [c for c in others if c.name != baseline.name]
    if not others:
        raise AuditError("select at least one controller besides the baseline")
    ordered = [baseline] + others
    for controller in ordered:
        if not projects.get(controller.name):
            raise AuditError(f"no template project is set for {controller.name}")

    result = TemplateAuditResult(
        baseline=baseline.name, naming_rules=tuple(naming_rules), max_diff_lines=max_diff_lines,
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
            timeout=timeout, entry=entry, log=log,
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
            _compare_controller(result, base, source, log)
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
