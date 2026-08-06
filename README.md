# Catalyst Center Tools

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)

Python utilities for **Cisco Catalyst Center / DNA Center** (Intent API **2.3.7.x** style).

No Catalyst Center SDK and no `python-dotenv` — runtime is **`requests`** plus the standard library (optional **`openpyxl`** for Excel export). Minimal dependencies; unit tests and `mock_test.py` run fully locally without a live controller.

## Features

| Script | Purpose |
|--------|---------|
| `run_commands.py` | Run read-only CLI commands on all devices (batches of 20); collect results; optional resync+retry; export Excel/CSV |
| `check_cdp_isis.py` | On hostnames with `-EN-`/`-IN-`/`-CP-`/`-BN-`/`-DS-`/`-DP-`/`-DH-`, flag CDP peers that lack matching ISIS |
| `check_redundancy.py` | Role-aware uplink redundancy from CDP (EN/IN/CP/BN/DS; min 2 uplinks by default) |
| `update_buildings.py` | Mass-update building address / GPS from CSV (dry-run by default) |
| `get_token.py` | Quick auth token check |
| `mock_test.py` | Local dry-run of command-runner pipeline (monkeypatched HTTP) |

Supporting modules: `auth.py`, `config.py`, `devices.py`, `task_status.py`, `sites.py`.

## Requirements

- Python 3.10+ recommended (developed with 3.12/3.14)
- Network access to your Catalyst Center API (or mocks for tests)

```text
pytest
requests
openpyxl
```

## Setup

```bash
git clone https://github.com/cottersb/catalyst-center-tools.git
cd catalyst-center-tools

python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# Edit .env with host + CATALYST_AUTH_HEADER (Basic base64 of user:pass)
```

### Environment variables

| Variable | Description |
|----------|-------------|
| `CATALYST_IP` | Controller hostname or IP |
| `CATALYST_PORT` | Port (default `443`) |
| `CATALYST_AUTH_HEADER` | Full `Authorization` value, e.g. `Basic <base64>` |
| `CATALYST_VERIFY_SSL` | `true` / `false` (lab often `false`) |

- **`.env` is gitignored** — never commit real credentials.
- Process environment overrides `.env` (stdlib loader in `config.py`).
- CI and container installs can inject the same vars without a file.

Create the Basic header:

```bash
echo -n 'username:password' | base64
# then: CATALYST_AUTH_HEADER="Basic <that-output>"
```

## Usage

### Command runner

```bash
python run_commands.py "show version" "show inventory"
python run_commands.py -c "show ip interface brief" -o site_audit
python run_commands.py -f commands.txt
# resync + retry failed devices is on by default (shared with check_cdp_isis)
python run_commands.py --no-retry
python run_commands.py --resync-wait 20 --max-retries 2
```

### CDP vs ISIS audit

```bash
python check_cdp_isis.py -o isis_gaps
# resync + retry failed devices is on by default (same flags as run_commands)
python check_cdp_isis.py --no-retry
python check_cdp_isis.py --resync-wait 20 --max-retries 2
```

### Uplink redundancy audit

Role-aware counts from CDP (markers always match dashed forms like `-EN-`):

| Local role | Counts as **uplink** | Counts as **interconnect** |
|------------|----------------------|----------------------------|
| EN | EN (daisy-chain), IN, DP | — |
| IN | BN | IN |
| BN | FR | BN |
| DS | IN, BN | — |
| CP | BN, IN | — |

```bash
python check_redundancy.py -o fabric_redundancy
python check_redundancy.py --min-uplinks 2 --no-retry
```

### Building address / GPS mass update

```bash
python update_buildings.py export -o buildings_current.csv
# edit CSV (prefer site_id), then:
python update_buildings.py apply -i buildings_corrected.csv          # dry-run
python update_buildings.py apply -i buildings_corrected.csv --commit # write
```

## Tests

Unit tests use HTTP mocks — **no live controller or `.env` required**:

```bash
source .venv/bin/activate
pytest -q
```

Local pipeline smoke test:

```bash
python mock_test.py
```

## Safety

- Prefer dry-run / mocks before production runs.
- `update_buildings.py` does **not** write unless you pass `--commit`.
- `run_commands.py` / `check_cdp_isis.py` use **read-only** CLI (`command runner`); resync is inventory-only.
- Live scripts can touch many devices — confirm scope before running.

## Project layout

```text
auth.py / config.py / devices.py / task_status.py / sites.py
run_commands.py
check_cdp_isis.py
check_redundancy.py
update_buildings.py
get_token.py / mock_test.py
buildings.csv.example / .env.example
tests/
AGENTS.md          # conventions for AI/agent tooling (optional for humans)
```

## License

This project is licensed under the **GNU General Public License v3.0** — see [LICENSE](LICENSE).

You may use, modify, and share it freely; distributed modifications must remain open source under GPL-3.0.
