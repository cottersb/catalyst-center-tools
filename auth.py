"""
Authentication module for Cisco DNA Center API.
Handles token generation and management.
"""

import requests
import json
from config import auth_url, auth_header, verify_ssl

def get_token():
    """
    Generate and return an authentication token from Cisco DNA Center.
    
    Returns:
        str: Authentication token
        
    Raises:
        Exception: If token generation fails
    """
    payload = {}
    headers = {
        'Content-Type': 'application/json',
        'Authorization': auth_header
    }
    
    try:
        response = requests.request(
            "POST", 
            auth_url, 
            headers=headers, 
            data=payload, 
            verify=verify_ssl
        )
        response.raise_for_status()
        token = json.loads(response.text)['Token']
        print(token)
        return token
    except requests.exceptions.RequestException as e:
        raise Exception(f"Failed to obtain token: {str(e)}")
    except (json.JSONDecodeError, KeyError) as e:
        raise Exception(f"Failed to parse token response: {str(e)}")
