---
keyflow_id: sys_common_figma_handoff_guidance
status: review
type: ai-generated
---

# Figma Handoff

Use when creating screen images, individual assets, component structure, and
implementation measurements from a Figma URL, or when implementing or auditing
UI from an already-produced handoff bundle. This procedure assumes no specific
AI product, external CLI checkout, or team-private path.

## Source Map

| Current work | Source to read |
|---|---|
| Bundle creation, CLI options, exit status | [tool contract](../../../../scripts/figma-handoff/README.md) |
| Interpreting `design-summary.json` measurements | [schema](../../../../scripts/figma-handoff/docs/design-summary-schema.md) |
| Implementing real UI from a handoff | [implementation playbook](implementation-guide.md) |
| Mapping values to Android, iOS, Web, or another UI stack | [platform mapping](platform-mapping.md) |
| Android implementation with Compose, Views, or a mixed UI | [Figma to Android](../../../../platforms/android/skills/figma-to-android/SKILL.md) |
| iOS implementation with SwiftUI, UIKit, or a mixed UI | [Figma to iOS](../../../../platforms/ios/skills/figma-to-ios/SKILL.md) |
| Web implementation and responsive/accessibility behavior | [Figma to Web](../../../../platforms/web/skills/figma-to-web/SKILL.md) |
| AIs without execution rights or with upload-only access | [AI execution modes](ai-execution-modes.md) |
| Adopting this canonical source in another team | [team adoption](team-adoption.md) |
| Judging pixel-fidelity claims and API limits | [fidelity and limits](../../../../scripts/figma-handoff/docs/fidelity-and-limits.md) |
| Tool changes, verification, live smoke | [verification harness](../../../../scripts/figma-handoff/docs/verification.md) |

Read only the rows you need. Creating a new bundle requires the tool contract.
An implementation request additionally requires the implementation playbook,
the general platform mapping, and the matching platform card when one is listed
above. Platform cards choose toolkit- or framework-specific guidance only after
inspecting the target repository; a platform name alone never implies Compose,
Views, SwiftUI, UIKit, or React. For Web, load the framework-neutral Figma-to-Web
card first and add React guidance only when the target actually uses React. For
an unlisted stack, use the general platform mapping and the target repository's
nearest instructions. Never route local run outputs as knowledge sources or
regression material.

## 1. Classify The Request And Execution Capability

Settle the current deliverable first:

- `handoff`: extract Figma information into a bundle and explain it.
- `implementation`: produce or receive a bundle and change real product UI.
- `audit`: compare an existing implementation against Figma evidence and
  report differences.
- `validation`: verify only the schema and coverage of an existing bundle.

Then confirm whether the current AI can use a shell, Python, the network, and
local files. Without execution capability, do not pretend a link alone
produced an extraction — follow the bundle-consumption path in
[AI execution modes](ai-execution-modes.md).

## 2. Resolve Only The In-Repo Tool

Find the skill and CLI inside this repository. Do not look for external
checkouts, sibling repositories, global installs, or environment-variable
fallback paths.

```bash
SKILL_DIR="<directory containing this reference>"
REPO_ROOT=$(git -C "$SKILL_DIR" rev-parse --show-toplevel)
HANDOFF_CLI="$REPO_ROOT/scripts/figma-handoff/figma-handoff.py"
```

If `HANDOFF_CLI` does not exist, report the incomplete checkout instead of
attempting an install.

## 3. Confirm The Target And Platform

For implementation or audit work, read the target repository's instructions
first and identify its existing UI technology, navigation, design tokens,
assets, accessibility, and test/preview rules. Signals such as Gradle,
Xcode/Swift Package, or `package.json` are candidates only; the user-named
platform and the nearest instructions win.

With no signal, or with several coexisting UI stacks, never default to Web
silently. Either produce only the handoff or confirm the implementation
target before changing anything.

## 4. Validate Inputs With A Dry Run

Prefer a URL containing a `node-id`. Before any real call, validate parsing
and output locations without a token:

```bash
python3 -B "$HANDOFF_CLI" \
  --url "<FIGMA_URL>" \
  --name "<bundle-name>" \
  --out "<workspace-controlled-output>" \
  --dry-run
```

Use `-B` for the canonical CLI and validator so imports do not write bytecode
into the tool checkout. The tool path and input URL are read operands; real
bundle writes belong to `--out` or the documented cwd default. Run from the
target task directory with an explicit output location. Executing the tool
does not require authoring its repository; unknown scripts/options and actual
protected output paths retain their normal permission and isolation checks.

