---
keyflow_id: sys_human_authored_writing
status: stable
type: human-reviewed-needed
---

# Human-Authored Writing

Use when drafting or editing user-facing prose, articles, essays, blog posts, build logs, READMEs, release notes, product/report copy, emails, or localized guides where the goal is natural human voice, clear judgment, and reader comprehension.

This card is for writing quality, voice fidelity, and clarity. It is not an instruction to deceive reviewers, bypass AI detectors, or evade disclosure rules where disclosure is required.

## Why Prose Is Not Code Patching (Draft-First Autonomy)

Code workflows minimize diff lines and touch only the failing span. Applying those habits to prose produces stiff, stitched-together paragraphs that sound like a template filling in blanks.

- **Write the full draft first, then iterate fast.** When the user's topic, genre, and target file or channel are clear, write or rewrite the complete piece immediately. Human writing is fastest to evaluate by reading a real draft and adjusting tone or emphasis in follow-up turns.
- **Ask before drafting only when the direction is genuinely open.** Pause with a brief 2–3-line sample or mode choice only when the request could mean incompatible genres (for example, an objective reference guide vs. a first-person opinion essay) or when a thesis change would require editing separate unrequested sibling pages.
- **Restructure paragraphs freely.** Do not restrict yourself to span-only edits or an artificial one-third rewrite cap when a draft sounds robotic. Merge repetitive bullets into coherent paragraphs, cut throat-clearing introductions, vary sentence lengths, and rebuild transitions so the piece reads as one continuous thought.
- **Protect deliberate author hand-edits and facts.** While structure and phrasing are flexible in a draft or rewrite, never alter facts, numbers, dates, quotes, citations, legal/policy commitments, or specific phrases the author deliberately locked in.

## The 4-Step Human Writing Process

### 1. Lock Voice, Register, and a One-Sentence Thesis

