# Catalyst Center Tools — Project Instructions

## Project overview

Python utilities that call **Cisco Catalyst Center / DNA Center** APIs (auth token, device inventory, CLI read-request, task polling, file download). Config is read in `config.py` from the **process environment**, with an optional local **`.env`** file loaded by a **stdlib-only** helper. Prefer **minimal dependencies** and **local/mock testing** over live API calls unless the user explicitly wants a live run.

## Layout

| Path | Role |
|------|------|
| `config.py` | Env-based URLs, SSL verify, auth header; stdlib `.env` loader; optional `controllers.env` |
| `auth.py` / `get_token.py` | Token acquisition |
| `devices.py` | Paginated device UUID listing (`limit` max 500, offset 1-based) |
| `device_power.py` | Built-in PoE report (CSV), Power Remaining, inventory model, PSU equipment and PID |
| `power_report.py` | Excel export of that report (site defaults to Global; `--site` overrides) |
| `menu.py` | Numbered stdlib prompt: Run, View options, or Advanced. Calls each tool's `main(argv)`. Direct CLIs stay as they are |
| `run_commands.py` | Command-runner: batch submit, collect results, optional resync+retry; CLI export |
| `task_status.py` | Task poll + result file download |
| `sites.py` | Get/update site hierarchy (buildings) via Intent API 2.3.7.9 |
| `update_buildings.py` | Mass-update building address/GPS from CSV (dry-run default) |
| `check_cdp_isis.py` | Command-runner audit: CDP peers among -EN-/-IN-/-CP-/-BN-/-DS-/-DP-/-DH- switches must also have ISIS |
| `check_redundancy.py` | Role-aware uplink redundancy from CDP (EN/IN/CP/BN/DS; peer roles include DP/FR) |
| `buildings.csv.example` | CSV column template for building corrections |
| `mock_test.py` | Local monkeypatch script (no real HTTP) |
| `tests/` | pytest suite with request mocks in `conftest.py` |
| `.env.example` | Committed template of variable names (placeholders only) |
| `controllers.env.example` | Committed template for one block per location (placeholders only) |
| `.env` / `controllers.env` | Local secrets only — **gitignored, never commit** |

## Environment and secrets

- Config keys: `CATALYST_IP`, `CATALYST_PORT`, `CATALYST_AUTH_HEADER`, `CATALYST_USERNAME`, `CATALYST_PASSWORD`, `CATALYST_VERIFY_SSL`, `CATALYST_SUPPRESS_INSECURE_SSL_WARNING`. `CATALYST_CONTROLLERS_FILE` may point at a controllers file.
- One controller: copy `.env.example` → `.env`. Several locations: copy `controllers.env.example` → `controllers.env` (one block per site). When `controllers.env` exists it is the full list; the `.env` host is not also used. Read-only tools take `--controller NAME` or `--all`. With more than one location and neither flag, they exit before login. `update_buildings.py` takes a single `--controller` and does not fan out.
- Username and password are encoded in memory as a Basic header. When `CATALYST_AUTH_HEADER` is also set, that header is used.
- Local workflow: the in-repo loader in `config.py` reads `.env` if present.
- **Do not use `python-dotenv` or any third-party `.env` package.** Keep the stdlib loader only so installs stay dependency-light.
- A key in `.env` **replaces** the same variable in the process environment, so a saved controller IP is the one the next run uses. Keys the file does not set still come from the environment, so CI can inject secrets without a file.
- Never hardcode IPs, credentials, or tokens in source.
- Never commit `.env`, `controllers.env`, `.env.local`, tokens, passwords, or real `CATALYST_AUTH_HEADER` values. `.gitignore` already excludes `.env` / `.env.local` / `controllers.env`.
- Default SSL verify may be off for lab use; do not silently flip `CATALYST_VERIFY_SSL` without discussing production impact.
- `CATALYST_SUPPRESS_INSECURE_SSL_WARNING` defaults to true so unverified HTTPS does not print `InsecureRequestWarning` on every request. Do not flip that default back to false. Callers who want the warnings set the variable to false. The flag stays process-global and still comes from `.env` or the environment when `controllers.env` is in use.

## Multiple controllers

