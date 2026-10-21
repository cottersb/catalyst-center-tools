# Catalyst Center Tools — Project Instructions

## Project overview

Python utilities that call **Cisco Catalyst Center / DNA Center** APIs (auth token, device inventory, CLI read-request, task polling, file download). Config is read in `config.py` from the **process environment**, with an optional local **`.env`** file loaded by a **stdlib-only** helper. Prefer **minimal dependencies** and **local/mock testing** over live API calls unless the user explicitly wants a live run.

## Layout

| Path | Role |
|------|------|
| `config.py` | Env-based URLs, SSL verify, auth header; stdlib `.env` loader |
| `auth.py` / `get_token.py` | Token acquisition |
| `devices.py` | Paginated device UUID listing (`limit` max 500, offset 1-based) |
| `device_power.py` | Built-in PoE report (CSV), Power Remaining, inventory model, PSU equipment and PID |
| `power_report.py` | Excel export of that report (site defaults to Global; `--site` overrides) |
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
| `.env` | Local secrets only — **gitignored, never commit** |

## Environment and secrets

- Config keys: `CATALYST_IP`, `CATALYST_PORT`, `CATALYST_AUTH_HEADER`, `CATALYST_VERIFY_SSL`, `CATALYST_SUPPRESS_INSECURE_SSL_WARNING`.
- Local workflow: copy `.env.example` → `.env`, fill real values. The in-repo loader in `config.py` reads `.env` if present.
- **Do not use `python-dotenv` or any third-party `.env` package.** Keep the stdlib loader only so installs stay dependency-light.
- A key in `.env` **replaces** the same variable in the process environment, so a saved controller IP is the one the next run uses. Keys the file does not set still come from the environment, so CI can inject secrets without a file.
- Never hardcode IPs, credentials, or tokens in source.
- Never commit `.env`, `.env.local`, tokens, or real `CATALYST_AUTH_HEADER` values. `.gitignore` already excludes `.env` / `.env.local`.
- Default SSL verify may be off for lab use; do not silently flip `CATALYST_VERIFY_SSL` without discussing production impact.
- `CATALYST_SUPPRESS_INSECURE_SSL_WARNING` defaults to true so unverified HTTPS does not print `InsecureRequestWarning` on every request. Do not flip that default back to false. Callers who want the warnings set the variable to false.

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

## Safety / ops

- Live scripts can touch many devices; when changing `run_commands` defaults or discovery, confirm scope with the user.
- Do not expand CLI command lists or target sets without explicit request.
- Treat this as network automation against production-capable controllers: favor dry-run/mock paths in examples.

## Runtime archive

After any update to runtime files, rebuild `catalyst-center-tools.tar.gz` in the project root before finishing. `*.tar.gz` is gitignored. Include only:

`auth.py`, `config.py`, `devices.py`, `device_power.py`, `get_token.py`, `task_status.py`, `sites.py`, `run_commands.py`, `check_cdp_isis.py`, `check_redundancy.py`, `update_buildings.py`, `power_report.py`, `requirements.txt`, `README.md`, `LICENSE`, `buildings.csv.example`, `.env.example`.

Prefix paths with `catalyst-center-tools/`. Leave out `tests/`, `mock_test.py`, `AGENTS.md`, caches, `.env`, and the tarball itself. `.env.example` is placeholders only. Do not pack a real `CATALYST_AUTH_HEADER`.

## Out of scope for agents by default

- Committing secrets or force-adding `.env`
- Re-introducing `python-dotenv` or other `.env` loaders from PyPI
- Broad refactors into packages/frameworks without a request
- Generating exploit tooling or unsafe payload generation against controllers
