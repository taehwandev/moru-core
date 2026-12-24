---
name: game-design
description: "Game Design: Use when shaping, prototyping, balancing, playtesting or diagnosing a game's rules and feel, including 'why is this game not fun'. Not for rendering, engine or asset implementation, or for monetization and live operations."
keyflow_id: sys_product_patterns_game_design_skill
status: review
type: ai-generated
metadata:
  internal: true
---

# Game Design

Use for a new game idea, an unclear rule set, a paper or code prototype,
difficulty and balance, a playtest plan, or a built game that is not fun.
Leave engine, rendering and asset work to the platform and asset skills.

Read `references/current-guidance.md` before proposing rules or changes. It
carries the source attribution; keep that section when copying or adapting it.

## Process

1. Find the current state in the repo first: idea only, being built, or built
   with a symptom. Start at the matching section; do not run every step.
2. Settle one experience sentence with the user before judging any rule.
3. Test the riskiest assumption with the cheapest playable thing.
4. Change one rule at a time and say beforehand what would prove it wrong.
5. Let people's play decide fun; the agent checks rules and numbers only.

## Do Not

- Do not declare a game fun, or invent testers, quotes or play results.
- Do not create a design document set the project did not ask for.

## Stop If

- The intended experience is unknown and the user has not chosen one.
- The next decision depends on human play that has not happened. Hand over a
  playable build and what to watch for.

## Verification And Report

Report the experience sentence, the rule changed, evidence labelled as
observed, reported, calculated or assumed, and what still needs a person to
play.
