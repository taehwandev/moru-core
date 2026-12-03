---
name: human-authored-writing
description: "Human-Authored Writing: Use when drafting or editing user-facing prose, articles, essays, blog posts, release notes, READMEs, product/report copy, emails, or localized guides so the text reads like a thoughtful human author rather than generic AI output."
keyflow_id: sys_common_human_authored_writing_md_skill
status: stable
type: ai-generated
---

# Human-Authored Writing

Use when routed to `writing` (`editorial`) or `common/skills/human-authored-writing/SKILL.md`,
when drafting or rewriting articles, essays, blog posts, build logs, READMEs,
product/report pages, comparison tables, chart labels, or localized guides, or
when prose needs natural human voice, rhythm, and clarity.

## Draft-First Human Writing Flow

1. **Lock voice, audience, and a one-sentence thesis first.**
   - Read 2–3 nearby pages or author samples to match vocabulary level, sentence cadence, and register (for Korean articles/essays, keep plain declarative endings `~다/했다/이다` consistently once established; for talks or polite guides, keep `~합니다` consistently).
   - State the piece's core point in one concrete sentence: **who does what, why it matters, and what changes for the reader**.
2. **Write a complete, scene-led draft right away (Draft-First).**
   - Deliver a full, readable draft or rewritten section immediately so the author can read and react to real prose. Do **not** stop after a 2–3-line sample unless the genre, stance, or core thesis is genuinely undecided across incompatible directions.
   - Open long-form articles, essays, and experiment posts with a narrative title and a concrete work scene, lived observation, or testable expectation (`expectation → turn/surprise → concrete cause → decision`)—never with a dictionary definition ("X means...") or a defensive meta-disclaimer ("This is only a personal test...").
   - Lead with visible actors and concrete actions, not abstract nouns or internal runtime/CLI/validator/schema jargon. Put exact CLI flags or commands in parentheses or code blocks only where the reader runs them.
   - State data provenance in the body near the numbers: when numbers or analysis were produced by an AI (e.g., a lead session reading logs), say so right there, not only in a limits section.
3. **Reshape paragraphs holistically—never patch prose like a code diff.**
   - Good writing lives in rhythm and transitions between sentences. Freely restructure paragraphs, collapse mechanical bullet lists into flowing prose, vary sentence length, and rewrite more than one-third of a draft whenever natural flow requires it.
   - Update directly coupled passages on the same page in the same pass so headings, body paragraphs, and conclusions tell the same story. Surface separate out-of-scope sibling pages for confirmation.
4. **Read aloud for native phrasing, reader comprehension, and factual fidelity.**
   - In Korean, Japanese, and Chinese prose, translate concrete meaning into natural native developer phrasing—never word-for-word calques of internal English compound nouns.
   - Apply three structural anti-AI-rhetoric tests rather than relying on a fixed phrase blocklist: (1) **Spoken plausibility** — if you would never say a metaphor, reversal hook, or compressed noun aloud to a peer explaining your work, cut it; (2) **No contrived punchlines** — drop aphoristic symmetry, copywriting cadence, and dramatic one-liners in favor of plain cause-and-effect ("what was tried, what broke, what changed"); (3) **Concrete referent & consistent POV** — every verb/noun must make its exact subject obvious without guessing, metaphors are kept only when they clarify a concrete visual/mechanism (never to blur facts), and first-person work stays in first person instead of drifting into third-person report labels.
   - Never sacrifice natural phrasing or reader comprehension for abrupt shorthand compression. Keep the actors, conditions, and causal links a reader needs without private project context.
   - Preserve every factual commitment, number, quote, citation, and structural differentiator (placing the subject product first in comparisons and explaining *why* its mechanism solves the alternative's trade-off), and add no unsupported claim, qualifier, or author action.

## Fixing AI Phrasing Without Word Lists

Banning words does not work: a model that is told to avoid one word picks the next one in the same habit. Change how sentences are produced and checked instead.

- **Rewrite from facts, never swap words.** AI phrasing appears when existing prose is polished. For a flagged or suspect sentence, first write down the facts it must carry (who, did what, with what result), then write the sentence again from those facts the way you would tell a colleague. A synonym swap is not a fix.
- **Spoken version first.** Before keeping a paragraph, say what happened in plain speech without looking at the draft. Any phrase in the draft that is not in the spoken version must add a fact the spoken version lacks; otherwise use the spoken version.
- **Separate reader pass.** The writer cannot hear its own habits. After drafting, a different model or session that did not write the text reads it as the target reader and marks every sentence they would not say aloud or had to reread, with the reason. The writer rewrites each marked sentence from facts (above). Repeat until a pass marks nothing new.
- **Learn from the author's edits as patterns.** Before editing, read the author's own paragraphs and any author rewrites of earlier AI drafts. When the author flags a word, record the pattern behind it (e.g., "a physical action verb used for an abstract step"), not only the word, and give that pattern to every later pass and reader.
- **Delegation brief.** When handing prose to another model, require reading the author voice file and this skill in full, give the author's own samples, and state verified facts only—never phrase the lead's assumptions as facts the editor can copy into the post. Do not ask for a section or ending ("close with what you will try next") that the supplied facts cannot fill; the editor will invent its content.

## Read

- `references/current-guidance.md` for Before/After examples, Korean/English voice calibration, comparison layout rules, and the technical evidence ladder.
- `common/skills/writing-workspace/SKILL.md` when creating or publishing long-form blog posts, essays, or articles across draft and publish directories.

## Do Not

- Do not apply code-diff restrictions ("touch only the flagged line" or "never rewrite more than 1/3 of the text") when the user asks for natural human writing or a full rewrite.
- Do not invent personal anecdotes, unverified measurements, citations, or product claims to fake "human texture."

## Verification

- Read the finished draft aloud from the intended reader's perspective: confirm the one-sentence thesis holds from title to conclusion, register and voice stay consistent, and every fact, number, and command remains accurate.
- After any edit or delegated pass, checking numbers, links, and tables is not enough: run the separate reader pass and confirm no new claim, qualifier, or author action was added without source support.
