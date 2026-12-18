# Catalyst Center API compatibility

The tools target these releases: **2.3.7.9, 2.3.7.11, 3.1.6, 3.2.3**.
Other releases run on the nearest documented behaviour and are retried on
alternate paths (see [Fallback](#fallback)).

## Sources and what is verified

| Release | Evidence | Status |
|---------|----------|--------|
| 2.3.7.9 | `catalystcentersdk` 2.3.7.9.5 (API description for this release) | Paths checked |
| 2.3.7.11 | None published separately. Treated as a patch of 2.3.7.9 | **Assumed** identical to 2.3.7.9 |
| 3.1.6 | `catalystcentersdk` 3.1.6.0.7 | Paths checked |
| 3.2.3 | `catalystcentersdk` 3.2.3.0.5 | Paths checked |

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
- Behaviour of 2.3.7.11 and of releases between the four above.

## Matrix: endpoints the tools use

`=` same path and method as 2.3.7.9. Registry names are in
`catalyst_endpoints.py`.

| Operation (registry name) | Method and path | 2.3.7.9 | 2.3.7.11 | 3.1.6 | 3.2.3 | Notes |
|---|---|---|---|---|---|---|
| Login (`auth_token`) | `POST /dna/system/api/v1/auth/token` | yes | = | = | = | Basic auth in; `{"Token": ...}` out; sent as `X-Auth-Token` |
| Release lookup | `GET /dna/intent/api/v1/dnac-release` | yes | = | = | = | `response.installedVersion`, e.g. `3.1.6-75xxx` |
| Release lookup (2nd) | `GET /dna/system/api/v1/releases/releaseSummary` | no | no | yes | yes | Tried only if the first fails |
| Device list (`network_devices`) | `GET /dna/intent/api/v1/network-device` | yes | = | = | = | `offset` 1-based, `limit` max 500. Newer `networkDevices` family exists in all three; not used |
| Resync (`network_device_sync`) | `PUT /dna/intent/api/v1/network-device/sync?forceSync=` | yes | = | = | = | Body: list of device ids; returns `response.taskId` |
| Modules (`device_modules`) | `GET /dna/intent/api/v1/network-device/module` | yes | = | = | = | `deviceId`, `offset`, `limit` max 500 |
| Equipment (`device_equipment`) | `GET /dna/intent/api/v1/network-device/{id}/equipment?type=` | yes | = | = | = | `type=PowerSupply` is a documented value |
| Command runner (`command_runner_read`) | `POST /dna/intent/api/v1/network-device-poller/cli/read-request` | yes | = | = | = | Body: `commands`, `deviceUuids`; returns `response.taskId` |
| Site list (`sites`) | `GET /dna/intent/api/v1/site` | yes | = | = | = | `type`, `name`, `siteId`, `offset`, `limit` |
| Site list, alternate | `GET /dna/intent/api/v1/sites` | yes | = | = | = | `type`, `nameHierarchy`; names and ids only. `limit` max 500 stated for 2.3.7.9 and 3.1.6 |
| Site list for settings (`sites_for_settings`) | `GET /dna/intent/api/v1/sites` then `/site` | yes | = | = | = | Settings audits prefer `/sites` because Network Settings docs take the site id from that list |
| Site update (`site_update`) | `PUT /dna/intent/api/v1/site/{siteId}` | yes | = | = | = | Body `{type, site.building{...}}` |
| Building read/update | `GET`/`PUT /dna/intent/api/v2/buildings/{id}` | yes | = | = | = | Flat body with `parentId`. On 3.2.3 `country` is an enumerated name list |
| Task (`task`) | `GET /dna/intent/api/v1/task/{taskId}` | yes | = | yes | yes | 3.2.3 SDK text marks it sunset since 2.3.7.6 in favour of `tasks/{id}`; the 3.1.6 text does not |
| Task, gateway | `GET /api/v1/task/{taskId}` | not in spec | not in spec | not in spec | not in spec | Used by default on 2.3.7.x |
| Task, tasks service | `GET /dna/intent/api/v1/tasks/{id}` | yes | = | yes | yes | Status-string body; last resort |
| File (`file`) | `GET /dna/intent/api/v1/file/{fileId}` | yes | = | yes | yes | Command-runner result download |
| File, gateway | `GET /api/v1/file/{fileId}` | not in spec | not in spec | not in spec | not in spec | Used by default on 2.3.7.x |
| Report views | `GET /dna/intent/api/v1/data/view-groups[/{id}[/views/{viewId}]]` | yes | = | = | = | |
| Reports | `POST /dna/intent/api/v1/data/reports` | yes | = | = | = | |
| Report executions | `GET .../data/reports/{id}/executions[/{executionId}]` | yes | = | = | = | The second form downloads the file |
| Report delete | `DELETE /dna/intent/api/v1/data/reports/{id}` | yes | = | = | = | |

## Matrix: endpoints for a cross-site settings audit

Each takes the site id. Used by the settings audit (next section).

| Registry name | Path under `/dna/intent/api/v1` | 2.3.7.9 | 2.3.7.11 | 3.1.6 | 3.2.3 |
|---|---|---|---|---|---|
| `site_aaa_settings` | `/sites/{id}/aaaSettings` | yes | = | = | = |
| `site_banner_settings` | `/sites/{id}/bannerSettings` | yes | = | = | = |
| `site_dhcp_settings` | `/sites/{id}/dhcpSettings` | yes | = | = | = |
| `site_dns_settings` | `/sites/{id}/dnsSettings` | yes | = | = | = |
| `site_ntp_settings` | `/sites/{id}/ntpSettings` | yes | = | = | = |
| `site_telemetry_settings` | `/sites/{id}/telemetrySettings` | yes | = | = | = |
| `site_time_zone_settings` | `/sites/{id}/timeZoneSettings` | yes | = | = | = |
| `site_image_distribution_settings` | `/sites/{id}/imageDistributionSettings` | yes | = | = | = |
| `site_device_credentials` | `/sites/{id}/deviceCredentials` | yes | = | = | = |
| `site_location_server_settings` | `/sites/{id}/locationServerSettings` | no | no | no | yes |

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

- The nine per-site paths in the table are identical on 2.3.7.9, 2.3.7.11,
  3.1.6 and 3.2.3, so the audit makes the same requests on each.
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
- `site_telemetry_settings` uses the same path on every tested release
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
- Behaviour on 2.3.7.11 and releases between the tested four.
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

| Operation | Path (relative to `/dna/intent/api`) | 2.3.7.9 | 2.3.7.11 | 3.1.6 | 3.2.3 |
|-----------|--------------------------------------|:-------:|:--------:|:-----:|:-----:|
| Projects (paged) | `v2/template-programmer/project` | yes | yes | yes | yes |
| Projects (fallback) | `v1/template-programmer/project` | yes | yes | yes | yes |
| Templates (paged, `offset` 1-based, `limit` up to 500) | `v2/template-programmer/template?projectId=` | yes | yes | yes | yes |
| Templates (fallback, whole list) | `v1/template-programmer/template?projectId=` | yes | yes | yes | yes |
| Template with body and parameters | `v1/template-programmer/template/{templateId}?latestVersion=true` | yes | yes | yes | yes |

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

Verified only against the published API descriptions of the four releases and
mocked tests per release (2.3.7.9, 2.3.7.11, 3.1.6, 3.2.3); nothing here was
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
   behave as on 2.3.7.9 and print one warning.
2. **Registry.** `catalyst_endpoints.OPERATIONS` lists, per operation, an ordered
   list of variants with `since` (first release that has the path) and `until`
   (first release without it). Variants outside the release are dropped.
3. **Shapes.** Alternate paths return other bodies. `catalyst_shapes` converts
   them to the shape the tools read (task objects, site records, building update
   bodies), so tool code does not branch on release.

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

1. Add it to `SUPPORTED_RELEASES` in `catalyst_versions.py`.
2. Compare its API description with the previous release (paths and methods are
   enough to start) and adjust `since` and `until` on affected variants.
3. Add the release to `RELEASES` in `tests/test_api_versions.py`.

## Adding an endpoint

1. Add an `Operation` entry to `OPERATIONS` with every known path and range.
2. If an alternate returns another body, add an adapter in `catalyst_shapes.py`
   and name it in the variant's `shape`.
3. Call it with `controller.endpoint(name, **path_params)`, or with
   `call_variants` when it has alternates.
4. Test with a mocked response per release.
