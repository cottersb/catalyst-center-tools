"""
Catalyst Center release detection and version arithmetic.

A controller's API behaviour is chosen from its release number. The number
comes from, in order:

  1. CATALYST_API_VERSION (per controller override, see config.py)
  2. the release endpoint, queried once after login
  3. the baseline release, when neither is available

Version tuples are zero-padded to four parts so that (3, 1) and (3, 1, 0)
compare equal.

Support is a minimum floor (MIN_SUPPORTED_RELEASE), not an enumerated list of
every patch. Controllers at or above that floor are treated as supported.
API_MILESTONES are the releases whose published descriptions were checked, and
the points where documented behaviour can change; patches between milestones
inherit the lower bound without a separate registry entry.
"""

import re
from dataclasses import dataclass

import requests

# Floor of the compatibility layer. Controllers at or above this are supported;
# endpoint ranges use this as the default "since" when a path is the same from
# the floor upward.
MIN_SUPPORTED_RELEASE = "2.3.7.9"

# Behaviour used when the release is unknown. Matches the minimum floor.
BASELINE_RELEASE = MIN_SUPPORTED_RELEASE

# Releases whose API descriptions were path-checked, and where registry
# behaviour can differ (for example task/file preference at 3.0, or an
# endpoint that appears only from 3.2). Do not list every identical patch.
API_MILESTONES = ("2.3.7.9", "3.1.6", "3.2.3")

# Tried in order until one answers with a release number.
RELEASE_PATHS = (
    "/dna/intent/api/v1/dnac-release",
    "/dna/system/api/v1/releases/releaseSummary",
)

DETECT_TIMEOUT = 15

_VERSION_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?(?:\.(\d+))?")
_RELEASE_KEYS = ("installedVersion", "releaseVersion", "currentVersion", "version")

_detected = {}
_warned = set()


def parse_version(text):
    """Leading dotted number of text as a tuple, or None. '2.3.7.9-70123' -> (2, 3, 7, 9)."""
    if text is None:
        return None
    match = _VERSION_RE.search(str(text).strip())
    if not match:
        return None
    return tuple(int(part) for part in match.groups() if part is not None)


def pad(version, size=4):
    return tuple(version) + (0,) * (size - len(version))


def format_version(version):
    return ".".join(str(part) for part in version)


def compare(left, right):
    """-1, 0 or 1 comparing two version tuples of any length."""
    a, b = pad(left), pad(right)
    return (a > b) - (a < b)


def min_supported_tuple():
    return parse_version(MIN_SUPPORTED_RELEASE)


@dataclass(frozen=True)
class ApiVersion:
    """A controller release plus where the number came from."""

    number: tuple
    source: str = "default"

    @property
    def text(self):
        return format_version(self.number)

    @property
    def release(self):
        """Closest API milestone at or below this one (lowest when older than all)."""
        return nearest_release(self.number)

    @property
    def tested(self):
        """True when the number is at or above MIN_SUPPORTED_RELEASE."""
        return compare(self.number, min_supported_tuple()) >= 0


def same_release(left, right):
    """True when two ApiVersions are the same release. An unknown (None) side counts as the same."""
    if left is None or right is None:
        return True
    return compare(left.number, right.number) == 0


def nearest_release(number):
    releases = sorted(parse_version(r) for r in API_MILESTONES)
    chosen = releases[0]
    for release in releases:
        if compare(release, number) <= 0:
            chosen = release
    return format_version(chosen)


def baseline_version():
    return ApiVersion(parse_version(BASELINE_RELEASE), source="default")


def normalize_override(value):
    """
    Validate a configured CATALYST_API_VERSION.

    Returns "" for auto-detect, else the dotted number. Raises ValueError when
    the text is not a version.
    """
    text = (value or "").strip()
    if not text or text.lower() == "auto":
        return ""
    number = parse_version(text)
    if number is None or len(number) < 3 or text.strip().lstrip("vV") != format_version(number):
        raise ValueError(f"not a Catalyst Center version: {text!r}")
    return format_version(number)


def host_key(controller):
    """Key of the host a controller points at (address and port)."""
    return (getattr(controller, "ip", None), getattr(controller, "port", None))


def version_from_payload(body):
    """Release number from a release-info response body, or None."""
    if not isinstance(body, dict):
        return None
    inner = body.get("response", body)
    if isinstance(inner, list):
        inner = inner[0] if inner else {}
    if not isinstance(inner, dict):
        return None
    for key in _RELEASE_KEYS:
        number = parse_version(inner.get(key))
        # A bare "1.0" is the response schema version, not a release.
        if number and len(number) >= 3:
            return number
    return None


def get_api_version(controller):
    """Override, else the version detected for this host, else the baseline."""
    override = getattr(controller, "api_version", "") or ""
    if override:
        return ApiVersion(parse_version(override), source="override")
    found = _detected.get(host_key(controller))
    return found or baseline_version()


def set_detected(controller, number):
    version = ApiVersion(tuple(number), source="detected")
    _detected[host_key(controller)] = version
    return version


def clear_detected():
    _detected.clear()
    _warned.clear()


def _warn_once(key, message):
    if key in _warned:
        return
    _warned.add(key)
    print(f"WARNING: {message}")


def describe(version):
    text = f"API version {version.text} ({version.source})"
    if not version.tested:
        text += f"; below minimum supported release {MIN_SUPPORTED_RELEASE}"
    return text


def detect_version(controller, token):
    """
    Resolve and remember the controller's release. Never raises.

    A configured override skips the request. A failed lookup leaves the
    baseline behaviour in place and prints one warning per host.
    """
    override = getattr(controller, "api_version", "") or ""
    if override:
        version = get_api_version(controller)
        _warn_untested(controller, version)
        return version

    cached = _detected.get(host_key(controller))
    if cached:
        return cached

    headers = {"Accept": "application/json", "X-Auth-Token": token}
    for path in RELEASE_PATHS:
        try:
            response = requests.get(
                f"{controller.base_url}{path}",
                headers=headers,
                verify=controller.verify_ssl,
                timeout=DETECT_TIMEOUT,
            )
            if not 200 <= response.status_code < 300:
                continue
            number = version_from_payload(response.json())
        except Exception:
            continue
        if number:
            version = set_detected(controller, number)
            print(describe(version))
            _warn_untested(controller, version)
            return version

    _warn_once(
        ("undetected",) + host_key(controller),
        f"could not read the release from {controller.ip}; assuming {BASELINE_RELEASE} behaviour. "
        "Set CATALYST_API_VERSION to choose one.",
    )
    return baseline_version()


def _warn_untested(controller, version):
    if version.tested:
        return
    _warn_once(
        ("untested", version.text),
        f"release {version.text} is below the minimum supported release "
        f"({MIN_SUPPORTED_RELEASE}). Endpoints are chosen by version number and "
        "retried on alternates when a path is missing.",
    )
