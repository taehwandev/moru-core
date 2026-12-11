---
keyflow_id: audit_skillspector_2026_12_11
status: draft
type: ai-generated
---

# Moru Core skill security rescan — 11 December 2026

SkillSpector returned JSON for all **172 tracked bundles** at local `main`
`9594f643a8f6071f7b328d5f59eb7525b40fe243`. It completed analysis of 109
bundles and reported partial analysis for 63. Source review of the priority
findings left one supply-chain policy issue and six scanner coverage gaps open.

## Source and method

| Input | Recorded value |
| --- | --- |
| Scanner | NVIDIA SkillSpector 2.12.0, commit `d7338f58200a9ae2a24810cee08911ab68b107a7` |
| Environment | Fresh Python 3.12.12 virtual environment built with the pinned scanner's frozen lockfile |
| Inventory | Each tracked `SKILL.md` identifies one bundle. SHA-256 binds all tracked files in each bundle to the scanned bytes |
| Execution | One scan per bundle, four concurrent local processes, zero LLM calls, zero user suppressions |
| Process results | Exit 0 for 31 runs and exit 1 for 141 runs. All reports parsed and reported successful execution |
| Finding counts | 682 scanner records both before and after the scanner's built-in filtering |

Exit 1 is the configured result for findings or incomplete analysis. Reproduce
each scan with the pinned scanner in the recorded Python environment.

```sh
skillspector scan <SKILL_DIRECTORY> --no-llm --fail-on-findings \
  --fail-on-incomplete --format json --output <REPORT_JSON>
```

[Inventory](inventory.json) records repository-relative source paths and file
hashes. [Summary](summary.json) records per-bundle process results, coverage,
recommendation and raw report hash. [Findings](findings.json) retains all raw
finding records with local paths redacted. [Triage](triage.json) records
dispositions, source hashes and supporting context. Original JSON, process
logs and receipts are retained in a local evidence folder.

## Comparison with 26 October

| Metric | [26 Oct](../skillspector-2026-10-26/README.md) | 11 Dec | Change |
| --- | ---: | ---: | ---: |
| Bundles | 168 | 172 | +4 |
| Raw finding records | 652 | 682 | +30 |
| HIGH records | 39 | 44 | +5 |
| SAFE | 97 | 96 | −1 |
| CAUTION | 66 | 69 | +3 |
| DO_NOT_INSTALL | 5 | 7 | +2 |
| Complete analysis | 112 | 109 | −3 |
| Partial analysis | 56 | 63 | +7 |

The four added bundles are `blender-asset-pipeline`, `delegated-lab-workflow`,
`project-lead` and `web-3d-interaction`. No previously inventoried bundle
disappeared. Among existing bundles, `branch-cleanup` moved to SAFE,
`web-design-system` and `ambiguity-gate` moved to CAUTION, and
`swift-code-structure` and `swift-design-system` moved to DO_NOT_INSTALL.

## Source review

The priority set contains 70 distinct records. It includes every finding in a
DO_NOT_INSTALL bundle, all seven new HIGH findings, and all AE1 and RP1 follow-up
records. Newness compares the bundle, rule, source file, severity and match
fingerprint to the October findings, keeping duplicate match counts and
preferring exact IDs. Four of the seven new HIGH records concern scanner
coverage. The three new YARA metadata records match the ordinary titles
`Design System:`, `Swift Design System:` and `Web Design System:` inside
frontmatter descriptions. No source evidence of tool metadata poisoning was
found for those three records.

| DO_NOT_INSTALL bundle | Score | Source disposition |
| --- | ---: | --- |
| `ui-visual-verification` | 57 | Bundled guide hits a static parser limit. Other matches are internal references |
| `agent-bootstrap` | 61 | Scoped configuration guidance explains the HIGH matches. Two mutable-package fallback references remain open |
| `agent-runtime-integration` | 100 | Configuration, approval and maintenance passages describe bounded runtime management. The write-isolation guide remains partially analyzed |
| `ios-security` | 65 | Keychain storage, credential telemetry prohibitions and failure tests explain the HIGH matches |
| `swift-code-structure` | 59 | Two references to one package-boundary guide hit a static parser limit |
| `swift-design-system` | 59 | The title triggered the YARA heuristic. The referenced guide retains a static parser gap |
| `growth-conversion-optimization` | 54 | The override phrase is a quoted example in guidance that prohibits prompt injection |

Across the 70 priority records, 29 are resolved literal internal references,
28 have contextual dispositions, 11 are scanner coverage warnings and 2
concern the version-unpinned fallback. The full artifact records 525 resolved
literal internal references, including those 29. For 116 other records the
raw scan is the only disposition. These counts preserve the scanner's original
recommendations and severities.

## What remains open

- **Supply-chain policy.** Both RP1 records point to the missing-binary
  VibeGuard fallback in `agent-bootstrap`. The fallback selects a package via
  the mutable `latest` tag. The installed binary is preferred, but the fallback
  remains version-unpinned.
- **Scanner coverage.** Eleven AE1 records point to six referenced files.
  The static parser hits span limits in `ui-visual-verification`,
  `verification-policy`, `swift-code-structure` and `swift-design-system`.
  The deterministic agent-snooping analyzer reports reconstruction gaps in
  `minimal-visual-design` and the `agent-runtime-integration` write-isolation
  guide. Source review preserves those gaps.
- **Bundle references.** The scanner recorded 141 `reference_missing`
  ledger entries. Its bundle-local scope can miss cross-bundle or runtime
  paths. The 63 partial bundles retain their individual coverage status and
  reason codes in the summary.

The scan used no paid API or LLM. SkillSpector's static dependency check can
query OSV with package coordinates and falls back when OSV is unavailable.
This run does not establish live OSV coverage. The report describes one source
snapshot and its static analysis limits.

Upstream scanner source is available at the
[pinned NVIDIA SkillSpector revision](https://github.com/NVIDIA/SkillSpector/tree/d7338f58200a9ae2a24810cee08911ab68b107a7).
