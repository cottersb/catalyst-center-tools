# Project instructions

Maintain opsec; do not document environment or organizational details.

## Conventions

- Python CLI utilities for the Cisco Catalyst Center Intent API. Runtime deps: `requests`, `openpyxl`. Prefer the standard library otherwise; do not add `python-dotenv` (config uses a small stdlib `.env` loader in `config.py`).
- Never hardcode hosts, credentials or tokens. Never commit `.env`, `controllers.env` or generated output. Examples use placeholders only.
- Keep modules small; match existing style. Use `X-Auth-Token` for API calls after the token fetch.
- Catalyst Center pagination: offset is 1-based, page size capped at 500. Command-runner batch size is 20.
- Tests live in `tests/` and use HTTP mocks (`tests/conftest.py`). They must not need a live controller or a real `.env` / `controllers.env`. Run `pytest -q`.
- Write operations (`update_buildings.py`) stay dry-run unless `--commit` is passed. Do not expand command lists or target sets without an explicit request.
