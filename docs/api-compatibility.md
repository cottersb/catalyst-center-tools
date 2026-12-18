# Catalyst Center API compatibility

The tools support Catalyst Center releases **at or above 2.3.7.9**. Paths that
are identical from that floor upward are registered once with a minimum
version, not copied per patch. Real differences keep an explicit `since` /
`until` range (see [How the tools choose a path](#how-the-tools-choose-a-path)).

API milestones whose published descriptions were path-checked:
**2.3.7.9, 3.1.6, 3.2.3**. Patches such as 2.3.7.11 inherit the 2.3.7.9
behaviour when the description is the same. Other releases at or above the
floor run on version arithmetic and are retried on alternate paths
(see [Fallback](#fallback)).

## Sources and what is verified

| Release | Evidence | Status |
|---------|----------|--------|
| 2.3.7.9 (floor) | `catalystcentersdk` 2.3.7.9.5 (API description for this release) | Paths checked; default `since` for identical paths |
| 2.3.7.11 | None published separately. Treated as a patch of 2.3.7.9 | **Assumed** identical; no separate registry entry |
| 3.1.6 | `catalystcentersdk` 3.1.6.0.7 | Paths checked |
| 3.2.3 | `catalystcentersdk` 3.2.3.0.5 | Paths checked; `locationServerSettings` from 3.2 |

"Paths checked" means the path and HTTP method are in that release's published
API description (method names, parameters and docstrings in Cisco's Python SDK).
Nothing here was run against a live controller. The developer portal pages are
rendered in the browser and the release-note pages were not reachable from the
build machine, so release-note wording was not read.

Not verified without a live controller:

- Response bodies (field names and nesting). The SDK carries paths and
  parameter lists, not captured responses.
- The `/api/v1/task` and `/api/v1/file` gateway paths on 3.x. They are not in
  any published API description; 2.3.7.x returns them in its own task URLs.
- The tasks-service body (`/dna/intent/api/v1/tasks/{id}`), used only as a last
  resort. Its normalization is best effort.
- Report view and field names for the PoE report on 3.x.
- Behaviour of unlisted patches between milestones.

## Matrix: endpoints the tools use

`since` is the first release that has the path (inclusive). Registry names are
in `catalyst_endpoints.py`. Rows with no extra notes use one definition from
**2.3.7.9** upward.

| Operation (registry name) | Method and path | Since | Notes |
|---|---|---|---|
| Login (`auth_token`) | `POST /dna/system/api/v1/auth/token` | 2.3.7.9 | Basic auth in; `{"Token": ...}` out; sent as `X-Auth-Token` |
| Release lookup | `GET /dna/intent/api/v1/dnac-release` | 2.3.7.9 | `response.installedVersion`, e.g. `3.1.6-75xxx` |
| Release lookup (2nd) | `GET /dna/system/api/v1/releases/releaseSummary` | 3.x | Tried only if the first fails (present in 3.1.6 / 3.2.3 descriptions) |
| Device list (`network_devices`) | `GET /dna/intent/api/v1/network-device` | 2.3.7.9 | `offset` 1-based, `limit` max 500. Newer `networkDevices` family exists; not used |
| Resync (`network_device_sync`) | `PUT /dna/intent/api/v1/network-device/sync?forceSync=` | 2.3.7.9 | Body: list of device ids; returns `response.taskId` |
| Modules (`device_modules`) | `GET /dna/intent/api/v1/network-device/module` | 2.3.7.9 | `deviceId`, `offset`, `limit` max 500 |
| Equipment (`device_equipment`) | `GET /dna/intent/api/v1/network-device/{id}/equipment?type=` | 2.3.7.9 | `type=PowerSupply` is a documented value |
| Command runner (`command_runner_read`) | `POST /dna/intent/api/v1/network-device-poller/cli/read-request` | 2.3.7.9 | Body: `commands`, `deviceUuids`; returns `response.taskId` |
| Site list (`sites`) | `GET /dna/intent/api/v1/site` | 2.3.7.9 | `type`, `name`, `siteId`, `offset`, `limit` |
| Site list, alternate | `GET /dna/intent/api/v1/sites` | 2.3.7.9 | `type`, `nameHierarchy`; names and ids only. `limit` max 500 stated for 2.3.7.9 and 3.1.6 |
| Site list for settings (`sites_for_settings`) | `GET /dna/intent/api/v1/sites` then `/site` | 2.3.7.9 | Settings audits prefer `/sites` because Network Settings docs take the site id from that list |
| Site update (`site_update`) | `PUT /dna/intent/api/v1/site/{siteId}` | 2.3.7.9 | Body `{type, site.building{...}}` |
| Building read/update | `GET`/`PUT /dna/intent/api/v2/buildings/{id}` | 2.3.7.9 | Flat body with `parentId`. On 3.2.3 `country` is an enumerated name list |
| Task (`task`) | `GET /dna/intent/api/v1/task/{taskId}` | 2.3.7.9 | Preference order changes at 3.0 (see below). 3.2.3 SDK text marks it sunset since 2.3.7.6 in favour of `tasks/{id}`; the 3.1.6 text does not |
| Task, gateway | `GET /api/v1/task/{taskId}` | 2.3.7.9 | Not in published specs; preferred before 3.0, fallback on 3.x |
| Task, tasks service | `GET /dna/intent/api/v1/tasks/{id}` | 2.3.7.9 | Status-string body; last resort |
| File (`file`) | `GET /dna/intent/api/v1/file/{fileId}` | 2.3.7.9 | Command-runner result download |
| File, gateway | `GET /api/v1/file/{fileId}` | 2.3.7.9 | Not in published specs; preferred before 3.0, fallback on 3.x |
| Report views | `GET /dna/intent/api/v1/data/view-groups[/{id}[/views/{viewId}]]` | 2.3.7.9 | |
| Reports | `POST /dna/intent/api/v1/data/reports` | 2.3.7.9 | |
| Report executions | `GET .../data/reports/{id}/executions[/{executionId}]` | 2.3.7.9 | The second form downloads the file |
| Report delete | `DELETE /dna/intent/api/v1/data/reports/{id}` | 2.3.7.9 | |

## Matrix: endpoints for a cross-site settings audit

Each takes the site id. Used by the settings audit (next section).

| Registry name | Path under `/dna/intent/api/v1` | Since | Notes |
|---|---|---|---|
| `site_aaa_settings` | `/sites/{id}/aaaSettings` | 2.3.7.9 | |
| `site_banner_settings` | `/sites/{id}/bannerSettings` | 2.3.7.9 | |
| `site_dhcp_settings` | `/sites/{id}/dhcpSettings` | 2.3.7.9 | |
| `site_dns_settings` | `/sites/{id}/dnsSettings` | 2.3.7.9 | |
| `site_ntp_settings` | `/sites/{id}/ntpSettings` | 2.3.7.9 | |
| `site_telemetry_settings` | `/sites/{id}/telemetrySettings` | 2.3.7.9 | |
| `site_time_zone_settings` | `/sites/{id}/timeZoneSettings` | 2.3.7.9 | |
| `site_image_distribution_settings` | `/sites/{id}/imageDistributionSettings` | 2.3.7.9 | |
| `site_device_credentials` | `/sites/{id}/deviceCredentials` | 2.3.7.9 | |
| `site_location_server_settings` | `/sites/{id}/locationServerSettings` | 3.2 | Absent from 3.1.6 description; present in 3.2.3 |

Other differences found in the same comparison, not used by the tools:

- `POST` and `PUT /dna/intent/api/v2/network/{siteId}` are in 2.3.7.9 and 3.1.6
  but not in 3.2.3.
- `/sites/{siteId}/wirelessSettings/flexConnectAaaOverride` and
  `.../flexConnectNativeVlan` are in 3.1.6 and 3.2.3 but not in 2.3.7.9.
- The 3.2.3 description marks the older discovery paths deprecated since 3.2.1, in favour of `/discoverys`.

## Cross-site settings audit

`settings_audit.py` and `site_audit.py` (`cct-settings-audit` and `cct-site-audit`, see the README) read the endpoints above through
`call_variants`, once per site and endpoint, with the query `_inherited=true` so
settings inherited from a parent site are returned. Site ids for those calls
come from `sites_for_settings` (GET `/sites` first, then `/site`), matching the
Network Settings documentation that the path id is the `id` from `/sites`.
Rules, response paths and their default classification are in `audit_rules.py`;
the body helpers are in `catalyst_shapes.py` (`setting_value`, `inherited_from`).

Release behaviour:

- The nine per-site paths in the table are identical from 2.3.7.9 upward, so the
  audit makes the same requests on each supported release.
- `site_location_server_settings` is served from 3.2 only. It is an optional
  rule (`location_server`, off by default). On earlier releases the registry
  has no path for it, the audit sends no request, and the cell is `N/A`. A
  release outside the documented ranges that answers 404 is also `N/A`.

Body fields the default rules read (dotted paths under `response`):
`ntp.servers`, `dns.domainName`, `dns.dnsServers` (or `dns.servers`),
`dhcp.servers`, `timeZone.identifier`, `banner.{type,message}`,
`aaaNetwork` and `aaaClient` (server type, protocol, server addresses),
`imageDistribution.servers`, `cliCredentialsId.credentialsId`,
`snmpv3CredentialsId` / `snmpv2cReadCredentialsId` (`credentialsId`),
`wiredDataCollection.enableWiredDataCollection`,
`wirelessTelemetry.enableWirelessTelemetry`, `snmpTraps.useBuiltinTrapServer`,
`syslogs.useBuiltinSyslogServer`, `applicationVisibility.collector.collectorType`
and `applicationVisibility.enableOnWiredAccessDevices`. Inheritance is read
from `inheritedSiteId` / `inheritedSiteName` on the same section. Any field
whose name contains secret, password, passphrase, community or token is never
stored or compared by value: a set one is recorded as `<secret configured>` and an empty one is left out.

The controller audit (`cct-settings-audit`) reads the same endpoints for
the Global site of each controller (found by its fixed name, `Global`, from the
paged site list; nothing below it is read). Cross-release handling:

- Endpoint not served on a release: `N/A`. A match rule whose baseline release
  does not serve the endpoint is `N/A` on the other controllers.
- Different releases and no path of the rule exists in one response: `N/A` with
  a note. On the same release the same case is "not set" (presence) or a
  difference (match). Releases are compared as numbers, so 2.3.7.9 and
  2.3.7.11 count as different.
- A differing value is always a failure.
- `site_telemetry_settings` uses the same path from 2.3.7.9 upward
  (`GET /dna/intent/api/v1/sites/{id}/telemetrySettings`). The 2.3.7.9 through
  3.2.3 SDK descriptions list **no alternate retrieve path**. Older composite
  `GET /dna/intent/api/v2/network` (sunset) returns SNMP/NTP/AAA/DNS shape data,
  not the telemetrySettings body (wired/wireless/app-visibility switches).
- Some controllers answer HTTP 500 with `NCND00050` (platform internal error) for
  that call. The audit prefers the Global id from GET `/sites`, then retries
  `_inherited=false`, bare query, and (when different) the Global id from GET
  `/site`. Any remaining telemetry HTTP 500 / NCND00050 is `N/A` with a
  controller note. Match peers whose baseline cannot provide a value are also
  `N/A` (`baseline does not provide it`), not `ERROR`. Other non-500 HTTP errors
  on telemetry still become `ERROR` on the failing controller.

Not verified without a live controller:

- That these field names and nesting match the response of each release. They
  come from the published API descriptions, not captured responses. A path that
  does not fit makes a presence rule report "not set" for every site; correct it
  with `paths` in the audit config.
- That `_inherited=true` is honoured on every release and that
  `inheritedSiteId` / `inheritedSiteName` are returned for inherited values. If
  they are not, inherited settings are still treated as set, but are not labelled.
  A retry without `_inherited` after NCND00050 may succeed on some controllers
  and omit inheritance labels.
- What a site with nothing configured returns (an empty `response`, a missing
  member, or an HTTP error). The audit treats the first two as "not set" and any
  HTTP error other than 404/405/410/501 as `ERROR`, except telemetry HTTP 500 /
  NCND00050 as above (`N/A`).
- The 404 case: a 404 is read as "endpoint not served" (`N/A`). A controller
  that answers 404 for an unconfigured setting would be reported as `N/A`.
- The body of `locationServerSettings` (any non-empty body counts as set).
- Throttling limits. The defaults (0.1 s between requests, three retries) were
  chosen without measuring a controller.
- Behaviour on unlisted patches between milestones.
- For the controller comparison: that the per-site endpoints return the Global
  site's own settings on every release, and that the site list names the root
  `Global`.
- Which fields really differ between releases. The "absent on one release" rule
  is a safeguard, not a map of known differences. A default value that differs
  between releases would show as a failure.

## CLI template audit

`settings_audit.py --templates` (see the README) reads the Template Programmer
endpoints below through `call_variants`. They are registered in
`catalyst_endpoints.py` (`template_projects`, `template_list`,
`template_details`); the body adapters are `normalize_project`,
`normalize_template_summary`, `template_detail` and `listing` in
`catalyst_shapes.py`.

| Operation | Path (relative to `/dna/intent/api`) | Since |
|-----------|--------------------------------------|-------|
| Projects (paged) | `v2/template-programmer/project` | 2.3.7.9 |
| Projects (fallback) | `v1/template-programmer/project` | 2.3.7.9 |
| Templates (paged, `offset` 1-based, `limit` up to 500) | `v2/template-programmer/template?projectId=` | 2.3.7.9 |
| Templates (fallback, whole list) | `v1/template-programmer/template?projectId=` | 2.3.7.9 |
| Template with body and parameters | `v1/template-programmer/template/{templateId}?latestVersion=true` | 2.3.7.9 |

Behaviour:

- The v2 reads are tried first and remembered. A 404, 405, 410 or 501 falls
  back to the v1 read. The v1 list is a bare array of summaries named
  `templateId` (v2 uses `id`) with `versionsInfo`; it does not page.
- An endpoint that no variant serves is `N/A` for that controller, with no
  finding, so a mixed-release run still completes.
- The details read returns the template as saved with `latestVersion=true`
  selecting the latest committed version. The body is `templateContent`, the
  variables are `templateParams` (`parameterName`, `defaultValue`), and the
  attributes compared are `language`, `softwareType`, `softwareVariant`,
  `softwareVersion`, `deviceTypes`, `composite` and `containingTemplates`.
- A field missing from the reply of one controller, where the two run
  different releases, is not compared (`N/A` note on the Content diffs sheet).
  On the same release a missing field counts as empty.

Verified only against the published API descriptions of the milestones and
mocked tests (including an identical 2.3.7.x patch); nothing here was
checked against a live controller. Not verified:

- That every release answers the v2 project and template reads with the
  documented `response` wrapper and `offset` / `limit` paging, and the
  response key names above.
- That `latestVersion=true` returns the latest committed version (not the
  working copy) on every release, and what the details of a template with no
  committed version look like. The audit treats a template with no
  `versionsInfo` entry as "compared as saved".
- That `includeVersionDetails` is honoured on the v2 list and that
  `versionsInfo` is present on v1 summaries of all releases.
- Which template fields exist only on some releases. The "missing on one side
  of different releases" rule is a safeguard, not a map of known differences.
- The behaviour of composite templates (`containingTemplates`) across releases.
- Whether the project list can be filtered by name. The audit lists every
  project and matches the configured name itself (ignoring case).
- Throttling limits on the template endpoints.

## How the tools choose a path

1. **Release.** `CATALYST_API_VERSION` (per controller) wins. Otherwise, after
   login, `auth.get_token` reads the release once (`catalyst_versions.detect_version`)
   and remembers it for that host and port. If the lookup fails, the tools
   behave as on 2.3.7.9 and print one warning. Controllers below 2.3.7.9 are
   below the support floor and warn once.
2. **Registry.** `catalyst_endpoints.OPERATIONS` lists, per operation, an ordered
   list of variants with `since` (first release that has the path; default
   minimum supported) and `until` (first release without it). Identical paths
   across patches share one definition. Variants outside the release are dropped.
3. **Shapes.** Alternate paths return other bodies. `catalyst_shapes` converts
   them to the shape the tools read (task objects, site records, building update
   bodies), keyed by shape name rather than by release, so tool code does not
   branch on release.

### Fallback

`call_variants` tries the next variant when a path answers 404, 405, 410 or 501
and remembers the path that worked for that host. Other statuses (401, 403, 5xx)
and connection errors are not retried on another path. If every variant is
missing, the first variant's response is returned so the error names the
primary path.

Task and file lookups use the gateway paths first on releases before 3.0 and
the documented `/dna/intent` paths first on 3.x. Both orders end up on whichever
path the controller serves.

## Behaviour that does not change across these releases

- Auth header `X-Auth-Token` after login.
- Pagination: `offset` is 1-based and `limit` is capped at 500 on the paged
  list endpoints used here. The 3.1.6 and 3.2.3 descriptions state both for the
  device and module lists; the site list states the 1-based offset on all
  releases. `catalyst_endpoints.paginate` implements this.
- Asynchronous work returns `response.taskId`; poll the task, then download the
  result file named in the task's `progress` field (`{"fileId": ...}`).
- Command-runner batch size stays at 20 devices (a tool setting; the limit was not re-checked per release).

## Adding a release

1. If the release is only a patch of an existing milestone and paths are
   identical, do nothing in the registry; it is already covered by the minimum
   version (or the milestone below it).
2. When a path truly appears, disappears, or changes preference order, adjust
   `since` / `until` on the affected variants in `catalyst_endpoints.py`.
3. When the published description was checked as a new milestone, add it to
   `API_MILESTONES` in `catalyst_versions.py` and extend representative tests
   in `tests/test_api_versions.py` / `tests/audit_helpers.py` only as needed.

## Adding an endpoint

1. Add an `Operation` entry to `OPERATIONS` with one definition per distinct
   path (min-version `since`, and `until` only when it truly ends).
2. If an alternate returns another body, add an adapter in `catalyst_shapes.py`
   and name it in the variant's `shape`.
3. Call it with `controller.endpoint(name, **path_params)`, or with
   `call_variants` when it has alternates.
4. Test with a mocked response on the minimum version and on any release where
   the range differs.
