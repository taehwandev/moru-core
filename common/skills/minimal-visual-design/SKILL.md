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

Mandatory for every screen, page, or component an agent builds, restyles, or
polishes on any UI platform: the result must not look AI-generated or
developer-default. Token and component ownership belong to
`common/skills/design-system/SKILL.md`. A repository's design system, brand
guide, or Figma source wins on tokens, color, and type; `## Generic Tells` and
`## Padding And Insets` still apply.

## Read

Open `references/current-guidance.md` only for the section a decision needs:

- `## Direction` before the first visual decision.
- `## Padding And Insets` before styling any surface (card, button, badge,
  input, row, dialog, page).
- `## Typography`, `## Space And Layout`, `## Color`, `## Depth And Edges`,
  `## Motion`, `## Micro-Detail & Interaction Craft` for the matching decision.
- `## Product & Scrollytelling Stages`, `## Scaled UI & Interactive Proof`,
  `## System Architecture & Product Cards` for landing pages, sticky canvas
  stories, or product showcases.
- `## Generic Tells` before reporting any UI work.

Open only the active platform's section of `references/platform-craft-matrix.md`
for native recipes and falsifying checks.

## Process

1. Name the product, audience, and primary job in one line; pick one quiet
   direction from them, not from habit.
2. Draft a compact system before UI code: one or two typefaces, a 4/8 spacing
   scale, a tinted neutral ramp plus one accent, two shadow levels, one
   concentric radius family, one padding value per surface type. Reuse repo
   tokens when they exist.
3. Lay out in grayscale. Build hierarchy with weight, color, and space before
   size; one primary element and one filled primary action per view. Pad every
   surface in the same edit that paints it; set the page gutter at the screen
   owner.
4. Apply the platform micro-detail rules: tabular digits on changing numbers,
   concentric nested radii, cap-height icon alignment, single-owner safe-area
   and IME insets, layout-stable skeletons, actionable empty/error states.
5. For product stories, separate sticky canvas/3D stages from the reading
   column, keep scaled UI recreations `>= 0.55x` with one real interactive
   affordance, and show system topology before uniform spec cards.
6. Add the accent last, only on actions, selection, and status.
7. Remove borders, dividers, badges, icons, and animations that carry no
   meaning, never the padding that frames content.

## Do Not

- Do not use pure black text, pure gray, or more than one saturated hue, and
  do not default the accent to indigo, violet, or purple.
- Do not separate every group with a border; use space or a background step.
- Do not paint a fill, border, or shadow without inner padding, give
  same-type siblings different insets, leave mobile content flush to the
  screen edge, or silently drop padding in a polish or refactor.
- Do not allow layout jitter on hover, async load, scrollbar, or numeric
  updates, or fix the height of text containers that clip under large text.
- Do not consume safe-area or keyboard insets at more than one level.
- Do not place a sticky 3D/canvas subject behind unbacked body copy or omit
  chapter wayfinding on a multi-chapter scroll story.
- Do not animate frequent actions, use `transition: all`, or block input on
  an animation.
- Do not trade accessibility for minimalism: keep contrast, focus rings,
  labels, and hit targets (`>= 44pt` iOS / `>= 48dp` Android / `>= 24px`
  pointer).

## Stop If

- A repository design system or brand guide conflicts: follow it for tokens
  and report the conflict.
- The request needs a bold or brand-expressive direction: drop the restraint,
  keep the generic-tell and padding rules.

## Verification

- View the rendered result in light and dark, narrow and wide, and at large
  text scale with long text; a code diff is not visual evidence (capture per
  `common/skills/ui-visual-verification/SKILL.md`).
- Measure content-to-edge padding and same-type padding parity on the
  rendered screen (`## Content-To-Edge Padding Check` in
  `common/skills/ui-visual-verification/references/current-guidance.md`).
- Run the active platform's falsifying checks from
  `references/platform-craft-matrix.md`.
- Walk `## Generic Tells`; a remaining tell blocks the completion report.

## Report

State the direction, the compact system (type, spacing, padding, color,
depth), the padding check result, which platform checks and generic tells
were verified, and what was or was not rendered.
