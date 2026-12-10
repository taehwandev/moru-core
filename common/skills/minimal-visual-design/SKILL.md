---
name: minimal-visual-design
description: "Minimal Visual Design: Concrete defaults for a quiet, refined interface."
keyflow_id: sys_common_minimal_visual_design_md_skill
status: review
type: ai-generated
required_contract: core
metadata:
  internal: true
---

# Minimal Visual Design

Mandatory baseline for every screen, landing page, product story, or
component an agent builds, restyles, or polishes on Web, iOS, Android Compose,
Flutter, KMP, or Desktop/Application surfaces. It is not opt-in polish: the
result must not look AI-generated or developer-default. Do not use it to decide
token or component ownership; that is `common/skills/design-system/SKILL.md`.
A repository's design system, brand guide, or Figma source wins on tokens,
colors, and type; `## Generic Tells`, `## Padding And Insets`, and the detail
pass below still apply on top of it.

## Read

Open `references/current-guidance.md` for the cross-platform visual baseline and
micro-detail rules:

- `## Direction` before the first visual decision.
- `## Padding And Insets` before styling any surface (card, button, badge,
  input, row, dialog, page): it holds the padding defaults and the owner rules.
- `## Typography`, `## Space And Layout`, `## Color`, `## Depth And Edges`,
  `## Motion`, and `## Micro-Detail & Interaction Craft` for the matching
  decision.
- `## Product & Scrollytelling Stages`, `## Scaled UI & Interactive Proof`, and
  `## System Architecture & Product Cards` when building landing pages,
  sticky canvas stories, or embedded product showcases.
- `## Generic Tells` and `## Detail Pass` before reporting any UI work, to
  remove AI-looking defaults and padding, edge, and rhythm mismatches.
- `## Sources` for the evidence behind each rule.

Open `references/platform-craft-matrix.md` on demand and read **only the section
matching your active target platform** (`Web & React`, `iOS SwiftUI & UIKit`,
`Android Jetpack Compose`, `Flutter & KMP Compose Multiplatform`,
`Desktop Application & CLI`, or `Server, Python & API Contracts`) for native
recipes and falsifying checks.

## Process

1. Name the product, audience, and primary job in one line. Pick one quiet
   direction that follows from them, not from habit.
2. Before writing UI code, draft a compact system: one or two typefaces with
   type roles, a 4/8-based spacing scale, a tinted neutral ramp plus one
   accent, two shadow levels, one concentric radius family, and padding for
   each surface type from `## Padding And Insets`. Reuse the repository's
   tokens when they exist.
3. Lay out in grayscale. Build hierarchy with weight, color, and space before
   size; one primary element and one filled primary action per view. Give
   every surface its padding in the same edit that gives it a fill, border or
   shadow, and set the page gutter at the screen owner.
4. Apply the platform's micro-detail rules from
   `references/platform-craft-matrix.md`: tabular digits (`tabular-nums` /
   `.monospacedDigit()`) on changing numbers, concentric nested radii
   (`r_inner = max(0, r_outer - padding)`), baseline/cap-height icon alignment,
   single-owner safe-area/IME inset consumption, layout-stable skeletons, and
   actionable empty/error recovery states.
5. For product stories and landing pages, separate sticky canvas/3D stages from
   the reading column, keep scaled UI recreations above the legibility floor
   (`>= 0.55x` scale on desktop) with at least one real interactive affordance,
   and show system topology (`01 -> 02 -> 03`) before uniform spec cards.
6. Add the accent last, only on actions, selection, and status; derive its
   hue from the product or brand, not the indigo/violet default.
7. Remove every border, divider, badge, icon, and animation that carries no
   meaning, but keep the padding that frames content. Then check the result
   rendered, including the content-to-edge measurement.
8. Run the detail pass (`## Detail Pass` in the reference) on the rendered
   screen: padding parity between siblings, shared left edges, vertical
   rhythm, icon/text alignment, radius family, and state coverage. Every miss
   is a defect to fix before reporting, not a note.

## Do Not

- Do not reach for the framework default look: stacked cards with identical
  radius and shadow, a gradient hero, and bold text everywhere.
- Do not use pure black text, pure gray, or more than one saturated hue.
- Do not default the accent to indigo, violet, or purple; pick it from the
  brand or subject, or stay near-neutral, unless the user or brand asks for it.
- Do not separate every group with a border; use space or a background step.
- Do not paint a fill, border or shadow without inner padding, leave mobile
  content flush to the screen edge, or drop existing padding in a polish or
  refactor pass without saying so.
- Do not allow layout jitter on hover, async load, scrollbar appearance, or
  numeric updates, and do not put fixed heights on text containers that clip
  under Dynamic Type / `fontScale = 2.0` / `textScaler`.
- Do not consume `WindowInsets` / `safeArea` / keyboard padding at multiple
  nested levels or leave dead-end empty/error states without a next action.
- Do not shrink a desktop UI recreation below `0.5x` scale or lock an
  interactive-looking showcase behind passive `role="img"` wrappers.
- Do not place a sticky 3D/canvas focal subject directly behind unbacked body
  copy or omit chapter wayfinding on a multi-chapter scroll story.
- Do not animate frequent actions, use `transition: all`, or block input on
  an animation.
- Do not trade accessibility for minimalism: keep contrast, focus rings,
  labels, and hit targets (`>= 44pt` iOS / `>= 48dp` Android / `>= 24px`
  pointer).

## Stop If

- The repository already owns a design system or brand guide that conflicts:
  follow it for tokens and report the conflict; the generic-tell, padding, and
  detail-pass rules still apply.
- The request needs a bold, maximal, or brand-expressive direction: drop this
  card's restraint, but still remove generic tells and pass the detail pass.

## Verification

- View the rendered result in light and dark themes, at narrow and wide widths,
  and under large text scaling (`AX3`-`AX5`, `fontScale 2.0`, or `textScaler 2.0`)
  with long text. A code diff alone is not visual evidence; use
  `common/skills/ui-visual-verification/SKILL.md` for capture.
- Measure content-to-edge padding at narrow and wide widths with the check in
  `common/skills/ui-visual-verification/references/current-guidance.md`
  (`## Content-To-Edge Padding Check`); a stylesheet or modifier read is not
  proof.
- Run the target platform's falsifying checks from
  `references/platform-craft-matrix.md` (tabular numeral stability, single-owner
  inset/IME check, hit-target minimum, and empty/error recovery).
- Verify that scaled UI frames remain legible (`>= 0.55x` desktop scale) and
  their interactive controls respond to pointer and keyboard input.
- Walk `## Generic Tells` against the rendered screen and fix each hit; a
  remaining tell blocks the completion report.
- Walk `## Detail Pass` on the rendered screen; a remaining padding mismatch,
  misaligned edge, or off-scale value blocks the completion report.
- Check text contrast and visible focus on interactive elements.

## Report

State the direction chosen, the compact system (type, spacing, padding,
color, depth), the content-to-edge check result, how stage choreography or
interactive showcases were verified, which platform craft checks from
`references/platform-craft-matrix.md` were verified, which generic tells were
removed, and what was or was not rendered.
