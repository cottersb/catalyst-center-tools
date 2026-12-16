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
| `power_report.py` | Built-in PoE report to Excel, plus switch model and PSU columns |
| `get_token.py` | Quick auth token check |
| `menu.py` | Prompt to run a tool, view its options, or set them and run |
| `mock_test.py` | Local dry-run of command-runner pipeline (monkeypatched HTTP) |

Supporting modules: `auth.py`, `config.py`, `devices.py`, `device_power.py`, `task_status.py`, `sites.py`.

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
| `CATALYST_AUTH_HEADER` | Full `Authorization` value, e.g. `Basic <base64>`. Used as-is when set |
| `CATALYST_USERNAME` / `CATALYST_PASSWORD` | Used to build a Basic header when `CATALYST_AUTH_HEADER` is not set |
| `CATALYST_VERIFY_SSL` | `true` / `false` (default `false`; use `false` when connecting by IP with a cert issued for an FQDN) |
| `CATALYST_SUPPRESS_INSECURE_SSL_WARNING` | `true` / `false` (default `true`; silences urllib3 “Unverified HTTPS request” warnings when verify is off. Set `false` to show them) |

- **`.env` and `controllers.env` are gitignored** — never commit real credentials.
- A key in `.env` overrides the process environment (stdlib loader in `config.py`). A single-controller run prints `Catalyst Center: <ip>`.
- CI and container installs can inject the same vars without a file. A variable is taken from the environment only when `.env` does not set it.

### Several Catalyst Centers

Copy `controllers.env.example` to `controllers.env`. A blank line separates locations. Each block has `NAME`, `CATALYST_IP`, and either `CATALYST_AUTH_HEADER` or `CATALYST_USERNAME` plus `CATALYST_PASSWORD`. When that file exists it is the full list; the host in `.env` is not also used.

With one location, commands and output names stay the same. With more than one, pass `--controller NAME` (repeatable) or `--all`. If you pass neither, the tool exits before login and prints the location names. A run that selects more than one location prefixes each output file with that block's `NAME` (`austin_cdp_isis_gaps_<timestamp>.csv`), not the IP address. A failed login is reported for that location and the rest still run.

`update_buildings.py` does not accept `--all`. Pass one `--controller NAME` when more than one location is configured.

```bash
python check_cdp_isis.py --all -o isis_gaps
python power_report.py --controller austin --controller dallas
python update_buildings.py export --controller austin
```

Create the Basic header:

```bash
echo -n 'username:password' | base64
# then: CATALYST_AUTH_HEADER="Basic <that-output>"
```

## Usage

### Menu

```bash
python menu.py
```

Pick a tool by number, then **Run** (today's defaults), **View options**, or **Advanced**. Quit is the last number on the first screen. Back is the last number on every screen after that. A checklist takes comma-separated numbers, and Back on that screen is the last number entered by itself. Press Enter to keep the default shown in brackets.

Advanced asks for each setting. Known values are a numbered list. Settings that conflict are a single choice. Anything you have to type is a text line. `Run this?` and the buildings Commit question are the only yes/no prompts.

When `controllers.env` has more than one location, the menu prints each block's `NAME`. Choose **All locations**, or enter the numbers of the names to run. One configured controller skips that prompt. Buildings asks for a single `NAME` and does not offer every location.

Apply for buildings stays a dry-run unless Commit is checked. Commit asks once more before anything is written.

Each script still runs on its own, for example `python power_report.py --site "Global/Area/Building"`.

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
| EN | EN (daisy-chain), IN, DP, DS | — |
| IN | BN | IN |
| BN | FR | BN |
| DS | IN, BN | — |
| CP | BN, IN | — |

```bash
python check_redundancy.py -o fabric_redundancy
python check_redundancy.py --min-uplinks 2 --no-retry
```

### Switch model, PSU, and PoE

Runs the built-in Network Devices / PoE report, waits for it to finish, and writes Excel. The report location defaults to **Global**; pass `--site` to use another site. **Power Remaining** (budget minus consumed) is inserted after **Power Usage(%)**. Model is inventory `platformId`, joined on management IP, then hostname. A stack is `2 x C9300-48P` with one line per model. PSUs come from the equipment API. `psu_slots` counts every bay, including `notPresent`. `psu_count` counts installed supplies only. `psu_pid` is `2 x PWR-C1-715WAC`, one PID per line, installed supplies only. `psus` is `name|pid|serial|state`, one bay per line, ordered by switch number then supply slot (Switch 1 before Switch 2, slot A before B). Power Remaining is power budget minus power consumed. When the consumed column is absent, it is the budget times the unused Power Usage(%) percent.

```bash
python power_report.py
python power_report.py --site "Global/Area/Building"
python power_report.py -o site_power
```

Writes `.xlsx` only (`openpyxl` required). Columns whose values are numbers only are stored as numbers, so Excel sorts 1000 after 99. Inventory and switch PSU reads run while the report generates. A device with no PowerSupply equipment keeps its row and sets `psu_error`. The created report is deleted after a successful download. A failed download leaves the report in place.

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
- `power_report.py` creates a downloadable PoE report (Global unless `--site` is set), reads inventory and power-supply equipment, and writes Excel. It does not run CLI or resync.
- Live scripts can touch many devices — confirm scope before running.

## Project layout

```text
auth.py / config.py / devices.py / device_power.py / task_status.py / sites.py
menu.py
run_commands.py
check_cdp_isis.py
check_redundancy.py
power_report.py
update_buildings.py
get_token.py / mock_test.py
buildings.csv.example / .env.example / controllers.env.example
tests/
AGENTS.md          # conventions for AI/agent tooling (optional for humans)
```

## License

This project is licensed under the **GNU General Public License v3.0** — see [LICENSE](LICENSE).

You may use, modify, and share it freely; distributed modifications must remain open source under GPL-3.0.
