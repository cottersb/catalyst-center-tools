# Catalyst Center Tools

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)

Command-line utilities for the Cisco Catalyst Center (DNA Center) Intent API. Supported releases: **2.3.7.9, 2.3.7.11, 3.1.6 and 3.2.3** (see [Supported versions](#supported-versions)).

Runtime dependencies are `requests` and `openpyxl`, plus the standard library. Unit tests and `mock_test.py` run locally without a controller.

## Tools

| Command | Script | Purpose |
|---------|--------|---------|
| `cct-menu` | `menu.py` | Numbered prompt to run a tool, view its options, or set them and run |
| `cct-run-commands` | `run_commands.py` | Run read-only CLI commands on devices through the command runner; optional resync + retry; export Excel/CSV |
| `cct-check-cdp-isis` | `check_cdp_isis.py` | Flag CDP adjacencies between in-scope devices that lack a matching ISIS neighbor |
| `cct-check-redundancy` | `check_redundancy.py` | Role-aware uplink redundancy audit from CDP |
| `cct-power-report` | `power_report.py` | PoE report with switch model and PSU columns, written to Excel |
| `cct-update-buildings` | `update_buildings.py` | Export or mass-update building address / GPS from CSV (dry-run by default) |
| `cct-get-token` | `get_token.py` | Check that authentication works |
| | `mock_test.py` | Local dry run of the command-runner pipeline with mocked HTTP |

Supporting modules: `auth.py`, `config.py`, `devices.py`, `device_power.py`, `task_status.py`, `sites.py`, and the version layer `catalyst_versions.py`, `catalyst_endpoints.py`, `catalyst_shapes.py`.

## Install

Requires Python 3.10+.

```bash
git clone <repo-url>
cd catalyst-center-tools

python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e .                   # or: pip install -r requirements.txt
```

`pip install -e .` also installs the `cct-*` commands. Every script can still be run directly, for example `python power_report.py`.

## Configure

Copy the template and fill in your own values. Use placeholders only in anything you share.

```bash
cp .env.example .env
```

```dotenv
CATALYST_IP="catalyst.example.com"
CATALYST_PORT=443
CATALYST_USERNAME=your-username
CATALYST_PASSWORD=your-password
CATALYST_VERIFY_SSL=true
```

| Variable | Description |
|----------|-------------|
| `CATALYST_IP` | Controller hostname or IP |
| `CATALYST_PORT` | Port (default `443`) |
| `CATALYST_AUTH_HEADER` | Full `Authorization` value, e.g. `Basic <base64>`. Used as-is when set |
| `CATALYST_USERNAME` / `CATALYST_PASSWORD` | Used to build a Basic header when `CATALYST_AUTH_HEADER` is not set |
| `CATALYST_API_VERSION` | Release to assume, e.g. `3.1.6`. Empty or `auto` (default) reads it from the controller after login |
| `CATALYST_VERIFY_SSL` | `true` / `false` (default `false`) |
| `CATALYST_SUPPRESS_INSECURE_SSL_WARNING` | `true` / `false` (default `true`); hides urllib3 warnings when verification is off |
| `CATALYST_CONTROLLERS_FILE` | Optional path to a controllers file (see below) |

Notes:

- `.env` and `controllers.env` are read from the current directory (or next to the source files in a checkout). Both are gitignored. Never commit real credentials.
- A key in `.env` overrides the same variable in the process environment. Variables the file does not set still come from the environment, so CI can inject them.
- To build the header yourself: `echo -n 'username:password' | base64`, then `CATALYST_AUTH_HEADER="Basic <output>"`.

### Supported versions

The tools run unchanged against Catalyst Center **2.3.7.9, 2.3.7.11, 3.1.6 and 3.2.3**. After login the release is read once from the controller and the matching endpoints are used. Set `CATALYST_API_VERSION` (in `.env`, or per block in `controllers.env`) to pin it, for example when the release lookup is blocked. If the lookup fails and nothing is pinned, the tools behave as on 2.3.7.9 and print a warning.

A path that answers 404, 405, 410 or 501 is retried on its documented alternate, and the one that works is remembered for that controller. A release that is not in the list above still runs, with a warning, on the nearest documented behaviour.

Compatibility matrix, what was verified, and how to add a release or endpoint: [docs/api-compatibility.md](docs/api-compatibility.md).

### Several controllers

Copy `controllers.env.example` to `controllers.env`. A blank line separates blocks. Each block has `NAME`, `CATALYST_IP`, and either `CATALYST_AUTH_HEADER` or `CATALYST_USERNAME` plus `CATALYST_PASSWORD`. When this file exists it is the full list; the host in `.env` is not also used.

With one block, commands run as usual. With more than one, pass `--controller NAME` (repeatable) or `--all`; otherwise the tool exits before login and lists the names. When more than one location runs, output files are prefixed with the block's `NAME`. Each block may set its own `CATALYST_API_VERSION`, so locations on different releases can run in one command. A failed login is reported for that location and the rest still run. `update_buildings.py` takes a single `--controller NAME` and has no `--all`.

```bash
python check_cdp_isis.py --all -o report
python power_report.py --controller site_a --controller site_b
python update_buildings.py export --controller site_a
```

## Usage

### Menu

```bash
python menu.py        # or: cct-menu
```

Pick a tool by number, then **Run** (defaults), **View options**, or **Advanced**. Press Enter to keep the bracketed default. Advanced prints the equivalent command and asks `Run this?` before starting.

### Command runner

```bash
python run_commands.py "show version" "show inventory"
python run_commands.py -c "show ip interface brief" -o audit
python run_commands.py -f commands.txt
python run_commands.py --no-retry
python run_commands.py --resync-wait 20 --max-retries 2
```

Devices are processed in batches of 20. Failed devices are resynced and retried by default.

### CDP / ISIS check and redundancy audit

Both scope devices by hostname role markers (`--markers`, see `--help` for the defaults) and use the command runner with the same retry flags.

```bash
python check_cdp_isis.py -o isis_gaps
python check_redundancy.py -o redundancy_report
python check_redundancy.py --min-uplinks 2 --no-retry
```

### Power report

Runs the built-in PoE report and writes an `.xlsx`. The site defaults to `Global`; use `--site` for another.

```bash
python power_report.py
python power_report.py --site "Global/Area/Building" -o site_power
```

### Building address / GPS update

```bash
python update_buildings.py export -o buildings_current.csv
# edit the CSV (prefer site_id); see buildings.csv.example for the columns
python update_buildings.py apply -i buildings_corrected.csv            # dry run
python update_buildings.py apply -i buildings_corrected.csv --commit   # write
```

## Development

```bash
pip install -e ".[dev]"      # or: pip install -r requirements-dev.txt
pytest -q
python mock_test.py
```

Tests use HTTP mocks and need no controller, `.env` or `controllers.env`. Version tests simulate each supported release's path set; they do not replace a run against a live controller.

## Safety

- `update_buildings.py` writes nothing unless `--commit` is passed.
- `run_commands.py`, `check_cdp_isis.py` and `check_redundancy.py` use read-only CLI through the command runner; resync affects inventory only.
- Scripts can touch many devices. Confirm scope before a live run, and prefer dry runs and mocks first.
- Keep credentials in `.env` / `controllers.env` only. Exports and reports may contain inventory data and are gitignored by default; do not commit them.

## License

GNU General Public License v3.0. See [LICENSE](LICENSE).