A real call requires a token in an environment variable. Never accept a token
value in chat or command arguments; if absent, guide the user to the [CLI token
setup](../../../../scripts/figma-handoff/README.md#requirements-and-token-setup)
instructions. Enter the token through a hidden prompt or trusted secret
manager, verify only that the variable is set, and unset it after the run. A
token value must never appear in a repository, prompt, command argument, log,
output, or commit.

Dev Mode is not a prerequisite for the base bundle. Treat Variables metadata as
optional enrichment: an account-, plan-, or file-permission denial from
`/variables/local` becomes a warning, while node structure, renders, components,
styles, and authorized asset exports continue. Do not claim the live boundary
works merely because an environment variable exists; a live smoke also needs a
small node URL the token is authorized to read.

## 5. Produce The Bundle For The Purpose

Implementation requests that change imagery default to collecting individual
assets. For a copy-only change, extract the requested frame with
`--max-flow-depth 0` without `--export-assets`, then inspect the exact text node
and rendered context. Export assets or fetch linked states only when the
requested change requires them. This bounds collection without relaxing the
implementation and visual-verification requirements below.

```bash
python3 -B "$HANDOFF_CLI" \
  --url "<FIGMA_URL>" \
  --name "<bundle-name>" \
  --out "<workspace-controlled-output>" \
  --export-assets
```

When the request supplies separate frame URLs, first extract each named frame
with `--max-flow-depth 0`, then inspect `flowEdges` and `flowInteractions` across
the bundles. This pass discovers links but does not fetch their destinations.
Fetch a linked destination separately when the requested behavior depends on it
and it was not among the supplied frames. For a connected prototype journey,
omit the flag to use the CLI's default breadth-first traversal through depth 4.
Do not treat a depth-0 bundle as verification of a linked destination, and do
not expand every frame when only selected destinations are relevant.

Large SECTION splits, JSON-only runs, asset caps, and scale choices follow the
tool contract. Without `--out`, bundles land in `.figma-handoff-work/`, a
hidden workspace never added to Git. Create deliverable handoffs only in a
user-designated output location.

## 6. Interpret By Evidence Priority And Implement

Use `summary/design-summary.json` for exact measurements,
`design-handoff.md` for the human-readable overview, `raw/nodes.json` for
precise conversions and gap recovery, and `frames/` for visual comparison, in
that order. Never estimate measurements from `design-handoff.md` or the
full-frame PNG alone. This applies to a value already stated as correct by a
teammate, a prior session, or an existing comment in the target code, not only
to a value the implementing AI would otherwise guess: re-check it against the
node's actual field in `design-summary.json` before relying on it.

For an implementation request, do not stop at bundle creation. Build reusable
units from `components` and `componentBlueprints`, and land the individual
assets from `assetInventory` and `assetCandidates[].assetPath` into the target
repository by relative path. Never embed the full-frame image as the screen
implementation.

When the request replaces an existing dummy or placeholder UI, treat its
visuals as provisional. Map every visible region in the requested Figma state
to the existing screen owner, including copy, imagery, icons, layout, and
decoration. Replace unmatched placeholder visuals rather than retaining them
or adding a second screen beside them. Preserve real navigation, data, and
state behavior unless the request or an accepted product source changes it.

States absent from Figma — loading, empty, error, validation, dark mode,
responsive, accessibility — follow the target product's sources and existing
patterns, and are reported separately as `Missing State`.

### 6-1. Hard Gates — Violations Fail The Handoff

These are gates, not advice. Do not report an implementation that breaks one.

1. **A node with `visible: false` or `opacity: 0` does not exist.** Check the
   node's `visible` field (absent means visible) before implementing it, and
   cross-check against the rendered frame image in `frames/` — a node's
   presence in `layoutNodes` is not on its own proof it should be implemented.
   For schema v4 bundles, start from
   `implementationInventory.renderedNodeIds` and treat every entry in
   `excludedNodes` as a hard negative, including descendants excluded by a
   hidden or zero-opacity ancestor.
2. **An INSTANCE box size is not the glyph size.** Draw an icon at its inner
   VECTOR size, not the component box. `Icon/Plus2` at 20x20 wrapping a 16x16
   vector is a 16dp icon.
3. **Confirm the vertical extent of every background band by scanning a column
   of the rendered frame.** A `fill` on a `Header` node does not prove the band
   covers that header. Establish where the panel starts and ends from pixels.
4. **Compute overhang from `absoluteBoundingBox` differences.** When a child
   crosses its parent's right or bottom edge, carry that delta as an offset.
   Alignment alone produces a flush edge that does not match the design.
5. **Keep design copy verbatim, but repair an obvious typo or truncation and
   report it as a mismatch.**
6. **Treat each rendered state as an allowlist for visible interactive
   affordances.** Before coding, inventory the visible controls in every
   requested frame or state. Then compare in both directions: every visible
   design control must be represented, and every visible implementation
   control, callback, or emitted action must cite either the exact visible
   Figma node/state or an explicit accepted product source. A hidden node, an
   entry in `layoutNodes`, an asset name, a neighboring screen, a reusable
   component default, or an implementation-created action is not source
   evidence. An unmatched implementation item is excess UI; remove it or stop
   for clarification.
7. **Component reuse may not widen the requested surface.** Reuse tokens,
   styling primitives, and assets only when the resulting component can omit
   every slot and interaction absent from the requested frame. Do not inherit
   another screen's leading or trailing control, menu, filter, badge, callback,
   or state merely because its container looks similar. If the reusable unit
   cannot render the exact requested surface, compose a feature-local unit or
   stop before changing the shared component.
8. **Do not turn implementation assumptions into product evidence.** A
   behavior absent from the user request, rendered frames, prototype
   interactions, and accepted product/spec sources remains unresolved. Record
   it as a `Missing State` or open decision; do not add it to a PRD, acceptance
   criterion, callback contract, or test after implementation to justify the
   implementation retroactively.
9. **Figma completion requires negative evidence for excess UI.** Capture each
   implemented full-frame state and compare it side by side or by overlay with
   the exact reference. Compare visible content and decoration as well as
   controls; account for missing design regions and leftover placeholder
   regions. Record the implementation-to-source inventory for visible controls
   and emitted actions, with zero unmatched items. If the production route is
   not wired, a state cannot be captured, or a mismatch remains, visual
   verification is incomplete. Previews, builds, unit tests, source-text
   assertions, and summary measurements do not replace this evidence.
10. **A semantic token name is not paint evidence.** For each rendered node,
    compare the complete `renderedPaints` fill/stroke/background stack — solid
    alpha or every gradient stop and handle — with the implementation output. A
    nearby theme token is acceptable only when it reproduces that stack;
    otherwise use an approved local value or stop for a design-system decision.
11. **A visually condition-dependent element needs a matching state field, not
    a hardcoded token.** When Figma shows an interactive element with more
    than one appearance for different conditions — component variant
    properties, or a distinguishable state frame such as an initial/empty
    state — check whether the target design system already exposes a token
    set for that condition (for example a `disabled` variant next to
    `primary`). If it does, the screen model must carry the field that
    selects between them. Rendering only the active/default token regardless
    of the driving condition is a Missing State, not a completed
    implementation, even when no node is hidden and no extra control was
    added.

### 6-1-1. Common Rationalizations

| Rationalization | Required response |
|---|---|
| "The node appears in `layoutNodes`, so Figma must want it." | Check `visible`, opacity, and the rendered state. Listed-but-hidden is excluded. |
| "A similar screen already has this trailing control." | Similarity authorizes token or asset reuse only; omit every control and action not evidenced in this design. |
| "Adding the callback now will make the screen future-proof." | A callback is product behavior. Remove it unless the request, visible/prototype evidence, or an accepted product source requires it. |
| "We can document the inferred behavior in the PRD afterward." | An implementation-authored document cannot retroactively become evidence for its own assumption. Restore the independent source or stop for a decision. |
| "Preview and unit tests passed, so the design is verified." | Require the full-frame state comparison and the zero-unmatched implementation inventory. |
| "The button always uses the active/primary color; nothing in the request called for a disabled look." | Check whether Figma renders the same element differently under different conditions. If it does and the design system already has the matching token (e.g. `disabled`), the screen model needs the field that drives it — a single hardcoded token is a Missing State. |

### 6-2. Scope Gate — Change The Requested Screen, Not Its Neighbors

**A new screen and a replacement of the same screen's dummy UI are different
tasks.** For a replacement, changing the existing screen's owning files is
expected; an existing file in the diff is not itself a reason to stop.

- Another screen's design remains a separate specification. Do not reuse or
  modify its shared component merely because the screens look alike.
- Identify the requested screen's owning files and the callers of any shared
  component before editing. Keep unrelated screens' appearance and behavior
  intact; use a screen-local component when shared edits would widen scope.
- Do not leave placeholder copy, assets, or layout in the requested state just
  because the old screen already renders or its interactions work.
- Ask only when the requested replacement cannot be scoped without changing an
  unrelated screen or when product behavior is genuinely unresolved.

## 7. Verify And Report

For a newly produced bundle, check the CLI-recorded warnings and validate the
summary with the installed Moru launcher.

```text
<MORU_LAUNCHER> figma-validate "<bundle>/summary/design-summary.json"
```

When real UI changed, add the target repository's approved build, test,
preview, or screenshot-comparison procedure. Never claim pixel equality
without comparing the Figma reference against an implementation screenshot.

Include in the completion report:

- Processing mode and target platform/UI stack
- Bundle or input handoff location
- What was actually implemented and verified
- Visible-control/action provenance, including any unmatched design or
  implementation items
- Warnings, missing assets, API limits, and Missing States
- Verifications run and verifications not run

## Completion Conditions

- Executable code, validator, schema, and procedure all use in-repo sources.
- No token appears in documents, outputs, or logs, and signed render URLs are
  not repeated into logs. An `--include-image-fills` URL map is sensitive
  short-lived `raw/` output.
- The measurement source of truth and the visual reference keep separate
  roles.
- Every visible implementation control and emitted action has direct source
  provenance, and the bidirectional comparison has no unmatched excess UI.
- An implementation request ends with real structure, style, and individual
  assets landed plus target-repository verification.
- An AI without execution capability can still interpret an existing bundle
  without overstating what it did.
