"""
Cross-site settings audit: fetch per-site settings and judge them against rules.

Read-only. For each selected site the settings endpoints named by the active
rules (audit_rules.py) are read once, with inherited values included, through
the version-aware registry in catalyst_endpoints. One failing site or endpoint
is recorded as an ERROR cell and the run continues.

Cell statuses:
  PASS   presence rule: set (directly or inherited). match rule: equals the
         baseline (or the rule's expected value).
  FAIL   presence rule: not set. match rule: differs.
  ERROR  the value could not be read or compared (request failed, no baseline).
  N/A    the release does not serve the endpoint.
"""

import json
import time
from dataclasses import dataclass, field
from fnmatch import fnmatchcase

import requests

import audit_rules
import catalyst_endpoints
import catalyst_shapes
import sites as sites_api

PASS, FAIL, ERROR, NA = "PASS", "FAIL", "ERROR", "N/A"
STATUSES = (PASS, FAIL, ERROR, NA)

RETRY_STATUSES = (429, 502, 503, 504)
DEFAULT_DELAY = 0.1
DEFAULT_RETRIES = 3
DEFAULT_TIMEOUT = 60
BACKOFF_SECONDS = 1.0
MAX_WAIT_SECONDS = 60.0

NOT_SET = "(not set)"


class AuditError(Exception):
    """The audit cannot run as asked (unknown site, no baseline, ...)."""


# --- requests ------------------------------------------------------------------


class AuditClient:
    """
    GET helper with pacing, retries and one re-login.

    Requests start at least `delay` seconds apart. 429 and gateway errors are
    retried with exponential backoff, honouring Retry-After (capped). A 401
    triggers one token refresh through `refresh`.
    """

    def __init__(self, controller, token, *, delay=DEFAULT_DELAY, retries=DEFAULT_RETRIES,
                 timeout=DEFAULT_TIMEOUT, refresh=None, sleep=None, clock=None):
        self.controller = controller
        self.token = token
        self.delay = max(0.0, delay)
        self.retries = max(0, retries)
        self.timeout = timeout
        self.refresh = refresh
        self._sleep = sleep or (lambda seconds: time.sleep(seconds))
        self._clock = clock or time.monotonic
        self._last = None
        self.requests_made = 0
        self.retried = 0

    def _pace(self):
        if self._last is not None and self.delay:
            wait = self.delay - (self._clock() - self._last)
            if wait > 0:
                self._sleep(wait)
        self._last = self._clock()

    def get(self, url, params=None):
        attempt = 0
        refreshed = False
        while True:
            self._pace()
            headers = {"Accept": "application/json", "X-Auth-Token": self.token}
            self.requests_made += 1
            try:
                response = requests.get(
                    url,
                    headers=headers,
                    params=params,
                    verify=self.controller.verify_ssl,
                    timeout=self.timeout,
                )
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
                if attempt >= self.retries:
                    raise
                wait = BACKOFF_SECONDS * (2 ** attempt)
            else:
                status = response.status_code
                if status == 401 and self.refresh and not refreshed:
                    refreshed = True
                    self.token = self.refresh()
                    continue
                if status not in RETRY_STATUSES or attempt >= self.retries:
                    return response
                wait = _retry_after(response) or BACKOFF_SECONDS * (2 ** attempt)
            attempt += 1
            self.retried += 1
            self._sleep(min(wait, MAX_WAIT_SECONDS))


def _retry_after(response):
    headers = getattr(response, "headers", None) or {}
    try:
        value = float(headers.get("Retry-After"))
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


class Sessions:
    """
    One login per controller for a whole run.

    Wraps a login function (controller -> token). Calling it logs in the first
    time and returns the same token afterwards, so the settings audit and the
    template audit of one run share a session. A failed login is remembered and
    raised again without another attempt. refresh() logs in again and replaces
    the shared token; clients use it when a request is answered with a 401.
    """

    def __init__(self, login):
        self._login = login
        self._tokens = {}
        self._errors = {}

    def __call__(self, controller):
        name = controller.name
        if name in self._errors:
            raise self._errors[name]
        if name not in self._tokens:
            try:
                self._tokens[name] = self._login(controller)
            except Exception as exc:
                self._errors[name] = exc
                raise
        return self._tokens[name]

    def state(self, controller):
        """"open" after a successful login, "failed" after a failed one, else None."""
        if controller.name in self._errors:
            return "failed"
        return "open" if controller.name in self._tokens else None

    def refresh(self, controller):
        token = self._login(controller)
        self._tokens[controller.name] = token
        self._errors.pop(controller.name, None)
        return token


