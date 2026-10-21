"""
Configuration module for Cisco DNA Center / Catalyst Center API interactions.

Reads configuration from the process environment. For local development, copy
`.env.example` to `.env` and fill in real values. The `.env` file is loaded with
a small stdlib-only helper (no python-dotenv) and is gitignored — never commit it.

Keys present in `.env` replace the process environment. A saved file is the
controller the next run uses, even when the launcher still holds an old IP.
Keys the file does not set still come from the environment, so CI can inject
secrets without a file.
"""

import os
from pathlib import Path


def _load_env_file(path=None):
    """
    Load KEY=VALUE pairs from a .env file, replacing any value already set.

    Supports blank lines, # comments, and optional single/double quotes.
    Does not implement variable expansion or multiline values.
    """
    if path is None:
        path = Path(__file__).resolve().parent / ".env"
    else:
        path = Path(path)

    if not path.is_file():
        return

    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue

        key, _, value = line.partition("=")
        key = key.strip()
        if not key:
            continue

        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]

        # The saved file wins over a stale value injected by the launcher.
        os.environ[key] = value


_load_env_file()

# Catalyst Center information (read from environment variables once)
ip_add = os.getenv("CATALYST_IP")
if ip_add:
    print(f"Catalyst Center: {ip_add}")
port = int(os.getenv("CATALYST_PORT", "443"))

# Base URL for all endpoints
base_url = f"https://{ip_add}:{port}"

# API endpoints (read from env vars or construct from base_url)
auth_url = f"{base_url}/dna/system/api/v1/auth/token"
devices_url = f"{base_url}/dna/intent/api/v1/network-device"
# Chassis modules (PSU, fans, line cards). Query deviceId is required.
# GET /dna/intent/api/v1/network-device/module
modules_url = f"{devices_url}/module"
# Force inventory resync (PUT body = list of device UUIDs)
devices_sync_url = f"{base_url}/dna/intent/api/v1/network-device/sync"
commands_url = f"{base_url}/dna/intent/api/v1/network-device-poller/cli/read-request"
# Sites (2.3.7.9 Intent API — Get Site / Update Site)
sites_url = f"{base_url}/dna/intent/api/v1/site"
# Built-in report templates (view groups) and report runs
view_groups_url = f"{base_url}/dna/intent/api/v1/data/view-groups"
reports_url = f"{base_url}/dna/intent/api/v1/data/reports"

# Task and file endpoints
task_base_url = f"{base_url}/api/v1/task"
file_base_url = f"{base_url}/api/v1/file"

# Authentication header (provide the full header value via env var)
# Example: export CATALYST_AUTH_HEADER='Basic <base64creds>'
auth_header = os.getenv("CATALYST_AUTH_HEADER")

def _env_bool(name, default="false"):
    """Parse a truthy env string (true/1/yes); missing uses default."""
    return os.getenv(name, default).lower() in ("true", "1", "yes")


# Default settings
# When false, requests use verify=False (common for IP hosts with FQDN certs).
# urllib3 then emits InsecureRequestWarning on every call unless suppressed.
verify_ssl = _env_bool("CATALYST_VERIFY_SSL", "false")

# Silence per-request "Unverified HTTPS request" warnings when verification
# is disabled. Default true so script output is usable. Set the env var to
# false to show the warnings again.
suppress_insecure_ssl_warning = _env_bool(
    "CATALYST_SUPPRESS_INSECURE_SSL_WARNING", "true"
)

if not verify_ssl and suppress_insecure_ssl_warning:
    try:
        import urllib3

        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    except Exception:
        pass
