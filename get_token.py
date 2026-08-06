"""
Script to retrieve and display authentication token from Cisco DNA Center.
"""

from auth import get_token


def main():
    """Retrieve and print authentication token."""
    try:
        token = get_token()
        print("Token successfully obtained:")
        print(token)
    except Exception as e:
        print(f"Error: {str(e)}")
        return 1
    return 0


if __name__ == "__main__":
    exit(main())