def open_client(controller, entry, *, login, delay, retries, timeout, log, purpose=""):
    """
    Log in to a controller and build its paced audit client.

    `login` is a plain login function or a Sessions; with Sessions the token is
    shared with every other client of the run, and a 401 refreshes it for all.

    `purpose` ("global settings", "templates") says what the client is for in the
    log line printed when a session already exists. A login is announced once
    per controller and run; later phases say they reuse the session.

    Returns (client, ApiVersion). A failed login is recorded on entry.note and
    returns (None, None). Sets entry.release.
    """
    state = login.state(controller) if hasattr(login, "state") else None
    if state == "open":
        log(f"  {controller.name}: using the existing session" + (f" to read {purpose}" if purpose else ""))
    elif state != "failed":
        log(f"  {controller.name}: logging in")
    try:
        token = login(controller)
    except Exception as exc:
        entry.note = f"login failed: {str(exc)[:160]}"
        if state == "failed":
            log(f"  {controller.name}: login failed earlier in this run; not retried")
        else:
            log(f"  {controller.name}: {entry.note}")
        return None, None
    relogin = getattr(login, "refresh", login)
    version = controller.version
    entry.release = f"{version.text} ({version.source})"
    log(f"  {controller.name}: release {entry.release}")
    client = AuditClient(
        controller, token, delay=delay, retries=retries, timeout=timeout,
        refresh=lambda: relogin(controller),
    )
    return client, version


@dataclass
class Observation:
    status: str  # "ok" | "na" | "error"
    body: object = None
    message: str = ""


# Platform internal error some controllers return from telemetrySettings. Not a
# missing path: the Intent API is documented from the support floor up, but the
# call can still fail. When the baseline hits this, peers on any release report
# baseline-unavailable unless the failure is softened to N/A.
_NCND00050 = "NCND00050"
_TELEMETRY_NCND00050_NA = (
    "telemetry settings unavailable (NCND00050 internal error on this controller)"
)


def _api_message(response):
    try:
        body = response.json()
    except Exception:
        return ""
    if isinstance(body, dict):
        for key in ("message", "detail", "errorMessage"):
            text = body.get(key)
            if isinstance(text, str) and text.strip():
                return text.strip()[:160]
        inner = body.get("response")
        if isinstance(inner, dict):
            for key in ("message", "detail"):
                text = inner.get(key)
                if isinstance(text, str) and text.strip():
                    return text.strip()[:160]
    return ""


def _is_ncnd00050(observation):
    """True when an error observation names the NCND00050 platform internal error."""
    if observation is None or observation.status != "error":
        return False
    return _NCND00050.lower() in (observation.message or "").lower()


def _is_telemetry_platform_failure(observation):
    """
    True when telemetrySettings failed in a way that may be a bad site id,
    inherited-query quirk, or platform fault — worth retrying, then N/A.

    Matches NCND00050 when present, and any HTTP 500 (some replies omit the
    error code on a later attempt, which previously aborted soft-fail).
    """
    if observation is None or observation.status != "error":
        return False
    message = observation.message or ""
    if _NCND00050.lower() in message.lower():
        return True
    return message.startswith("HTTP 500")


def reply_problem(response):
    """Observation for a reply that is not a usable 2xx, else None."""
    status = response.status_code
    if catalyst_endpoints.is_missing(response):
        return Observation("na", message=f"endpoint not served (HTTP {status})")
    if not 200 <= status < 300:
        detail = _api_message(response)
        return Observation("error", message=f"HTTP {status}" + (f": {detail}" if detail else ""))
    return None


def reply_json(response):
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
    bad = reply_problem(response)
    if bad is not None:
        if bad.status == "na" and not missing_is_na:
            bad = Observation("error", message=bad.message.replace("endpoint not served", "not found"))
        return bad, variant
    return reply_json(response), variant


_TELEMETRY_INHERITED_PARAMS = (
    {"_inherited": "true"},
    {"_inherited": "false"},
    {},
)


def fetch_setting(client, operation, site_id, alternate_site_ids=()):
    """
    Read one per-site settings endpoint, inherited values included. Never raises.

    For telemetry settings, some controllers answer HTTP 500 / NCND00050. The
    published Intent path has no alternate, so the call is retried across
    `_inherited` variants and any alternate Global site ids (legacy GET /site
    when it disagrees with GET /sites). A remaining platform 500 is recorded
    as N/A so match checks do not cascade ERROR to peers on other releases.
    """
    observation, _variant = read(
        client, operation, lambda variant, offset: {"_inherited": "true"}, site_id=site_id
    )
    if operation != "site_telemetry_settings":
        return observation
    if observation.status == "ok" or not _is_telemetry_platform_failure(observation):
        return observation

    site_ids = [site_id]
    for alt in alternate_site_ids or ():
        if alt and alt not in site_ids:
            site_ids.append(alt)

    # First id already tried with _inherited=true; continue from false/bare,
    # then full inherited variants on any alternate id.
    attempts = [(site_id, params) for params in _TELEMETRY_INHERITED_PARAMS[1:]]
    for alt in site_ids[1:]:
        attempts.extend((alt, params) for params in _TELEMETRY_INHERITED_PARAMS)

    for sid, params in attempts:
        retry, _ = read(
            client, operation, lambda variant, offset, p=params: p, site_id=sid
        )
        if retry.status == "ok":
            return retry
        if not _is_telemetry_platform_failure(retry):
            return retry
    return Observation("na", message=_TELEMETRY_NCND00050_NA)


