# Catalyst Center Tools

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)

Command-line utilities for the Cisco Catalyst Center (DNA Center) Intent API. Supported releases: **2.3.7.9 and above** (path-checked milestones 2.3.7.9, 3.1.6, 3.2.3; see [Supported versions](#supported-versions)).

Runtime dependencies are `requests` and `openpyxl`, plus the standard library. Unit tests and `mock_test.py` run locally without a controller.

## Tools

| Script | Optional command (after `pip install -e .`) | Purpose |
|---------|--------|---------|
| `menu.py` | `cct-menu` | Numbered prompt to run a tool, view its options, or set them and run (`b` back, `q` quit) |
| `run_commands.py` | `cct-run-commands` | Run read-only CLI commands on devices through the command runner; optional resync + retry; export Excel/CSV |
| `check_cdp_isis.py` | `cct-check-cdp-isis` | Flag CDP adjacencies between in-scope devices that lack a matching ISIS neighbor |
| `check_redundancy.py` | `cct-check-redundancy` | Role-aware uplink redundancy audit from CDP |
| `power_report.py` | `cct-power-report` | PoE report with switch model and PSU columns, written to Excel |
| `update_buildings.py` | `cct-update-buildings` | Export or mass-update building address / GPS from CSV (dry-run by default) |
| `settings_audit.py` | `cct-settings-audit` | Compare the Global-level settings of separate controllers with a baseline controller (settings must be set, or match for fixed values); optional `--templates` adds a CLI template audit; Excel report |
| `site_audit.py` | `cct-site-audit` | The same checks across the sites of one controller against a baseline site; Excel report |
| `cleanup_reports.py` | `cct-cleanup-reports` | List or delete locally generated report files older than a retention window (keeps one copy per family) |
| `get_token.py` | `cct-get-token` | Check that authentication works |
| `mock_test.py` | | Local dry run of the command-runner pipeline with mocked HTTP |

Supporting modules: `audit_rules.py`, `audit_engine.py`, `audit_compare.py`, `audit_report.py`, `audit_cli.py`, `audit_console.py`, `audit_template_rules.py`, `audit_template_content.py`, `audit_template_mask.py`, `audit_template_engine.py`, `audit_template_report.py` (libraries of the audits; run `cct-settings-audit` or `cct-site-audit`, not these files), `auth.py`, `config.py`, `devices.py`, `device_power.py`, `task_status.py`, `sites.py`, the output helpers `excel_util.py` and `csv_util.py`, and the version layer `catalyst_versions.py`, `catalyst_endpoints.py`, `catalyst_shapes.py`.

**Exit status.** The check and audit tools (`settings_audit.py` with or without `--templates`, `site_audit.py`, `check_redundancy.py`, `check_cdp_isis.py`) treat findings as results, not errors: a run that completes exits `0` whether or not it reports findings, and the console says so, for example `Audit complete: 3 findings reported (see the Failures sheet of the report). Exit status 0.` Read errors for some controllers or settings (`ERROR` cells) are counted and reported the same way and do not change the status. Exit `1` means the run could not run: a usage, login or configuration error, or no controller could be read at all (no usable report). Exit codes describe producing the report, never its contents. The other tools exit `0` on success and `1` on failure; `update_buildings.py` also exits `2` when a write run had failed or unmatched rows (a partial failure, not a finding).

## Install

Nothing needs installing beyond the two Python packages. Copy or extract the folder, make sure Python 3.8 or newer has `requests` and `openpyxl` (and their own dependencies), and run the scripts from that folder:

```bash
python menu.py
python settings_audit.py --help
python site_audit.py --help
```

Tested on Python 3.8, 3.9 and 3.14. There is no build step, no package data and no dependency on the `cct-*` commands; every module sits next to the scripts and is found because the script's folder is on the import path. The release archive built by `scripts/build_tarball.sh` contains everything the scripts import.

If you can install packages, a virtual environment is the easy way to get the two dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Optional: `pip install -e .` additionally installs the `cct-*` commands listed in the table above, so the tools can be run from any directory. Everything in this README works the same with `python <script>.py`; where the text names a `cct-*` command it means the script in the same table row.

## Configure

There are two places to configure controllers:

- **`.env`** - one controller, set by plain `CATALYST_*` variables. Used when there is no `controllers.env`.
- **`controllers.env`** - one block per controller, separated by blank lines (see [Several controllers](#several-controllers)). When this file exists it is the full list and the connection settings in `.env` are not used.

Copy the templates and fill in your own values. Use placeholders only in anything you share.

```bash
cp .env.example .env                       # one controller
cp controllers.env.example controllers.env   # several controllers
```

```dotenv
CATALYST_IP="catalyst.example.com"
CATALYST_PORT=443
CATALYST_USERNAME=your-username
CATALYST_PASSWORD=your-password
CATALYST_VERIFY_SSL=true
```

### Variable reference

Every variable the code reads. "Where" says which file it can go in: `.env` (or the process environment), a `controllers.env` block, or both. Values in the examples are placeholders.

| Variable | Where | Required | Default | Example | Used by | Notes |
|----------|-------|----------|---------|---------|---------|-------|
| `NAME` | `controllers.env` | Required when the file has more than one block; optional with one | The block's `CATALYST_IP` | `ABCD` | Every tool (`--controller NAME`, output-file prefix); the template audit | The label for the controller. For the CLI template audit (`settings_audit.py --templates`) it is also the controller's 4-letter site code. Must be unique and cannot contain `/` or `\`. Not read from `.env`: a controller from `.env` is named after its `CATALYST_IP` |
| `CATALYST_IP` | both | Required | none | `catalyst.example.com` | Every tool | Controller hostname or IP address, without `https://` |
| `CATALYST_PORT` | both | Optional | `443` | `443` | Every tool | HTTPS port. Blank means the default; a value that is not a whole number is an error |
| `CATALYST_AUTH_HEADER` | both | Required unless `CATALYST_USERNAME` and `CATALYST_PASSWORD` are set | none | `Basic <base64-username:password>` | Every tool | Full `Authorization` value, used as-is. Wins over username and password when both are set. Build it with `echo -n 'username:password' \| base64` |
| `CATALYST_USERNAME` | both | Required with `CATALYST_PASSWORD` when no auth header is set | none | `your-username` | Every tool | Used to build a Basic header. Setting only one of username and password is an error that names the missing one (never the value) |
| `CATALYST_PASSWORD` | both | Required with `CATALYST_USERNAME` when no auth header is set | none | `your-password` | Every tool | See `CATALYST_USERNAME`. Keep it out of anything you share |
| `CATALYST_VERIFY_SSL` | both | Optional | `false` | `true` | Every tool | `true`, `1` or `yes` (any case) verifies the certificate; anything else, or blank, does not. Per block in `controllers.env` |
| `CATALYST_API_VERSION` | both | Optional | `auto` | `3.1.6` | Every tool | The release to assume. Blank or `auto` reads it from the controller after login. Otherwise a full release number at or above 2.3.7.9 such as `2.3.7.9`, `2.3.7.11`, `3.1.6` or `3.2.3` (a leading `v` is accepted); anything else is an error. Pin it when the release lookup is blocked. Per block, so controllers on different releases can run in one command |
| `TEMPLATE_PROJECT` | both | Optional | none | `Example Project` | `settings_audit.py --templates` / `--templates-only`; the menu's Controller audit | The Template Programmer project the template audit reads for that controller. `--project` and the audit config file override it. A controller with no project from any of the three stops the template audit before any request. Ignored by every other tool |
| `CATALYST_CONTROLLERS_FILE` | `.env` or environment only | Optional | `./controllers.env`, else `controllers.env` next to the source files | `/path/to/controllers.env` | Every tool | Path to the controllers file. Only used when it names an existing file; otherwise the `.env` controller is used. Not read from inside `controllers.env` |
| `CATALYST_SUPPRESS_INSECURE_SSL_WARNING` | `.env` or environment only | Optional | `true` | `false` | Every tool | When certificate verification is off, hides the urllib3 "Unverified HTTPS request" warning on every call. Process-wide; set `false` to see the warnings again. Not read from `controllers.env` |
| `CLEAN_REPORTS_ALWAYS` | `.env` or environment only | Optional | unset (ask) | `1` | `menu.py` | When `1`, `true` or `yes`, the menu cleans old local report files at start without asking. The menu writes `CLEAN_REPORTS_ALWAYS=1` only when you answer `a` (always) at the start prompt; clear it from Clean old reports (does not write `=0`). Still loaded from `.env` when `controllers.env` supplies controller credentials. Not read from `controllers.env` |

Precedence and file handling:

- `.env` and `controllers.env` are read from the current directory, or next to the source files in a checkout. Both are gitignored. Never commit real credentials.
- A key in `.env` replaces the same variable in the process environment. Variables the file does not set still come from the environment, so CI can inject them.
- When `controllers.env` exists, each block is complete on its own: connection variables are taken from the block only, never merged from `.env` or the environment. Menu preferences such as `CLEAN_REPORTS_ALWAYS` still come from `.env` (or the process environment). Keys the code does not know are ignored.
- Lines can be `KEY=value` or `export KEY=value`; `#` starts a comment line; matching single or double quotes around a value are removed. There is no variable expansion and no multi-line value.

### Supported versions

The tools support Catalyst Center **2.3.7.9 and above**. Identical API paths are registered once with that minimum version rather than copied per patch; only real differences (for example task/file preference at 3.0, or `locationServerSettings` from 3.2) keep a separate range. Path-checked milestones are 2.3.7.9, 3.1.6 and 3.2.3. After login the release is read once from the controller and the matching endpoints are used. Set `CATALYST_API_VERSION` (in `.env`, or per block in `controllers.env`) to pin it, for example when the release lookup is blocked. If the lookup fails and nothing is pinned, the tools behave as on 2.3.7.9 and print a warning.

A path that answers 404, 405, 410 or 501 is retried on its documented alternate, and the one that works is remembered for that controller. A release below 2.3.7.9 still runs with a warning; endpoints that declare the minimum floor are unavailable on older numbers.

Compatibility matrix, what was verified, and how to add a release or endpoint: [docs/api-compatibility.md](docs/api-compatibility.md).

### Several controllers

Copy `controllers.env.example` to `controllers.env`. A blank line separates blocks. Each block has `NAME`, `CATALYST_IP`, and either `CATALYST_AUTH_HEADER` or `CATALYST_USERNAME` plus `CATALYST_PASSWORD`; `CATALYST_PORT`, `CATALYST_VERIFY_SSL`, `CATALYST_API_VERSION` and `TEMPLATE_PROJECT` are optional (see the [variable reference](#variable-reference)). `NAME` is the label for `--controller`; for the CLI template audit it is also the controller's 4-letter site code (for example `ABCD`). When this file exists it is the full list; the host in `.env` is not also used.

With one block, commands run as usual. With more than one, pass `--controller NAME` (repeatable) or `--all`; otherwise the tool exits before login and lists the names. When more than one location runs, output files are prefixed with the block's `NAME`. Each block may set its own `CATALYST_API_VERSION`, so locations on different releases can run in one command. A failed login is reported for that location and the rest still run. `update_buildings.py` takes a single `--controller NAME` and has no `--all`.

```bash
python check_cdp_isis.py --all -o report
python power_report.py --controller site_a --controller site_b
python update_buildings.py export --controller site_a
```

## Usage

### Menu

```bash
python menu.py        # or, if pip-installed: cct-menu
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

### Settings audits

Read-only. There are two commands, each with its own script; they share the check rules, engine and report code. The other `audit_*.py` files are libraries: running one directly only prints a pointer back here. Both are reachable from `cct-menu` (Controller audit, Site audit); Advanced also sets the pacing options and can print the checks without contacting a controller (`--list-settings`).

| Command | Compares | Reference |
|---------|----------|-----------|
| `cct-settings-audit` (`settings_audit.py`) | The **Global-level** settings of separate controllers (deployments in `controllers.env`) | `--baseline-controller NAME` |
| `cct-site-audit` (`site_audit.py`) | The **sites** of one controller | `--baseline SITE` |

The site options (`--per-site`, `--baseline`, `--site`, `--type`) no longer exist on `cct-settings-audit`; passing one prints a message pointing at `cct-site-audit`.

```bash
python settings_audit.py --baseline-controller controller_a --all
python settings_audit.py --baseline-controller controller_a --controller controller_b -o controller_audit
python settings_audit.py --baseline-controller ABCD --all --templates --project "Example Project"
python site_audit.py --baseline "Global/site_a" --type building -o site_audit
python settings_audit.py --list-settings        # the checks and how each is classified
```

The console shows progress as it runs (per controller or site, endpoint and setting), then a summary and `Report: <path>`. With no or missing arguments it prints usage and what is missing.

**Checks (both commands).** Each setting is checked one of two ways. The classification lives in one table, `DEFAULT_RULES` in `audit_rules.py`, and can be changed per run with `--config` (no code changes).

| Mode | Used for | Passes when | Fails when |
|------|----------|-------------|------------|
| `presence` | Values that differ per controller or site: AAA, DHCP, DNS, NTP servers, banner, time zone, image distribution servers, device credentials | The setting is set (a value inherited from a parent site counts as set in the site audit) | Not set. Different values are not a failure; they are shown in the report |
| `match` | Settings with no variable value: the telemetry switches (wired data collection, wireless telemetry, built-in SNMP trap and syslog servers, application visibility) | The value equals the baseline's value, or the rule's `expected` value | Any difference |
| `ignore` | Anything you switch off. Off by default: HTTP(S) read/write credentials and the location server (3.2 and later only) | not read | never |

Config files are JSON: `audit.example.json` for `cct-settings-audit` and `site_audit.example.json` for `cct-site-audit`.

```json
{
  "baseline_controller": "controller_a",
  "rules": {
    "banner": "ignore",
    "ntp.servers": "presence",
    "telemetry.wireless": {"mode": "match", "expected": true},
    "location_server": "presence"
  },
  "delay": 0.1,
  "retries": 3
}
```

A rule is a mode string, or an object with `mode`, `expected` (match only; without it the baseline's value is the reference) and `paths` (dotted names inside the settings response, tried in order, for a release whose body differs). Command-line options override the file. `baseline_controller`, `template_projects`, `template_naming` and `template_ignore` are for `cct-settings-audit`; `baseline`, `sites`, `types` and `controllers.NAME` (a per-controller baseline) are for `cct-site-audit`.

Shared behaviour: the settings are read with the per-site endpoints and the version-aware registry; failures are recorded as `ERROR` cells and the run continues; requests are paced (`--delay`, default 0.1 s) and 429, 502, 503, 504 and connection errors are retried (`--retries`, default 3, `Retry-After` honoured, capped at 60 s); each controller is logged in once per run (with `--templates` the settings and template audits share that session: the console announces `logging in` once per controller and the template phase says `using the existing session to read templates`) and a 401 triggers one new login; secrets (shared secrets, passwords, communities) are never read into the report. Exit status: `0` the audit completed, whether or not checks failed, a required setting was not set or a value could not be read (these are results in the report and the console summary), `1` the audit could not run (usage, configuration, or no controller could be read); the contents of the report never change the status.

#### Comparing controllers (`cct-settings-audit`)

Compares separate Catalyst Center deployments. Only each deployment's **Global** site settings are read (the per-site endpoints, against the Global site), so site hierarchies and names may differ between deployments and are never matched.

- `--baseline-controller NAME` (or `"baseline_controller"` in the config) is the `NAME=` label in `controllers.env`. It is required, always included, and the reference for every other controller. The others come from `--controller` / `--all`; at least one is needed. There is no pairwise mode.
- Deployment-specific values (NTP, AAA, DNS, DHCP, banner, ...) must only be set; fixed-value settings (telemetry switches, ...) must equal the baseline controller's value, or an explicit `expected`.
- **Releases.** Each controller's release is detected (or pinned with `CATALYST_API_VERSION`) and shown in the Summary. A setting the release does not serve is `N/A`. When two controllers run different releases and the response of one side has no such field at all, the cell is `N/A` with a note, not a failure. Different values are failures whatever the releases. On the same release an absent field is treated as not set. Site ids for settings reads prefer GET `/sites` (as Network Settings docs require), then `/site`. Telemetry HTTP 500 / `NCND00050` is retried across `_inherited` variants and the alternate Global id from GET `/site` when it differs; if it still fails, cells are `N/A` so a failed baseline telemetry read does not cascade `ERROR` to peers.
- **Failures.** A controller that cannot be reached or logged in to, has no Global site, or fails on one endpoint produces `ERROR` cells; the others are still compared. If the baseline cannot provide a match value (`ERROR` or `N/A`, including telemetry `NCND00050`), presence checks still run and match checks on peers are `N/A` (`baseline does not provide it`), not cascaded `ERROR`. In the console a controller-wide failure is one line.
- **Output.** `controller_audit_TIMESTAMP.xlsx` (or `-o NAME`): `Summary` (baseline, counts, each controller's release and notes), `Matrix` (one row per setting, one column per controller, baseline first), `Values`, `Failures` (Setting, Controller, Status, Release, Rule, Reason, Found, Expected) and `Rules`.

#### CLI templates (`python settings_audit.py --templates`)

An opt-in expansion of the controller audit, off by default. `--templates` runs the template checks in the same run, after the settings checks, and adds them to the same workbook. `--templates-only` skips the settings checks. Read-only (GET only).

```bash
python settings_audit.py --baseline-controller ABCD --all --templates --project "Example Project"
python settings_audit.py --baseline-controller ABCD --all --templates-only
python settings_audit.py --list-naming-rules
```

- **Site code.** Each controller's `NAME` is its 4-letter site code. There is no separate site-code setting. It is matched case-insensitively and counts as part of a name only between separators (`-`, `_`, `.`, space) or at either end, so `ABCD-Access` and `Access_abcd` contain `ABCD` while `ABCDE-Access` does not. A `NAME` that is not four letters is used as-is, with a note.
- **Project (required).** Only templates in one Template Programmer project per controller are read. The project comes from `--project` (repeatable; each controller is audited in the one listed name that exists on it, matched ignoring case; two existing candidates is an `ERROR`), else the config file (`controllers.NAME.template_projects`, then `template_projects`), else `TEMPLATE_PROJECT` for that controller. The command line and the config override `controllers.env`. When a controller has none the run stops before any request and names the controllers lacking one.
- **Naming standard.** Off by default. The framework still lives in `DEFAULT_NAMING_RULES` in `audit_template_rules.py` (`site_code_in_name` only today). Default mode is `ignore`, so a template name that contains its own controller's site code is not a finding; site-code stripping still drives match keys and possible-rename pairing. Turn flagging back on per run with `"template_naming": {"site_code_in_name": "forbid"}` in the config file (`python settings_audit.py --list-naming-rules` prints the table).
- **Missing and extra.** Templates are matched across controllers by name with the site code removed (case-insensitive, separators `-`, `_`, `.` and space unified). On the baseline but not on a controller is `MISSING`; on a controller but not on the baseline is `EXTRA`. A name that matches more than one template on a controller is an `ERROR` (ambiguous).
- **Possible renames.** After matching, only the templates the baseline alone has and the templates one controller alone has are paired, per controller, one to one: an identical normalized body (site code and addresses masked) is a *high confidence* rename; names that are the same words, in any order, or nearly the same text (similarity ratio of at least 0.85, numbers must agree) once **every** site code of the run and a trailing date/version suffix (`VYYYY.MM.DD` and the same shapes used for ACL names in bodies) are removed are *medium confidence* (so `ACL - NTP` pairs with `ACL - NTP - V2024.01.15`). A template with several candidates is left unpaired and noted. Pairs are reported as `possible rename of X` with the confidence and reason: in the console (`RENAME` lines and `Possible renames: N`), in the missing/extra details on the failures sheet, in three extra columns on the `Templates` sheet and as a `Possible renames` line on Summary. They are **still counted as missing and extra**; nothing is merged. Reading the bodies of those templates costs one request each. `--pair-renames` (menu: Controller audit, Advanced) also compares the content of each pair, listed on `Content diffs` and counted as content differences; their cells stay missing/extra.
- **Content.** For templates present on both sides the latest committed version is read (`latestVersion=true`); a template with no committed version is compared as saved. The Summary sheet states this. Before comparing, hashing and diffing, the site code is replaced by `<SITE>`, **IP addresses are replaced by `<IP>`**, line endings are unified and trailing white space and outer blank lines are removed. See [Ignoring addresses and other text](#ignoring-addresses-and-other-text). Different bodies and different parameter names are `FAIL`, with a limited unified diff (`--max-diff-lines`, default 40) and a sha256 hash (first 16 hex characters shown). Different default values of the same parameter are `LOW`: reported but not counted as findings. ACL entries and secret values are compared by presence only (see [ACL entries and secret values](#acl-entries-and-secret-values)). Secret-looking values in diffs are redacted and the console never prints template text.
- **Releases.** The Template Programmer paths are the same from 2.3.7.9 upward. An endpoint or field a release does not serve is `N/A`, not a failure, so controllers on different releases can be compared. See [docs/api-compatibility.md](docs/api-compatibility.md#cli-template-audit).
- **Output.** The controller workbook gains `Templates` (one row per match key, one column per controller, plus content and naming columns), `Content diffs`, `Template failures` and `Template rules`, and a "CLI templates" part of `Summary`. With `--templates-only` the workbook has `Summary`, `Templates`, `Content diffs`, `Failures` and `Rules`. A controller or template that cannot be read is an `ERROR` cell and the run continues. Requests are paced, retried and re-logged-in like the settings reads.
- **Exit status.** Missing templates, extra templates, naming findings and content differences are findings, reported in the console and the report but not errors: the run exits `0` (`1` if the usage was wrong or no controller's templates could be read). A template that exists on only one side is never compared by content. The console ends with the counts per category and the meaning of the status, for example `Findings: naming findings 0, missing templates 1, extra templates 0, content diffs 2, errors 0` and `Audit complete: 3 findings reported (see the Failures sheet of the report). Exit status 0.` Default-value differences are reported but do not count.

##### Ignoring addresses and other text

IP addresses always differ between deployments, so template bodies and parameter default values are compared after addresses are replaced by `<IP>`: IPv4 (with an optional `/prefix`, subnet masks such as `255.255.255.0`, wildcard masks such as `0.0.0.255`, and the address part of `host:port`, which keeps the port) and IPv6 (including `/prefix` and `[address]:port`). The same masking is applied to the diff text and the hash, and a parameter default that is only an address is not reported as a default-value difference. Only four dotted numbers count as an address: software versions (`17.9.4`), OIDs, interface and VLAN numbers, MAC addresses and times are left alone. A four-part number written as a version (`version 17.9.4.1`, `release 2.3.7.9`, `v2.3.7.9`) is not masked either; one written bare, such as `! tested 17.9.4.1`, is, and can be excluded by turning masking off.

Configure it with `template_ignore` in the config file (`audit.example.json`):

```json
{"template_ignore": {"ip_addresses": true, "patterns": ["^! generated .*$", "loopback\\d+"]}}
```

`ip_addresses` (default `true`) turns the address masking off when `false`. `patterns` are extra regular expressions, matched per line against bodies and defaults; what they match is replaced by `<IGNORED>`. The report states what was masked (Summary row "Content normalization", and the Rules sheet), and the console prints it before and after the comparison.

##### ACL entries and secret values

Access list entries and secret values differ between sites by design, so template **bodies** are compared by presence only for both, on by default:

- **ACLs.** Each ACL is reduced to its header line plus `<ACL entries present>` or `<ACL empty>`. The entries are not compared: not their content, their number or their order, and remarks and sequence numbers do not matter. A trailing date on a **named** ACL is stripped before matching. Separators between the basename and the date, and between date parts, may be `-`, `_`, `.`, whitespace, or absent (glued); an optional case-insensitive `v`/`V` may precede the date. Date shapes: `YYYY-MM-DD`, `YYYYMMDD`, `MM-DD-YYYY` (years 1900–2099). Examples that all match `MGMT`: `MGMT-2024-01-15`, `MGMT-v2024-01-15`, `MGMT V2024.01.15`, `MGMTV2024.01.15`, `MGMT2024.01.15`; spaced basenames work the same (`ACL - NTP` matches `ACL - NTP - V2024.01.15`). This applies only to ACL names inside template bodies, not to template names. An ACL that is missing on a controller, has another base name or type, or has no entry at all (an empty ACL, or one with only remarks) is a content difference; different entries or only a trailing date on the name are not. Other lines inside the block (for example `statistics per-entry`) and Velocity directives (`#if`, `#foreach`, `#end`) stay and are compared. Treated as ACLs: named blocks `ip access-list [standard|extended|role-based] NAME` (NAME may include spaces), `ipv6 access-list [standard|extended] NAME` and `mac access-list [extended] NAME` (their `permit`, `deny`, `evaluate`, `dynamic` and `remark` lines, indented or not, with or without a sequence number), and numbered ACLs, the lines `access-list N ...` anywhere in the body (one ACL per number, wherever its lines are). `ip access-list resequence|log-update|logging ...`, `no ...` lines, `ip access-group` references, and prefix lists, route maps and object groups are not ACLs (add an object group or similar with `acl_patterns` if you want it treated as one). Extra `acl_patterns` headers are not date-stripped.
- **Secrets.** The value of the following lines is replaced by `<secret configured>`, including an encryption type digit (`0`, `5`, `6`, `7`, `8`, `9`) before it and a template variable used as the value (`$name`, `${name}`): `enable password|secret [level N] [type] VALUE`; `... password|secret [type] VALUE` anywhere else (`username NAME ... password|secret`, `line` passwords, routing neighbor and IS-IS passwords); `snmp-server community VALUE` and the community of `snmp-server host ... [version 1|2c] VALUE`; the `auth ALGORITHM VALUE` and `priv [ALGORITHM [BITS]] VALUE` passwords of `snmp-server user`; `key [type] VALUE` of `tacacs-server`, `radius-server` (including `host ... key`) and `server-private` lines and of `key` lines inside AAA server blocks (not the key numbers inside a `key chain`); `key-string [type] VALUE`; `pre-shared-key [local|remote|address ...] [key] [type] VALUE` and `crypto isakmp key VALUE`; `ntp authentication-key N md5 VALUE`; `authentication-key`, `message-digest-key N md5 VALUE`, `standby N authentication [text] VALUE` and `authentication text VALUE`; wireless `set-key ascii|hex VALUE`, `wpa-psk ascii|hex VALUE`, `passphrase VALUE` and `shared-secret VALUE`; and `#set($name = "literal")` where the variable name contains password, secret, passphrase, community, psk or key. A line that is missing on one side (no `enable secret` at all, no community) is a content difference; a different value is not. Comment, `description`, `remark`, `banner` and `no ...` lines are never changed. Secret values are never written to the console, the diffs, the hash or the report: the diff shows `<secret configured>`.
- **Parameter defaults** are not changed by these rules; a default of a variable whose name looks secret is never shown (`differs (value hidden)`).
- **Settings audit.** For the controller and site settings audits, a field whose name contains secret, password, passphrase, community, token or privatekey (an AAA shared secret, an SNMP community) was never copied into a report. It now counts as configured: both sides show `<secret configured>`, so different values are not a difference but a secret set on one side only is. This is not configurable, since the values are never read into a report.

Four more keys of `template_ignore` control the template rules:

```json
{"template_ignore": {
  "acl_entries": true, "acl_patterns": ["^object-group network \\S+$"],
  "secrets": true, "secret_patterns": ["^\\s*license-key\\s+(\\S+)"]
}}
```

`acl_entries` and `secrets` (default `true`) switch the behavior off with `false`; with `secrets` off, differing values are compared again but the diff still shows `<redacted>` instead of the value. `acl_patterns` are extra regular expressions for lines that start an ACL-like block: a matching line is the header, and the permit/deny/remark lines after it are its entries. `secret_patterns` are extra regular expressions matched per line (case-insensitive); the text of group 1, or the whole match when there is no group, is replaced by `<secret configured>`. The report's Rules sheet lists both rules (`content: acl_entries`, `content: secrets`) and any extra patterns, and the Summary row "Content normalization" says whether each is on.

#### Auditing sites (`cct-site-audit`)

Audits the sites of one controller (with `--all` / `--controller`, each controller on its own) against a baseline site.

- **Sites.** `--baseline SITE` is a full name, unique name or id. `--site` takes full names, ids or globs (`Global/Area/*`), is repeatable, and defaults to every site; `--type area|building|floor` narrows it. The baseline is always read and listed first, even when it is outside the subset. The site list is read page by page (500 per page). Each site costs one request per settings endpoint, so restrict `--type` on large hierarchies. A baseline is required whenever a `match` rule has no `expected` value.
- **Inheritance.** Settings are read with inherited values included. An inherited value counts as set and the report says `inherited from <site>` when the response names the source (`inheritedSiteId` / `inheritedSiteName`). A blank source means the setting is set on the site itself or the response did not say.
- **Output.** `site_audit_TIMESTAMP.xlsx` (or `-o NAME`, prefixed with the location name when several run): `Summary`, `Matrix` (status per site and setting, colour coded), `Values` (observed values and inheritance), `Failures` and `Rules`.

The response bodies of the settings endpoints were written from the published API descriptions and have not been checked against a live controller; see [docs/api-compatibility.md](docs/api-compatibility.md#cross-site-settings-audit).

### Building address / GPS update

```bash
python update_buildings.py export -o buildings_current.csv
# edit the CSV (prefer site_id); see buildings.csv.example for the columns
python update_buildings.py apply -i buildings_corrected.csv            # dry run
python update_buildings.py apply -i buildings_corrected.csv --commit   # write
```

### Clean old reports

Finds timestamped Excel and CSV reports written by any of the tools in the current working directory (or `--dir`), groups them by family (basename with the `YYYYMMDD_HHMMSS` timestamp removed), and lists files older than 30 days. At least one copy of each family is always kept (the newest, when every copy is older than the window). Location / site-code prefixes from multi-controller runs stay in the family name, so reports for different locations are kept separately. Default is a dry run; pass `--apply` to delete.

`python menu.py` offers the same cleanup at start: it lists files that would be removed and kept, then prompts `y` / `n` / `a` (default `n`). Answer `a` to save `CLEAN_REPORTS_ALWAYS=1` in `.env` so later menu starts clean without asking; clear that preference from the Clean old reports menu entry. The preference stays in `.env` even when `controllers.env` supplies controller credentials. The Clean old reports entry remains for manual runs with parameters.

```bash
python cleanup_reports.py
python cleanup_reports.py --days 14
python cleanup_reports.py --dir /path/to/reports --apply
```

## Development

```bash
pip install -e ".[dev]"      # or: pip install -r requirements-dev.txt
pytest -q
python mock_test.py
```

Tests use HTTP mocks and need no controller, `.env` or `controllers.env`. Version tests simulate each supported release's path set; they do not replace a run against a live controller.

## Build a distributable archive

```bash
scripts/build_tarball.sh [-o OUTPUT] [-n NAME]
scripts/install_hooks.sh
```

- `scripts/build_tarball.sh` writes `catalyst-center-tools.tar.gz` to the repository root from the tracked files at `HEAD` (`git archive`), under a single `catalyst-center-tools/` top-level directory. Untracked and gitignored files (`.env`, `controllers.env`, exports, virtualenvs) are never included. Tests, CI config and other development-only files are left out. It prints the archive size and the commit it was built from.
- `scripts/install_hooks.sh` installs the versioned `post-merge` hook from `scripts/hooks/` into this clone's git hooks directory, so the archive is rebuilt after every `git pull` / `git merge`. The hook never fails the merge. Git hooks are not versioned: run the installer once in each clone.

## Safety

- `update_buildings.py` writes nothing unless `--commit` is passed.
- `cleanup_reports.py` deletes nothing unless `--apply` is passed.
- `settings_audit.py` (also with `--templates`) and `site_audit.py` only read: GET requests only.
- `run_commands.py`, `check_cdp_isis.py` and `check_redundancy.py` use read-only CLI through the command runner; resync affects inventory only.
- Scripts can touch many devices. Confirm scope before a live run, and prefer dry runs and mocks first.
- Keep credentials in `.env` / `controllers.env` only. Exports and reports may contain inventory data and are gitignored by default; do not commit them.

## License

GNU General Public License v3.0. See [LICENSE](LICENSE).
