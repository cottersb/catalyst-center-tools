"""
Cross-deployment audit: compare the Global-level settings of separate controllers.

One baseline controller is compared with the other selected controllers. For
each controller only the Global site's settings are read, through the same
per-site endpoints, rules and judging as the per-site audit (audit_rules,
audit_engine). Site names and hierarchies below Global are not read or matched.

Releases may differ between controllers. A setting the release does not serve is
N/A. When the releases differ and the response of one side has no such field at
all, the setting is N/A with a note instead of a failure: the field may simply
not exist on that release.
"""

from dataclasses import dataclass, field

import audit_engine
import audit_rules
import catalyst_versions
import sites as sites_api
from audit_engine import ERROR, FAIL, NA, PASS, AuditClient, AuditError, AuditResult, Cell, Extracted

GLOBAL_NAME = "Global"


@dataclass
class ControllerEntry:
    name: str
    role: str  # "baseline" | "compared"
    release: str = ""
    note: str = ""
    requests: int = 0
    retried: int = 0


@dataclass
class CompareResult(AuditResult):
    """AuditResult whose "sites" are controllers (one pseudo site each)."""

    entries: list = field(default_factory=list)


def subject_for(controller):
    return {"id": controller.name, "name": controller.name, "siteNameHierarchy": controller.name}


def find_global(all_sites):
    """The root site, found by its fixed name. Nothing below it is looked at."""
    for site in all_sites:
        if audit_engine.site_name(site).lower() == GLOBAL_NAME.lower():
            return site
    for site in all_sites:
        if str(site.get("name", "")).lower() == GLOBAL_NAME.lower() and not site.get("parentId"):
            return site
    raise AuditError(f"the {GLOBAL_NAME} site was not found")


def _same_release(left, right):
    if left is None or right is None:
        return True
    return catalyst_versions.compare(left.number, right.number) == 0


def judge_across(rule, extracted, baseline, is_baseline, subject, version, baseline_version):
    """judge() plus the cross-release rules (see the module docstring)."""
    comparable = _same_release(version, baseline_version)
    if not is_baseline and not comparable and extracted.status == "empty" and extracted.absent:
        return _not_comparable(
            rule, subject,
            f"field not in the response on release {version.text} "
            f"(baseline release {baseline_version.text})",
        )
    if rule.mode == "match" and not rule.has_expected and not is_baseline and baseline is not None:
        if extracted.status in ("value", "empty"):
            if baseline.status == "na":
                return _not_comparable(rule, subject, f"baseline release does not serve it: {baseline.reason}")
            if (
                not comparable
                and baseline.status == "empty"
                and baseline.absent
                and extracted.status == "value"
            ):
                return _not_comparable(
                    rule, subject,
                    f"field not in the response on baseline release {baseline_version.text} "
                    f"(this release {version.text})",
                )
    return audit_engine.judge(rule, extracted, baseline, is_baseline, subject)


def _not_comparable(rule, subject, reason):
    return Cell(
        site_id=subject["id"],
        site_name=audit_engine.site_name(subject),
        key=rule.key,
        status=NA,
        mode=rule.mode,
        reason=reason,
    )


def _failed(rules, reason):
    return {rule.key: Extracted("error", reason=reason) for rule in rules}


def collect_global(controller, rules, *, login, delay, retries, timeout, entry, log=print):
    """
    Extracted values of the Global site for one controller, by rule key.

    Never raises: a controller that cannot be read yields error values for
    every rule and a note on its entry. Returns (values, version or None).
    """
    log(f"  {controller.name}: logging in")
    try:
        token = login(controller)
    except Exception as exc:
        entry.note = f"login failed: {str(exc)[:160]}"
        log(f"  {controller.name}: {entry.note}")
        return _failed(rules, entry.note), None

    version = controller.version
    entry.release = f"{version.text} ({version.source})"
    if not version.tested:
        entry.note = "not a tested release"
    log(f"  {controller.name}: release {entry.release}")

    client = AuditClient(
        controller, token, delay=delay, retries=retries, timeout=timeout,
        refresh=lambda: login(controller),
    )
    log(f"  {controller.name}: finding the {GLOBAL_NAME} site")
    try:
        all_sites = sites_api.get_sites(token, name=GLOBAL_NAME, controller=controller)
        root = find_global([s for s in all_sites if isinstance(s, dict) and s.get("id")])
    except AuditError as exc:
        entry.note = str(exc)
        log(f"  {controller.name}: {entry.note}")
        return _failed(rules, entry.note), version
    except Exception as exc:
        entry.note = f"could not list sites: {str(exc)[:160]}"
        log(f"  {controller.name}: {entry.note}")
        return _failed(rules, entry.note), version

    observations = {}
    values = {}
    for rule in rules:
        if rule.operation not in observations:
            log(f"  {controller.name}: reading {rule.category} settings ({rule.operation})")
            observations[rule.operation] = audit_engine.fetch_setting(client, rule.operation, root["id"])
        values[rule.key] = audit_engine.extract(rule, observations[rule.operation], root["id"])
    entry.requests = client.requests_made
    entry.retried = client.retried
    return values, version


def run_compare(baseline, others, rules, *, login, delay=audit_engine.DEFAULT_DELAY,
                retries=audit_engine.DEFAULT_RETRIES, timeout=audit_engine.DEFAULT_TIMEOUT,
                log=print):
    """Compare the Global settings of others with the baseline controller's."""
    rules = tuple(r for r in rules if r.active)
    if not rules:
        raise AuditError("every rule is set to ignore; nothing to audit")
    if not others:
        raise AuditError("select at least one controller besides the baseline")

    ordered = [baseline] + [c for c in others if c.name != baseline.name]
    result = CompareResult(
        controller=baseline.name,
        release="",
        baseline=subject_for(baseline),
        sites=[subject_for(c) for c in ordered],
        rules=rules,
    )
    baseline_values = None
    baseline_version = None
    for index, controller in enumerate(ordered):
        is_baseline = index == 0
        entry = ControllerEntry(controller.name, "baseline" if is_baseline else "compared")
        result.entries.append(entry)
        log(f"[{index + 1}/{len(ordered)}] {controller.name}" + (" (baseline)" if is_baseline else ""))
        values, version = collect_global(
            controller, rules, login=login, delay=delay, retries=retries, timeout=timeout,
            entry=entry, log=log,
        )
        if is_baseline:
            baseline_values, baseline_version = values, version
            result.release = entry.release
        subject = subject_for(controller)
        uniform = len({(v.status, v.reason) for v in values.values()}) == 1 and any(
            v.status == "error" for v in values.values()
        )
        for rule in rules:
            cell = judge_across(
                rule, values[rule.key], baseline_values[rule.key], is_baseline, subject,
                version, baseline_version,
            )
            result.cells[(subject["id"], rule.key)] = cell
            if not uniform:
                reason = f" ({cell.reason[:100]})" if cell.reason else ""
                log(f"    {controller.name}: {rule.key}: {cell.status}{reason}")
        result.requests_made += entry.requests
        result.retried += entry.retried
    return result


if __name__ == "__main__":
    raise SystemExit(audit_rules.library_notice("audit_compare.py"))