- `controllers.env` is the login list when that file exists. `.env` is still loaded into the process environment. Its `CATALYST_IP` and credentials are not an extra location, and they do not override a block in `controllers.env`. If `controllers.env` is absent, one controller comes from `.env` as before.
- A blank line separates locations. Each block uses the same `KEY=VALUE` rules as `.env`. Parsing builds controller objects and does not write those keys into `os.environ`.
- Each block needs `CATALYST_IP` and either `CATALYST_AUTH_HEADER` or both `CATALYST_USERNAME` and `CATALYST_PASSWORD`. `NAME` is required when there is more than one block. One block may omit `NAME` and use the host. `CATALYST_PORT` defaults to 443. `CATALYST_VERIFY_SSL` defaults to false on each block.
- One configured controller runs with no extra flag. Several require `--controller NAME` (repeatable) or `--all`. Passing both runs only the named subset. Do not make `--all` the default.
- Read-only tools that accept both flags: `get_token.py`, `run_commands.py`, `check_cdp_isis.py`, `check_redundancy.py`, `power_report.py`.
- `menu.py` is the numbered prompt for `run_commands.py`, `check_cdp_isis.py`, `check_redundancy.py`, `power_report.py`, `update_buildings.py`, and `get_token.py`. `mock_test.py` is not listed. It calls that module's `main(argv)` and does not change the direct CLI. Quit is the last number on the first screen. Back is the last number on later screens, including checklists (enter that number alone). Do not add letter shortcuts such as `b` or `q`. Run uses today's CLI defaults. View options prints the parameters and does not run. Advanced asks for each setting, prints the equivalent command, and starts only after `Run this?`. Known values are a numbered list. Conflicting settings are one choice. Free values are a text line. Enter keeps the bracketed default.
- `menu.py` reads `NAME` from `controllers.env`. With several locations it asks for All locations or a numbered checklist of those names. It does not default to `--all`. One configured controller skips the prompt.
- `update_buildings.py` accepts one `--controller NAME` and has no `--all`. Do not fan it out across locations. The menu asks for one `NAME` and does not offer every location. Run exports `buildings_current.csv`. Apply is only under Advanced, stays a dry-run unless Commit is checked, and Commit asks once more before writing.
- A failed login is reported for that location and the loop continues. The process exit code is the worst result: any code other than 0 or 2, then findings code 2, then 0. `check_redundancy.py` still returns 1 when a device is below the uplink minimum.
- Output files keep today's names when one location is selected (`cdp_isis_gaps_<timestamp>`, `redundancy_<timestamp>`, `switch_power_<timestamp>`, `dnac_inventory_<timestamp>`), including when the user passed `-o`. When more than one location is selected, prefix the file name with `NAME` (`austin_cdp_isis_gaps_<timestamp>.csv`). The prefix is the location name, not the IP.
- HTTP helpers take an optional `controller` and use `config.active` when it is omitted. They read URLs from that object at call time. Do not rebind `from config import devices_url` between locations; those names are fixed at import.
- `tests/conftest.py` and `mock_test.py` set `CATALYST_CONTROLLERS_FILE` to a path that is not a file, so a developer's real `controllers.env` is not read. Controller tests pass a temp file. Do not point tests at a real `controllers.env` or `.env`.

## Dependencies (minimal)

- Runtime: `requests` (+ Python stdlib). `openpyxl` is required for `power_report.py` and optional for other Excel exports.
- Dev/test: `pytest`.
- **Forbidden unless explicitly requested and justified:** `python-dotenv`, heavy frameworks, or packages that are hard to install in constrained environments.
- Prefer stdlib before adding any new dependency.

## Coding conventions

- Keep modules small and focused; match existing style (docstrings, `requests`, simple functions).
- Prefer lowercase module-level names where the project already does (e.g. `max_limit`).
- Use `X-Auth-Token` for authenticated API calls after token fetch; use `Authorization` only for the token endpoint.
- Preserve Catalyst Center pagination semantics: **offset is 1-based**, page size capped at **500**.
- Preserve command execution **batch size of 20** device UUIDs unless changing it intentionally and updating tests.
- Raise clear exceptions on HTTP/API failures; keep user-facing `print` noise minimal for library-style functions.

## Testing

- Install: `pip install -r requirements.txt`
- Run: `pytest -q` from project root
- Prefer extending `tests/conftest.py` fixtures (`make_mock_requests`, `make_mock_task_requests`) over live network tests.
- For a full local dry-run without pytest: `python mock_test.py`
- Do not require a live Catalyst Center instance or a real `.env` for unit tests.
- `tests/test_menu.py` drives `menu.py` with a scripted prompt and a fake `main`. It must not read a real `.env` or `controllers.env`.

## Safety / ops

- Live scripts can touch many devices; when changing `run_commands` defaults or discovery, confirm scope with the user.
- Do not expand CLI command lists or target sets without explicit request.
- Treat this as network automation against production-capable controllers: favor dry-run/mock paths in examples.

## Runtime archive

After any update to runtime files, rebuild `catalyst-center-tools.tar.gz` in the project root before finishing. `*.tar.gz` is gitignored. Include only:

`auth.py`, `config.py`, `devices.py`, `device_power.py`, `get_token.py`, `task_status.py`, `sites.py`, `run_commands.py`, `check_cdp_isis.py`, `check_redundancy.py`, `update_buildings.py`, `power_report.py`, `menu.py`, `requirements.txt`, `README.md`, `LICENSE`, `buildings.csv.example`, `.env.example`, `controllers.env.example`.

Prefix paths with `catalyst-center-tools/`. Leave out `tests/`, `mock_test.py`, `AGENTS.md`, caches, `.env`, `controllers.env`, and the tarball itself. `.env.example` and `controllers.env.example` are placeholders only. Do not pack a real `CATALYST_AUTH_HEADER`, username, or password.

## Out of scope for agents by default

- Committing secrets or force-adding `.env` or `controllers.env`
- Re-introducing `python-dotenv` or other `.env` loaders from PyPI
- Broad refactors into packages/frameworks without a request
- Generating exploit tooling or unsafe payload generation against controllers
