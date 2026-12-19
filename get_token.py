"""
Script to retrieve and display authentication token from Cisco DNA Center.
"""

import argparse
import sys

import app_version
import config
from auth import get_token


def build_parser():
    parser = argparse.ArgumentParser(
        description="Retrieve an authentication token from Catalyst Center.",
    )
    app_version.add_version_argument(parser)
    config.add_controller_arguments(parser)
    return parser


def _run_one(args, controller, multiple):
    try:
        token = get_token(controller)
        print("Token successfully obtained:")
        print(token)
        return 0
    except Exception as e:
        print(f"Error: {str(e)}", file=sys.stderr)
        return 1


def main(argv=None):
    """Retrieve and print an authentication token for each selected controller."""
    args = build_parser().parse_args(argv)
    return config.run_for_controllers(args, _run_one)


if __name__ == "__main__":
    sys.exit(main() or 0)