- **State the thesis in one concrete sentence** before writing: *who does what, why it matters, and what changes*. Check that the title, opening, section headings, and ending all advance that single point.
- **Calibrate to 2–3 real samples** (existing repo pages, previous posts, or the user's draft fragments):
  - **Korean register lock:** Once author samples or the draft establish plain declarative endings (`~다`, `~했다`, `~이다`), keep that register through the entire piece. Do not drift into honorific explanatory endings (`~합니다`, `~됩니다`, `~보입니다`) mid-article. Conversely, a spoken talk or presentation script keeps its spoken honorific register (`~합니다`) throughout.
  - **Honor author vocabulary and negative voice evidence:** When the author prefers specific wording (e.g., `분석` over `조사`, `나눠서 작업(하다)` over `나눠서 맡기다`, `스킬` over `프롬프트`) or rejects a phrase, metaphor, or framing, record it in the project/author voice file and remove both the exact phrase and its underlying pattern across the whole artifact.
  - **Carry author corrections as patterns:** When the author flags a phrase, record the habit behind it (what kind of sentence it was and how the author would say it) in the voice file, with the flagged phrase as one example. Give those patterns to every later pass and reader; a list of single words only moves the habit to the next word.
  - **Series continuity:** When continuing a series, verify what the *published* predecessor actually covered rather than assuming unpublished local draft notes were seen by readers.

### 2. Draft-First with Concrete Scenes and Active Actors

- **Open long-form essays and experiment posts with inquiry, not definitions:**
  - Craft a title that captures the expectation, reversal, or central question rather than a dry report label.
  - Start with a concrete work scene, lived frustration, or universal intuition paired with a clear pivot question (*"What actually happened when we checked?" / "직접 확인해 보면 어떨까?"*).
  - Sequence sections around the inquiry arc: **expectation → turn/surprise → concrete mechanism/cause → decision**.
  - Group methodology limits in one clean note instead of attaching defensive disclaimers to every paragraph, and include a cover thumbnail (`cover:`) plus inline diagrams when visual assets are in scope.
  - **State AI data provenance in the body:** When a post reports numbers, counts, or failure analysis produced by an AI (e.g., a lead session reading execution logs), name who produced them right near the numbers—not only in a methodology or limits section at the end.
- **Name visible actors and actions:** Replace abstract nominalizations ("layer ownership instability", "execution of deterministic validation") with who acts and what happens ("when two modules edit the same state, callers cannot tell which update wins").
- **Escalate with the Evidence Ladder when prose alone is not enough:**
  1. **Direct prose** for one actor and one action (who calls, reads, or changes what, and the outcome).
  2. **Compact diagram, sequence, or table** when three or more parts interact or dependency/lifecycle direction matters.
  3. **Smallest code, config, or signature example** when the point depends on exact syntax, compile-time visibility, or a rule with a narrow exception—followed by the cost and when *not* to use it.

### 3. Translate Internal Mechanics for Readers and Comparisons

Internal gate names, schema keys, validator slugs, and CLI flags belong in runtime code, not user-facing headings, chart labels, or comparison rows.

1. **State the observable action and outcome first:** Write *"Answer questions right away without extra steps"* instead of *"Stateless Read-Only Fast Path"*, or *"Reuse passed tests when code hasn't changed"* instead of *"Input-attested byte-hash continuation"*. Place exact CLI flags or commands in parentheses or code blocks only where the reader runs them.
2. **Label metrics in everyday units:** Use *"Rule files read per task"*, *"Steps per task"*, or *"Token usage per task"* as primary labels; put statistical qualifiers (`median / p50`, cohort formulas) in captions or methodology notes.
3. **Never calque internal compound nouns word-for-word in localized copy:** In Korean, Japanese, or Chinese, replace stiff literal calques (`결정론적 라우트 명세`, `무상태 Read-Only Fast Path`, `참조 가중 토큰 중앙값`) with natural native developer phrasing (`지금 할 일에 필요한 규칙 문서만 골라 읽습니다`, `단순한 질문에는 절차 없이 바로 답합니다`, `작업 한 번에 쓰는 토큰 양`).
4. **Put the subject product first and preserve its structural differentiator:** In comparison tables and responsive card stacks, always place the subject product in the first comparison column or top hero card (never hidden at the far right of a horizontal-scrolling table). When simplifying wording, keep the concrete mechanism and trade-off that explain *why* it wins (e.g., zero-LLM section indexing in milliseconds vs. spending extra LLM turns searching raw chat logs; test-verified rule fixes with expiry dates vs. unverified auto-edits that accumulate stale rules).

### 4. Read-Aloud Rhythm & Semantic Completeness Pass

- **Never trade comprehension for compression:** Concision cuts filler; over-compression cuts the context the writer knows privily but the reader cannot guess. Do not cram meaning into abrupt shorthand or mismatched idioms in Korean (such as compressing *"context from earlier in the conversation"* into “앞말”, over-dramatizing fatigue as “내 진을 빼놓는”, or shrinking *"measuring token overhead and trimming what isn't needed"* into “재 보고 덜어내는”).
- **Test prose by structural principles, not a phrase blocklist:** AI invents endless variations of artificial phrasing, so checking only banned words misses the next variant. Before finishing any paragraph, run four diagnostic tests:
  1. **Spoken-plausibility test:** Imagine a peer asking "What happened?" If a turn of phrase, dramatic reversal, or compressed noun would sound unnatural spoken aloud in a normal conversation, rewrite it in plain speech.
  2. **No-punchline test:** AI habitually polishes summaries into aphorisms, copywriting slogans, or symmetrical contrasts. Strip the rhetorical polish and state the concrete sequence: what you tried, what actually happened, and what you changed.
  3. **Concrete-referent & metaphor test:** If a reader has to ask "wait, what does that refer to?", it is over-compressed or vague. Keep a metaphor only when it makes a concrete visual or mechanism clearer; cut vague habitual metaphors that blur what actually changed.
  4. **POV consistency test:** In first-person work, do not step outside yourself with third-person report labels.
- **Comparison and experiment posts — four recurring tells:**
  1. **Manufactured contrast:** joining two facts with "but" / `~지만` / `반면` when neither cuts against the other (e.g., code size vs. elapsed time). State them as two plain facts.
  2. **Repeated verdict or fact:** the same judgment in the summary, the ranking paragraph, and the closing, or the same fact or data provenance restated in neighboring paragraphs. Say each once where the evidence is; a summary carries what was done, not the verdict.
  3. **Superlative recap closing:** a final paragraph that re-summarizes the body by stacking superlatives ("fastest, shortest, and closest to the brief"). End on what was checked and what it showed.
  4. **Invented author plans or defenses:** "next I plan to…", or provenance written as an excuse ("I did not look at these myself"). Add no plan, motive, or feeling the source does not state; give provenance once, plainly ("the comparison and ranking were done by the agent that ran the experiment").
- **Vary cadence naturally:** Mix short direct sentences with longer explanatory ones. Cut mechanical transitions (*"Moreover," "Furthermore," "이 글에서는," "중요한 점은"*), rule-of-three padding, and conclusions that merely repeat the introduction instead of landing a decision or takeaway.
- **Reconcile coupled passages together:** When a headline, thesis, or term changes, update adjacent paragraphs on the same page in the same pass and reread them together so the page never contradicts itself.

## Concrete Before / After Examples

| Pattern | Robotic / Over-Compressed / Calqued (Before) | Natural Human-Authored (After) |
| --- | --- | --- |
| **Long-form opening (Korean)** | 이 글에서는 에이전트 워크플로우의 토큰 오버헤드를 정의한다. 본 측정은 공식 벤치마크가 아니며 개인 환경에서 수행된 참고용 수치임을 먼저 밝힌다. | 에이전트에게 열 줄짜리 버그 수정을 시켰는데 시작도 하기 전에 규칙 문서만 아홉 개를 읽고 있었다. 안전하자고 만든 절차가 정작 작업 자체보다 무거워진 셈이다. 실제로 토큰이 어디서 새는지 직접 확인해 보기로 했다. |
| **Contrived AI metaphor & reversal hook (Korean)** | 2부는 이야기를 키우면 나아질 줄 알았다. 결과는 반대였다. 판을 키운 3라운드가 가장 비쌌고 가장 심하게 망가져, 통째로 버리고 순수 추격으로 덜어낸 뒤에야 위 영상이 나왔다. | 2부는 스토리를 보강하면 훨씬 나은 결과물이 나올 줄 알았는데 실패였다. 이것저것 더 넣었던 3라운드가 비용은 제일 많이 들고 결과물은 제일 별로였다. 결국 3라운드 결과물은 못 쓰고, 추격전 장면에만 집중해서 다시 만들고 나서야 위 영상이 나왔다. |
| **User-facing feature copy (Korean)** | **결정론적 라우트 명세 및 무상태 Read-Only Fast Path**: 입력 검증 바이트 해시 연속성을 통해 중복 감사를 생략합니다. | **지금 할 일에 필요한 규칙만 골라 읽고, 단순 질문에는 바로 답합니다**: 코드가 바뀌지 않았다면 이미 통과한 검사를 다시 돌리지 않습니다. |
| **Semantic over-compression (Korean)** | 앞말을 다 들고 다니면 내 진을 빼놓으니 재 보고 덜어내는 구조가 필요하다. | 대화 초반에 나눴던 맥락까지 매 턴 프롬프트에 통째로 실어 보내면 토큰도 빨리 닳고 응답도 느려진다. 어느 단계에서 토큰을 많이 쓰는지 먼저 측정한 뒤, 지금 작업에 필요 없는 규칙부터 덜어내야 한다. |
| **Technical & product prose (English)** | This architecture plays a pivotal role in fostering seamless multi-agent orchestration—unlocking deterministic quality while ensuring comprehensive safety across diverse workflows. | When three agents edit the same repository at once, they overwrite each other's files unless each worker gets its own Git worktree and file scope before writing a line of code. |

## Compact Post-Draft Lint

| Surface | Signals to cut or rewrite |
| --- | --- |
| **Korean prose** | Structural tells (not a closed blocklist): unnatural spoken phrasing (dramatic staccato hooks, forced symmetry/aphorisms), vague metaphors that blur the concrete action instead of clarifying a visual/mechanism, physical action verbs used for abstract steps, opaque nominalizations whose referent makes a reader ask "무슨 말이야?", translationese (`~을 통한`, `~에 있어서`), honorific drift (`~합니다` mixed into `~다`), stock connectives (`핵심은`, `중요한 점은`, `반대로`), manufactured `~지만` contrasts between unrelated facts, vague `~점도 달랐다` comparisons that never name the difference, spec requirements rewritten as author actions (`~나오게 했다`), invented closing plans (`다음에는 ~해 볼 생각이다`), and third-person self-reference drift in first-person posts. |
| **English prose** | Inflated significance (`pivotal`, `crucial`, `testament`), promotional verbs (`unlock`, `empower`, `streamline`), shallow `-ing` participial tails (`...ensuring seamless integration`), excessive em dashes, fake balance (`While X, Y`), and synonym cycling. |
| **Documentation & UI** | Raw internal gate/flag/schema names in headings, "this guide explores" throat-clearing, diff-anchored narration, and uncalibrated tone. For UI/localized strings, also apply `common/skills/accessibility-i18n/SKILL.md`. |

## Why Word Lists Fail, and What To Do Instead

A model told to avoid `갈라` writes `쪼개`; told to avoid `헛바퀴`, it writes `제자리걸음`. The habit (dressing a plain step in a vivid physical verb, a reversal hook, a closing punchline) survives every ban. Fix the process that produces sentences:

1. **Rewrite from facts.** For each suspect sentence, list the facts it carries (actor, action, result, number), then write it fresh as you would say it to a colleague. Do not edit the old wording word by word.
2. **Reader pass by someone who did not write it.** A different model or session reads the draft as the target reader and marks sentences they would not say aloud or had to reread, quoting the sentence and saying why (sounds written, vague referent, punchline, claim without source). The writer rewrites only those sentences, from facts. Stop when a pass marks nothing new.
3. **Calibrate on the author.** Give the writer and the reader the author's own paragraphs and the author's rewrites of earlier AI drafts. "Would the author write this sentence?" is the test, not "Is this word banned?"
4. **Delegation brief.** Name the author voice file and this skill and require reading both in full. State verified facts and source pointers only; an assumption written as a fact (e.g., "the author checked") gets copied into the post as an author action.
5. **Post-edit check.** Besides numbers, links, and tables, confirm no new claim, qualifier/superlative, or author action appeared without a source.

## Do Not / Stop If

- **Do not** promise AI-detector bypass, invent lived anecdotes/sources/numbers, add unsupported qualifiers or unverified author actions, or rewrite direct quotes, legal/regulated text, or policy commitments without explicit authority.
- **Do not** casualize institutional/legal documents or force personal-essay framing when the user only asked for plain declarative sentence endings (`~다`).
- **Stop and ask** only if the user asks to misrepresent authorship/evade required disclosure, if required factual sources are missing, or if choosing between incompatible genres/theses would reshape the entire piece.

## External References

Checked on 2026-06-27 as background inspiration (never copy as source text): `epoko77-ai/im-not-ai`, `blader/humanizer`, `harshaneel/humanize`, `jpeggdev/humanize-writing`, `orange2ai/writing-style-guard`, `fendouai/best-humanizer-handbook`, `viktorbezdek/definitive-llm-writing-style-guide`, and `shaswatco/anti-ai-writing-style`.
