"""
Package version for catalyst-center-tools.

The single source of truth is the VERSION file next to this module (YY.MM.N,
no leading v). Keep that file identical to the Git tag / GitHub Release name.
"""

from pathlib import Path


def get_version():
    """Return the VERSION file contents (stripped)."""
    path = Path(__file__).resolve().with_name("VERSION")
    return path.read_text(encoding="utf-8").strip()


def add_version_argument(parser):
    """Add --version that prints the package version and exits."""
    parser.add_argument(
        "--version",
        action="version",
        version="%(prog)s {}".format(get_version()),
    )


if __name__ == "__main__":
    print(get_version())
