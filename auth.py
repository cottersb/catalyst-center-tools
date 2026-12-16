"""
Authentication module for Cisco DNA Center API.
Handles token generation and management.
"""

import json

import requests

import config


def get_token(controller=None):
    """
    Generate and return an authentication token from Cisco DNA Center.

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
        token = json.loads(response.text)['Token']
        print(token)
        return token
    except requests.exceptions.RequestException as e:
        raise Exception(f"Failed to obtain token: {str(e)}")
    except (json.JSONDecodeError, KeyError) as e:
        raise Exception(f"Failed to parse token response: {str(e)}")