# --- sites ----------------------------------------------------------------------


def site_name(site):
    return site.get("siteNameHierarchy") or site.get("name") or site.get("id") or ""


def site_type(site):
    attrs = sites_api.location_attributes(site)
    return str(site.get("type") or attrs.get("type") or "").lower()


def find_site(all_sites, reference):
    """One site by id, full hierarchy name, or unique plain name."""
    ref = (reference or "").strip()
    for site in all_sites:
        if site.get("id") == ref:
            return site
    lowered = ref.lower()
    exact = [s for s in all_sites if site_name(s).lower() == lowered]
    if len(exact) == 1:
        return exact[0]
    plain = [s for s in all_sites if str(s.get("name", "")).lower() == lowered]
    if len(plain) == 1:
        return plain[0]
    if len(exact) > 1 or len(plain) > 1:
        raise AuditError(f"site {reference!r} is ambiguous; use its full name or id")
    raise AuditError(f"site {reference!r} not found")


def select_sites(all_sites, patterns=None, types=None):
    """
    Sites matching any pattern (all when none) and any type (all when none).

    A pattern is an id, a full hierarchy name, or a glob such as "Global/Area/*"
    (case-insensitive). A pattern that matches nothing is an error.
    """
    wanted_types = {t.lower() for t in types or []}
    chosen = []
    seen = set()
    if patterns:
        for pattern in patterns:
            lowered = pattern.strip().lower()
            matched = [
                s for s in all_sites
                if s.get("id") == pattern.strip() or fnmatchcase(site_name(s).lower(), lowered)
            ]
            if not matched:
                raise AuditError(f"no site matches {pattern!r}")
            for site in matched:
                if site.get("id") not in seen:
                    seen.add(site.get("id"))
                    chosen.append(site)
    else:
        chosen = list(all_sites)
    if wanted_types:
        chosen = [s for s in chosen if site_type(s) in wanted_types]
    return [s for s in chosen if s.get("id")]


# --- judging --------------------------------------------------------------------


@dataclass
class Extracted:
    status: str  # "value" | "empty" | "na" | "error"
    value: object = None
    inherited: tuple = None
    reason: str = ""
    absent: bool = False  # no path of the rule exists in the response at all


def extract(rule, observation, site_id):
    if observation.status == "na":
        return Extracted("na", reason=observation.message)
    if observation.status == "error":
        return Extracted("error", reason=observation.message)
    value, section = catalyst_shapes.setting_value(observation.body, rule.paths, rule.pick)
    if value is None:
        return Extracted("empty", absent=not catalyst_shapes.field_present(observation.body, rule.paths))
    return Extracted("value", value=value, inherited=catalyst_shapes.inherited_from(section, site_id))


def canonical(value):
    """Comparable form: blanks are None, lists are order-insensitive."""
    if catalyst_shapes.is_empty(value):
        return None
    if isinstance(value, dict):
        return {
            str(k): canonical(v)
            for k, v in sorted(value.items(), key=lambda i: str(i[0]))
            if not catalyst_shapes.is_empty(v)
        }
    if isinstance(value, (list, tuple)):
        items = [canonical(v) for v in value if not catalyst_shapes.is_empty(v)]
        return sorted(items, key=lambda v: json.dumps(v, sort_keys=True, default=str))
    if isinstance(value, str):
        return value.strip()
    return value


