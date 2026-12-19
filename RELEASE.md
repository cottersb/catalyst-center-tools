# Releases

Official GitHub Releases for catalyst-center-tools. Naming follows Cisco-style
three-field stamps so it sits naturally next to Catalyst Center / IOS
workflows.

## Version naming (YY.MM.N)

Three fields, **no** `v` prefix, no separate feature/maintenance trains:

| Field | Meaning |
|-------|---------|
| **YY** | Calendar year of the cut (two digits) |
| **MM** | Calendar month of the cut |
| **N** | Sequence within that month (starts at **1**) |

Rules:

- **Same month, another publish** (features or fixes): bump only **N**
  (`26.12.1` → `26.12.2` → …). N means “Nth publish this month,” not a rebuild
  train.
- **When YY / MM change:** use the calendar date of the publish. Crossing into
  January bumps year and month together (`26.12.3` then next cut `27.01.1`).
  Do not keep an old year on a January fix; the stamp is when we shipped.
- **Git tag and Release name:** exactly `26.12.1` (never `v26.12.1`).
- **Title:** same as the tag (`26.12.1`).
- **Latest release:** publish as the GitHub **latest** Release (leave
  “Set as a pre-release” unchecked).

The live version string lives in the `VERSION` file at the repo root (read by
`app_version.py` and `--version` on the CLIs / menu). Update `VERSION` in the
same change that prepares the cut so the tagged commit matches the tag.

Out of scope for now: SemVer `0.x.y`, letter suffixes, or mapping to Catalyst
Center / IOS XE trains.

## Artifact

Attach the post-merge **`catalyst-center-tools.tar.gz`** built from the tagged
commit on the ThinkPad checkout (`scripts/build_tarball.sh` via the
`post-merge` hook after `git pull --ff-only`). Only git-tracked files are
archived; secrets and local data never enter the tarball.

Operators extract the archive and run `python <script>.py` from the folder
(Python 3.8+, with `requests` and `openpyxl` already available). No install
step.

## Release notes (Cisco-style)

Each cut has an in-repo note at `docs/release-notes/YY.MM.N.md` and the same
sections on the GitHub Release body. Copy from
`docs/release-notes/TEMPLATE.md`:

1. **Introduction** — version, supported Python, how to run from the tarball.
2. **New Features** — user-facing additions since the last release.
3. **Changes** — behavior or CLI changes that are not brand-new features
   (omit if empty).
4. **Resolved Caveats** — bugs/limitations fixed in this release (prefer
   GitHub issue ids such as `#30`).
5. **Open Caveats** — known issues still present.
6. **Compatibility** — min Python; expected packages; generic Catalyst Center /
   Intent notes (see also `docs/api-compatibility.md`).

Keep wording opsec-safe: no customer, site, or deployment detail.

Maintain `docs/release-notes/open-caveats.md` between cuts so the next release
is mostly copy-forward, then move fixed items into **Resolved Caveats**.

## Yearly feature consolidation

Per-release notes under `docs/release-notes/YY.MM.N.md` (and on GitHub) stay
forever. They are never the only place a feature lives.

On **year transition** (last `26.*` cut → first `27.01.1`):

1. Keep every individual release note file as historical record.
2. Publish or update a year rollup (`docs/features/YY.md`) that consolidates
   **New Features** (and notable Changes) from all `YY.*.*` notes.
3. Link each rollup bullet back to the originating `YY.MM.N` note.
4. Keep `docs/FEATURES.md` as a TOC that points at each year’s rollup.

Goal: cut-by-cut trail plus a year-stable feature index.

## Cadence

- Cut when user-facing work is worth redistributing, or batch mid/late month.
- Hotfix in the same month → bump only **N**; notes focus on Resolved
  Caveats for that patch.

## Cut checklist

Do **not** tag or publish until the release PR has merged and publishing is
explicitly approved.

1. [ ] Merge the release-prep change (notes + `VERSION` bump) to `main`.
2. [ ] Confirm `VERSION` on `main` equals the intended tag (`YY.MM.N`).
3. [ ] On the ThinkPad checkout: `git pull --ff-only` so `post-merge` rebuilds
      `catalyst-center-tools.tar.gz` from that commit.
4. [ ] Verify the tarball: extract to a temp dir, `python menu.py --version`,
      smoke a `--help` on a tool.
5. [ ] Create annotated tag **without** a `v` prefix:
      `git tag -a YY.MM.N -m "YY.MM.N"` and push the tag.
6. [ ] Create a GitHub **latest** Release named `YY.MM.N`, title `YY.MM.N`
      (leave “Set as a pre-release” unchecked), paste the body from
      `docs/release-notes/YY.MM.N.md`.
7. [ ] Attach `catalyst-center-tools.tar.gz` built from the tagged commit.
8. [ ] Update `docs/release-notes/open-caveats.md` if anything was resolved or
      newly known.
9. [ ] On year roll (`YY` change): write/update `docs/features/<prevYY>.md` and
      link it from `docs/FEATURES.md`.
