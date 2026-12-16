"""
Authentication module for Cisco DNA Center API.
Handles token generation and management.
"""

import json
import sys

import requests

import catalyst_shapes
import catalyst_versions
import config


def auth_headers(token, extra=None):
    """JSON request headers carrying the X-Auth-Token. `extra` adds or replaces entries."""
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Auth-Token": token,
    }
    if extra:
        headers.update(extra)
    return headers


def get_token(controller=None):
    """
    Generate and return an authentication token from Cisco DNA Center.

    The token is returned, never printed or logged, and error messages carry
    only the request error, not the token or the Authorization header.

    After login the controller's release is read once (unless the controller
    sets CATALYST_API_VERSION) so later calls use that release's endpoints.

    Args:
        controller: Location to log in to. Defaults to config.active.

    Returns:
        str: Authentication token

    Raises:
        Exception: If token generation fails
    """
    controller = config.resolve_controller(controller)
    payload = {}
    headers = {
        'Content-Type': 'application/json',
        'Authorization': controller.auth_header
    }

    try:
        response = requests.request(
            "POST",
            controller.auth_url,
            headers=headers,
            data=payload,
            verify=controller.verify_ssl
        )
        response.raise_for_status()
        token = catalyst_shapes.token_from_body(json.loads(response.text))
        catalyst_versions.detect_version(controller, token)
        return token
    except requests.exceptions.RequestException as e:
        raise Exception(f"Failed to obtain token: {str(e)}")
    except (json.JSONDecodeError, KeyError) as e:
        raise Exception(f"Failed to parse token response: {str(e)}")


def login(controller=None, fetch=None):
    """
    Token for the controller, or None after printing the reason to stderr.

    The shared first step of the CLI tools. `fetch` replaces get_token (the
    audit commands pass their own so tests and wrappers can swap the login).
    """
    try:
        return (fetch or get_token)(controller)
    except Exception as e:
        print(f"Error obtaining token: {e}", file=sys.stderr)
        return None