def display(value):
    if catalyst_shapes.is_empty(value):
        return NOT_SET
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict):
        return "; ".join(f"{k}={display(v)}" for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return ", ".join(display(v) for v in value)
    return str(value)


@dataclass
class Cell:
    site_id: str
    site_name: str
    key: str
    status: str
    mode: str
    value: str = ""
    expected: str = ""
    reason: str = ""
    inherited: str = ""


def _inherited_text(inherited, names):
    if not inherited:
        return ""
    source_id, source_name = inherited
    label = source_name or names.get(source_id) or source_id
    return f"inherited from {label}" if label else "inherited"


def judge(rule, extracted, baseline, is_baseline, site, names=None):
    """
    Cell for one site and rule.

    baseline is the Extracted value of the baseline site for the same rule.
    """
    names = names or {}
    cell = Cell(
        site_id=site.get("id", ""),
        site_name=site_name(site),
        key=rule.key,
        status=PASS,
        mode=rule.mode,
    )
    if extracted.status == "na":
        cell.status, cell.reason = NA, extracted.reason
        return cell
    if extracted.status == "error":
        cell.status, cell.reason = ERROR, extracted.reason
        return cell

    actual = extracted.value if extracted.status == "value" else None
    cell.value = display(actual)
    cell.inherited = _inherited_text(extracted.inherited, names)

    if rule.mode == "presence":
        if actual is None:
            cell.status, cell.reason = FAIL, "not set"
        return cell

    if rule.has_expected:
        expected = rule.expected
        cell.expected = display(expected)
    elif is_baseline:
        cell.expected = cell.value
        cell.reason = "baseline"
        return cell
    elif baseline is None or baseline.status in ("na", "error"):
        # Match rules need a baseline value. Treat a missing/failed baseline as
        # not comparable (N/A), not as an ERROR on every peer.
        cell.status = NA
        cell.reason = "baseline does not provide it" + (
            f" ({baseline.reason})" if baseline is not None and baseline.reason else ""
        )
        return cell
    else:
        expected = baseline.value if baseline.status == "value" else None
        cell.expected = display(expected)

    if canonical(actual) != canonical(expected):
        cell.status = FAIL
        cell.reason = f"differs from {'expected value' if rule.has_expected else 'baseline'}"
    return cell


@dataclass
class AuditResult:
    controller: str
    release: str
    baseline: dict
    sites: list
    rules: tuple
    cells: dict = field(default_factory=dict)
    requests_made: int = 0
    retried: int = 0

    def cell(self, site, key):
        return self.cells.get((site.get("id"), key))

    def all_cells(self):
        for site in self.sites:
            for rule in self.rules:
                cell = self.cell(site, rule.key)
                if cell is not None:
                    yield cell

    def counts(self):
        counts = {status: 0 for status in STATUSES}
        for cell in self.all_cells():
            counts[cell.status] += 1
        return counts

    def problems(self):
        return [c for c in self.all_cells() if c.status in (FAIL, ERROR)]

    @property
    def has_findings(self):
        """Anything that fails a check or could not be read."""
        return bool(self.problems())

    @property
    def finding_count(self):
        return sum(1 for c in self.all_cells() if c.status == FAIL)

    @property
    def error_count(self):
        return sum(1 for c in self.all_cells() if c.status == ERROR)

    @property
    def unusable(self):
        """True when nothing could be read, so there is no usable report."""
        return False


# --- run ------------------------------------------------------------------------


def active_operations(rules):
    seen = []
    for rule in rules:
        if rule.active and rule.operation not in seen:
            seen.append(rule.operation)
    return seen


def run_audit(client, rules, *, baseline_ref=None, site_patterns=None, types=None,
              release="", log=print):
    """Audit the selected sites. Raises AuditError when it cannot start."""
    rules = tuple(r for r in rules if r.active)
    if not rules:
        raise AuditError("every rule is set to ignore; nothing to audit")
    needs_baseline = any(r.mode == "match" and not r.has_expected for r in rules)
    if needs_baseline and not baseline_ref:
        raise AuditError(
            "a baseline site is required (--baseline or \"baseline\" in the config) "
            "because some settings must equal the baseline"
        )

    try:
        all_sites = sites_api.get_sites(
            client.token, controller=client.controller, for_settings=True,
        )
    except Exception as exc:
        raise AuditError(f"could not list sites: {exc}") from None
    all_sites = [s for s in all_sites if isinstance(s, dict) and s.get("id")]
    names = {s["id"]: site_name(s) for s in all_sites}

    baseline = find_site(all_sites, baseline_ref) if baseline_ref else None
    selected = select_sites(all_sites, site_patterns, types)
    if baseline is not None:
        selected = [baseline] + [s for s in selected if s["id"] != baseline["id"]]
    if not selected:
        raise AuditError("no sites selected")

    operations = active_operations(rules)
    result = AuditResult(
        controller=getattr(client.controller, "name", ""),
        release=release,
        baseline=baseline,
        sites=selected,
        rules=rules,
    )

    baseline_values = {}
    total = len(selected)
    for index, site in enumerate(selected, start=1):
        is_baseline = baseline is not None and site["id"] == baseline["id"]
        log(f"[{index}/{total}] {site_name(site)}" + (" (baseline)" if is_baseline else ""))
        observations = {op: fetch_setting(client, op, site["id"]) for op in operations}
        for rule in rules:
            extracted = extract(rule, observations[rule.operation], site["id"])
            if is_baseline:
                baseline_values[rule.key] = extracted
            cell = judge(rule, extracted, baseline_values.get(rule.key), is_baseline, site, names)
            result.cells[(site["id"], rule.key)] = cell

    result.requests_made = client.requests_made
    result.retried = client.retried
    return result


if __name__ == "__main__":
    raise SystemExit(audit_rules.library_notice("audit_engine.py"))
