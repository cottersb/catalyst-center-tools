# YY.MM.N

Copy this file to `YY.MM.N.md` for each cut. Paste the same sections into the
GitHub Release body. Keep wording opsec-safe (no customer, site, or deployment
detail). Prefer GitHub issue ids (`#30`) for caveats.

Publish as the GitHub **latest** Release. Title matches the tag (`YY.MM.N`).
Leave “Set as a pre-release” unchecked.

## Introduction

catalyst-center-tools **YY.MM.N** — command-line utilities for the Cisco
Catalyst Center Intent API.

- Python **3.8+**
- Runtime packages expected in the environment: `requests`, `openpyxl`
- Extract `catalyst-center-tools.tar.gz` and run from the folder:
  `python menu.py` or `python <script>.py` (no install step)

## New Features

- …

## Changes

- … _(omit this section if empty)_

## Resolved Caveats

| ID | Description |
|----|-------------|
| #… | … |

_(Omit the table if none.)_

## Open Caveats

Copy forward from [open-caveats.md](open-caveats.md), then drop anything moved
to Resolved above. Summarize here for the Release body; keep the living list
updated after publish.

- …

## Compatibility

- Minimum Python: 3.8
- Packages: `requests`, `openpyxl` (plus the standard library)
- Catalyst Center: Intent API support for releases **2.3.7.9 and above**
  (path-checked milestones 2.3.7.9, 3.1.6, 3.2.3). See
  [api-compatibility.md](../api-compatibility.md).
