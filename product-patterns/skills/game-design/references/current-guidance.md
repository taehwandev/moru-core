---
keyflow_id: sys_product_patterns_game_design
status: review
type: ai-generated
---

# Game Design

Small rules for deciding what a game should be and finding out whether it
works. They are heuristics: when one conflicts with the game's stated goal,
the goal wins.

## Evidence Labels

Label every claim about play:

- `observed`: a person played and someone watched; say who and which build.
- `reported`: someone relayed another player's reaction; treat it as a lead.
- `calculated`: from a script or formula; keep the inputs.
- `assumed`: a guess by the user or agent; name how to check it.

An agent walking through the rules, or a simulated player, is `calculated` or
`assumed`, never a playtest. Do not settle a decision on an `assumed` claim.

## 1. Experience First

Write one sentence: who, in what situation, repeats which action, and feels
what. "A fun game" does not count. Pick one main kind of fun and at most two
supporting ones. Name who the game is not for and what it will not include.

Work backwards: feeling, then the play that produces it, then the rules that
produce that play. Only rules and presentation can be changed directly.

## 2. Close The Rules

Follow the rules exactly as written, or as coded with `file:line`, without
filling gaps from common sense. Look for:

- missing setup, turn order, outcome or tie handling;
- dead ends: no legal action, empty resource, full board, no ending;
- words two people would read differently;
- a repeated action or resource loop that always wins;
- feedback loops: one that helps the leader ends games early, one that helps
  the trailing player prolongs them. Decide whether each is wanted.

Give the exact sequence that reaches each defect; without one it is only a
suspicion. When code and design notes disagree, ask which is intended.

## 3. Prototype The Riskiest Assumption

Ask one question, and write what would answer yes and no before building.

- Choices, resources, turn order: paper or cards.
- Probability, growth, economy: a table or small simulation.
- Timing, control and game feel: a small code prototype with plain shapes.
  Paper cannot answer these.

Remove every rule, screen, sound and asset the question does not need. Then
the user continues, revises or drops the idea; if repeated changes to the core
show no spark, recommend dropping it early.

## 4. Meaningful Choices And Balance

- A choice is weak when every option gives the same result, one option is
  always right, or the player has nothing to judge by. Differentiate or remove
  it, add a cost or automate it, or show the missing information.
- To call a choice interesting, name two situations with different answers.
- Say which balance is off: difficulty, starting conditions, strategies or
  individual elements. Do not tune numbers while the core is still changing.
- Popular does not mean strongest; compare use with win rate.
- If a value is wrong by an unknown amount, try double or half in a test
  build, never directly in a live game.

## 5. Change One Thing

For each change, state the problem and its label, the suspected rule, the
value now and after, the expected effect and side effect, what would disprove
it, and how to undo it. Test one change at a time; closing rule gaps may be
batched because the game cannot be tested without them.

## 6. Watch People Play

- Give each test one goal: fun, bugs, balance, usability or first impression.
- Move from yourself to friends, then skilled players, then strangers.
- Watch rather than explain. Answer a question with "what would you do if I
  were not here?" before helping.
- Look for hesitation, repeated mistakes, lost attention and an unprompted
  replay. Ask what they struggled over, not only whether it was fun.
- Split notes into facts, interpretations and suggestions. Look for the
  problem behind a suggestion instead of building it as asked.
- Report counts ("2 of 3"), not percentages of all players. Record what
  worked, so a fix does not remove it.

## 7. Diagnose A Weak Game

Pin down who felt what and when. List at least two causes and what else would
be true if each were right, then check that in code, logs or play.

| Symptom | Check first |
| --- | --- |
| Decided too early | loop that helps the leader |
| Drags on | loop that helps the trailing player, weak ending |
| Everyone picks the same thing | dominant option, or only that one is visible |
| Quits at the start | hard to learn, core action too far away |
| Quits in the middle | nothing new to learn, difficulty jump |
| Same mistake repeats | interface contradicts what players expect |

If the cause is a bug, performance or input delay, fix that before changing
the design. Prefer removing a rule or changing a number over adding a system.

## Short Digital Games

These rules are Moru Core additions, not from the source course. Use them for
short casual games such as one-tap timing games.

- Reach the core action within seconds; teach through the first attempt
  rather than a text screen.
- Show a response to input on the next frame. Judge timing against what the
  player saw and heard, and make near misses readable.
- Make failure explain itself, then offer restart in one input, without a
  forced wait.
- Raise one difficulty variable at a time and give a short rest after a peak.
- Prove the feel with plain shapes first. Effects, sound and haptics should
  confirm the result, not hide it, and need a reduced-motion or mute path.
- Check on a real target device at its real frame rate.

## Source And License

Sections 1 to 7 and the evidence labels are condensed, translated and adapted
from:

- Ian Schreiber, [Game Design Concepts](https://gamedesignconcepts.wordpress.com/)
  (2009), licensed under
  [CC BY 3.0 US](https://creativecommons.org/licenses/by/3.0/us/);
- its [web-accessible edition](https://doctor-g.github.io/game-design-concepts/);
- the [Korean edition and derived skills](https://github.com/bear2u/Game-design-concert-docs)
  by bear2u, under the same license.

Changes: eight Korean skills were reduced to one English card; story, blind
test kits, document templates and scripts were left out; and the short digital
games section was added. The adapted material stays under CC BY 3.0 US. The
original author and editors have not reviewed or endorsed it.
