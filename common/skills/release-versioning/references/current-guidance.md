---
keyflow_id: sys_release_versioning
status: stable
type: human-reviewed-needed
---

# Release Versioning

Use when choosing, changing, reviewing, tagging, or documenting a release,
deployment, package, app, build, or artifact version.

## Default

Versioning is an artifact-local contract, but the weekly CalVer shape below is
fixed for every Moru project. Repos may differ only in the
[repo-local choices](#repo-local-choices) listed below.

- Use weekly CalVer `YY.WW.N` for app display versions, date-based release tags
  and operational artifacts.
- Use SemVer only for libraries, SDKs, APIs, plugins, generated clients, and
  packages where the repo explicitly declares compatibility expectations.
- Never default a new project or release to `0.1.0`.

## Weekly CalVer

```text
26.51.0   first release of ISO week 51 in 2026
26.51.1   second release that week
26.52.0   next week starts again at .0
27.01.0   first release of 2027's first ISO week
```

| Field | Rule | Computed by |
| --- | --- | --- |
| `YY` | Two-digit ISO 8601 week-based year | `date +%g`, Python `isocalendar().year % 100` |
| `WW` | ISO 8601 week number, always two digits (`01`-`53`) | `date +%V`, Python `isocalendar().week` |
| `N` | Release count in that week; `N` starts at `0` each week, without exception | highest published `N` of the week + 1, or `0` |

- `YY` and `WW` are computed automatically from the release time; never type
  them by hand. ISO weeks start on Monday and week `01` contains the year's
  first Thursday, so the last days of December can belong to the next
  week-year and the first days of January to the previous one. Use the ISO
  week-year for `YY`, not the calendar year.
- The release time is read in `Asia/Seoul` unless the repo-local contract pins
  another IANA timezone. Pin the same timezone in local tools and CI; never use
  a runner's default timezone.
- `N` starts at `0` each week. The first published release of a week is `.0`,
  never `.1`. Failed builds, failed deployments and unpublished artifacts do
  not advance `N`. `N` is never zero-padded.
- Do not use four-digit years: `2026.27.1` is wrong; use `26.27.1`.
- Git tags, package metadata (`Cargo.toml`, `package.json`, Homebrew
  `version`) and store display versions all use the same bare `YY.WW.N`, with
  no `v` prefix: tag `26.51.0`, not `v26.51.0`.
- Do not use months (`YY.MM.N`) or days in place of the ISO week.

## Repo-Local Choices

Only these may differ between repos. Each repo that ships versions documents
them in its own release instructions:

- artifact prefix: a repo releasing several artifacts may tag one of them
  with an artifact name such as `mobile-26.51.0`; `N` then counts that
  prefix's tags only. A `v` prefix is never one of these choices.
- release unit: what one `N` counts (published tag, store upload, production
  deployment) and whether releases are cut manually or per merge.
- timezone, when it is not `Asia/Seoul`.
- platform build numbers that stores require (for example `YYWWNN`), kept
  separate from the display version.
- a compatible representation when a SemVer-only tool rejects the zero-padded
  week (for example npm); the display version stays `YY.WW.N`.
- prerelease format, such as `26.21.0-rc.1`.

## Legacy Schemes

Existing published versions that differ from this contract (`v`-prefixed
tags, monthly `YY.MM.N`, day-based, unpadded weeks, or a weekly count starting
at `1`) stay
as published: never renumber them or move their tags. The repo documents its
current scheme as legacy. Moving it to this contract needs release owner
approval and a migration note covering existing tags, version ordering and
update clients; new versions must sort above the old ones.

## Rules

- Do not mix `YY.MM.N` and `YY.WW.N` for the same artifact.
- Do not infer month versus week from shape alone; read the repo-local contract.
- Decide whether the date comes from release cut, artifact publication, or
  production deployment, and keep that rule stable.
- Keep package version, tag, artifact name, release notes, and deployment record
  consistent.

### SemVer

Use `MAJOR.MINOR.PATCH` only where the repo declares compatibility
expectations: increment `MAJOR` for breaking changes, `MINOR` for
backward-compatible features and `PATCH` for backward-compatible fixes
(`2.4.7`, `2.5.0-rc.1`).

## Tag-Time Guards

When the repo tracks the build version in a version file or manifest, that
tracked file is the single source of truth. A release tag records a release
point; it never changes the build version. Run these guards, in order, before
creating a release tag, and block the tag when any guard fails:

1. Validate the tag against the scheme's strict format regex before any other
   check; this catches truncated or over-long versions such as `v3.1` or
   `3.1.0.0`.
2. Refuse computed bump arguments (`major`/`minor`/`patch`) at tag time.
   Version bumps happen only as a reviewed file-change commit before tagging;
   require the explicit version the tracked version source already carries.
3. Block the tag unless the tag version equals the tracked version at the
   target commit.
4. Monotonic guard: the new version must sort strictly above the latest
   existing tag under the scheme's ordering. Equal or lower is blocked to
   prevent version regressions in stores, package registries, and clients.

## Examples

```text
scheme: calver-weekly
pattern: YY.WW.N (ISO 8601 week-year and week, N from 0)
timezone: Asia/Seoul
tag and metadata: 26.51.0
release unit: published release tag
```

```text
scheme: semver (declared by the repo)
pattern: MAJOR.MINOR.PATCH
release unit: published package
example: 2.4.7
```

## Stop If

- The artifact, package, app display version, build number, tag, and deployment
  id are being treated as the same thing but the platform distinguishes them.
- A weekly version uses a four-digit year, a calendar year instead of the ISO
  week-year, a hand-typed or non-ISO week, a month, or starts a week at `.1`.
- Local tools and CI compute the week in different timezones.
- The repo already uses a different scheme and no migration approval exists.
- The version would collide with an existing tag, artifact, package, or
  deployment record.
- Tooling rejects the chosen version format.
