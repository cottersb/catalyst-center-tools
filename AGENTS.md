# Project instructions

Maintain opsec; do not document environment or organizational details.

## Conventions

- Python CLI utilities for the Cisco Catalyst Center Intent API. Runtime deps: `requests`, `openpyxl`. Prefer the standard library otherwise; do not add `python-dotenv` (config uses a small stdlib `.env` loader in `config.py`).
- The tools are copied to machines where nothing can be installed and run as plain `python <script>.py` from the folder. Keep to Python 3.8 syntax and stdlib, add no third-party package beyond `requests` and `openpyxl`, and never rely on pip metadata, package data or the `cct-*` entry points. New modules go in `pyproject.toml` `py-modules`; `tests/test_plain_python_layout.py` checks this.
- Any new variable read from `.env`, `controllers.env` or the environment goes in the README "Variable reference" table and in `.env.example` / `controllers.env.example`; `tests/test_config_docs.py` fails otherwise.
- Never hardcode hosts, credentials or tokens. Never commit `.env`, `controllers.env` or generated output. Examples use placeholders only.
- Keep modules small; match existing style. Use `X-Auth-Token` for API calls after the token fetch.
- Catalyst Center pagination: offset is 1-based, page size capped at 500. Command-runner batch size is 20.
- API paths and version differences live in `catalyst_endpoints.py` (registry), `catalyst_versions.py` (detection) and `catalyst_shapes.py` (body adapters). Add endpoints there, not as URL strings in tools. Supported releases and the compatibility matrix are in `docs/api-compatibility.md`; keep that doc technical.
- Tests live in `tests/` and use HTTP mocks (`tests/conftest.py`). They must not need a live controller or a real `.env` / `controllers.env`. Run `pytest -q`.
- Reuse the shared helpers before adding another copy: `auth.login` / `auth.auth_headers`, `catalyst_endpoints.paginate`, `config.run_for_controllers` / `config.output_base`, `excel_util`, `csv_util`, `run_commands.add_runner_arguments`, and for audits `audit_engine.read` / `open_client` and `audit_cli.pacing`. Test doubles for the audits live in `tests/audit_helpers.py`.
- Exit status is `0` for a completed run (findings are results, not errors), `1` could not run. Exit codes are only about producing the report; never add an option that turns findings into a non-zero status.
- Template content is normalized in one place (`audit_template_content.normalize_body` -> `IgnoreRules.apply_body`): site code, then secret values (`audit_template_mask.mask_secrets`, presence token `<secret configured>`), then ACL entries (`reduce_acls`, header plus `<ACL entries present>`/`<ACL empty>`, trailing dates on named ACL names via `strip_trailing_acl_date`), then IP addresses and extra patterns. Add built-in secret or ACL patterns in `audit_template_mask.py` with a test in `tests/test_template_presence.py`; never let a secret value reach a diff, the report or the console (the diff redactor `redact_line` is only a safety net for when `secrets` is off). Settings-audit secrets are presence-only in `catalyst_shapes.clean_value`.
- Template audit renames: `audit_template_engine._pair_renames` only pairs templates left unmatched (identical normalized body = high confidence, similar names once every site code of the run and a trailing date/version suffix are removed = medium), one to one, and never merges them: they stay counted as missing and extra. Keep the pairing deterministic and conservative; `--pair-renames` is the only way their content is compared.
- Write operations (`update_buildings.py`) stay dry-run unless `--commit` is passed. Do not expand command lists or target sets without an explicit request.
- When adding or changing a CLI script or its options, update `menu.py` (and `tests/test_menu.py`) to match. Library modules that are not entry points should print a pointer to the right command when run directly.
