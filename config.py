"""
Configuration module for Cisco DNA Center / Catalyst Center API interactions.

Reads configuration from the process environment. For local development, copy
`.env.example` to `.env` and fill in real values. The `.env` file is loaded with
a small stdlib-only helper (no python-dotenv) and is gitignored — never commit it.

Process environment variables always win over values from `.env`.
In production or CI you may inject env vars without a file.
"""

import os
from pathlib import Path


def _load_env_file(path=None):
    """
    Load KEY=VALUE pairs from a .env file into os.environ if not already set.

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

        # Do not override variables already set in the process environment
        os.environ.setdefault(key, value)


_load_env_file()

# Catalyst Center information (read from environment variables once)
ip_add = os.getenv("CATALYST_IP")
port = int(os.getenv("CATALYST_PORT", "443"))

# Base URL for all endpoints
base_url = f"https://{ip_add}:{port}"

# API endpoints (read from env vars or construct from base_url)
auth_url = f"{base_url}/dna/system/api/v1/auth/token"
devices_url = f"{base_url}/dna/intent/api/v1/network-device"
# Force inventory resync (PUT body = list of device UUIDs)
devices_sync_url = f"{base_url}/dna/intent/api/v1/network-device/sync"
commands_url = f"{base_url}/dna/intent/api/v1/network-device-poller/cli/read-request"
# Sites (2.3.7.9 Intent API — Get Site / Update Site)
sites_url = f"{base_url}/dna/intent/api/v1/site"

# Task and file endpoints
task_base_url = f"{base_url}/api/v1/task"
file_base_url = f"{base_url}/api/v1/file"

# Authentication header (provide the full header value via env var)
# Example: export CATALYST_AUTH_HEADER='Basic <base64creds>'
auth_header = os.getenv("CATALYST_AUTH_HEADER")

# Default settings
verify_ssl = os.getenv("CATALYST_VERIFY_SSL", "false").lower() in ("true", "1", "yes")
