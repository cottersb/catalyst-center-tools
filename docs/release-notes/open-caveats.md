# Open caveats

Living list of known limitations for beta builds. Each release note’s
**Open Caveats** section should start from this file. When a cut fixes an
item, move it to that release’s **Resolved Caveats** and remove it here.

Prefer GitHub issue ids when one exists. Keep wording opsec-safe.

| ID | Description | Notes |
|----|-------------|-------|
| — | GitHub Releases remain **pre-release / beta**; behavior and CLI surface may still change between cuts. | Process |
| — | Some Intent API calls can return controller-side errors or empty payloads for settings that the UI shows differently; audits report those cells as errors or N/A rather than inventing values. | Settings / site audit |
| — | Telemetry platform failures that the tools recognize as non-comparable (for example certain controller error codes) are treated as N/A for match checks. | Settings audit |
| — | Template naming-standard **violation flagging** is off by default (`ignore`); site-code stripping for matching and rename pairing still runs. Enable flagging via `template_naming` in the audit config when needed. | Template audit |
| — | PoE report field layout on untested Catalyst Center patches may differ from path-checked milestones; see `docs/api-compatibility.md`. | Power report |
| — | Live controller behavior beyond published API path checks is not fully verified in CI (unit tests use HTTP mocks). | Testing |

Add new rows as issues are confirmed. Do not invent a separate CSCxx scheme
unless the project adopts one later.
