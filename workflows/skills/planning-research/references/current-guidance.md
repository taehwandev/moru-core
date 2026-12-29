---
keyflow_id: sys_planning_research_workflow
status: stable
type: human-reviewed-needed
---

# Planning Research Workflow

## Research for a decision or explanation

Apply the relevant checks to the question, including read-only work and reports.
Use judgment about depth. A simple lookup, explicit list-only request or faithful
format conversion keeps its requested scope. Preserve prior analysis and caveats
through revisions. This guidance adds no lifecycle gate or permission to act.

### Frame the investigation

- Infer from the conversation what the reader needs to understand or decide.
  Distinguish the requested artifact, breadth and purpose. A request to survey
  competitors for a concept needs both the landscape and an explanation of
  what works, for whom and under which conditions. Ask only when plausible
  interpretations materially change the work and available evidence cannot resolve them.
- Before collecting, define the outcome and comparison that would change the
  answer. Include a credible alternative, a baseline and a possible disconfirming
  observation. Define success separately for reach, adoption, retention,
  conversion and economics as relevant. Do not equate popularity with profit.
- Set inclusion criteria, period, geography, channels and unit of analysis.
  For broad coverage, preserve the long tail and distinguish discovery from
  deeper verification. Explain case selection. Include weaker or contrasting
  cases to check survivorship bias. State which parts remain unobserved.

### Inspect and reconcile the material

- Trace decisive claims to the closest accessible evidence. Check what the
  source actually measured, who produced it, potential incentives and whether
  other reports repeat the same origin. Model agreement, search snippets and
  repeated press coverage cannot independently corroborate a claim.
- Keep a retrievable source or locator for each material finding. Distinguish
  direct observations, reported figures, third-party estimates, calculations
  and hypotheses. Separate publication date from observation period. Resolve
  conflicting figures by definitions and methods or show the disagreement.
- For tables or logs, inspect the schema and representative records before
  aggregating. Check duplicate keys, missing values, outliers, filters, join
  cardinality and totals before and after transformations. Distinguish missing
  observations from zero. Preserve raw inputs and show consequential formulas.
- Compare like populations, time windows, channels, units and denominators.
  Check segment mix, seasonality and baseline effects. If definitions differ,
  separate the series or limit the conclusion. Test whether an uncertain input
  or excluding one source changes the decision. Preserve enough of the query,
  filters and derivation for someone else to reproduce a consequential result.
- For qualitative material, sample across relevant audiences and time periods.
  Track recurring observations and counterexamples back to their sources.
  A review can reveal friction without establishing its prevalence.

### Check the customer experience and our own baseline

For product or service research, actively seek first-hand feedback alongside
performance data. Check store reviews, support issues, user communities,
independent accounts and vendor-hosted testimonials where accessible. Separate
these channels. If evidence is unavailable, say which question remains open.

- Record sampling window, platform, version, selection, exclusions and count.
  Deduplicate reposts and developer replies. Read the text behind ratings and
  keyword counts. Include praise, complaints, churn, workarounds and conflicting
  experiences. A high rating may contain a failure report. Check for promotions,
  self-selection, moderation, language bias and clusters around a single outage.
- Trace a concrete user situation through the task, obstacle or benefit, and
  reported consequence. Where possible, check the live flow, release history
  and later feedback. Separate a historical complaint, a shipped fix and
  measured improvement. Neither a testimonial nor a promised fix proves impact.
- Compare the same task in our current product using available artifacts,
  behavior, support evidence or permitted metrics. Name what works already,
  what is missing and what is unknown. For a concept, label the proposed
  baseline explicitly. Never invent product behavior or access.
- For each priority, connect evidence to the affected user and step, a specific
  change, expected benefit, risk and smallest useful test. Rank by likely
  impact, strength of evidence, effort and reversibility. Include what to keep
  and what to defer. Avoid claiming prevalence from a convenience sample.

### Explain the difference

- Pair each major outcome with a relevant contrast. Trace the proposed cause
  through an observable behavior to the result. Label which links are supported
  and which are inferred. Check timing, alternative explanations and evidence
  against the preferred story. Use causal language only where the design supports it.
  For example, check whether a campaign or seasonal peak coincided with a
  product launch and whether comparable users stayed after that peak.
- For competitors, follow discovery, first value, payment, repeat use and
  referral where relevant. Identify the customer problem, substitutes and
  tradeoffs. Separate an easy-to-copy feature from an accumulated advantage
  such as distribution, trust, supply or feedback. Explain its prerequisites,
  costs, weaknesses and whether it transfers to the user's situation.
- Distinguish a feature's existence from its effect. Two sites can offer the
  same price and have very different traffic. That weakens a price-only
  explanation. To distinguish referrals from advertising, compare channel
  mix and conversion in matched cohorts. Sales divided by all users cannot
  measure the proportion of buyers who returned.

### Turn patterns into product choices

Use this when the research informs a concept, competitive position or product
improvement. Keep the depth proportional to the decision. Reuse accepted
constraints and do not turn a research answer into an unsolicited PRD.

1. Group evidence by user, trigger, task and outcome across providers. Look
   for contradictions between what people praise, pay for, work around and
   abandon. Check if different segments, contexts or versions explain the split.
   Distinguish an observed workaround from an inferred need. Name a contrary
   case and what would confirm that the need matters to the target user.
   Treat a tension with no observed cost, workaround or tradeoff as a lead
   to investigate. Do not present it as established demand.
2. Check the closest substitutes, including doing nothing and free or general
   tools where realistic. What does the user do today, why stay despite
   friction, and what would justify switching, paying or returning? Test each
   claim separately. Compare the whole task, including setup, missing inputs,
   repeated effort, trust and the cost of leaving prior work behind. Search for an existing solution and why providers may
   rationally avoid a gap. An absent feature alone is weak evidence of demand.
3. Compare materially different responses to the same need, including a
   smaller change or keeping the baseline. Use the same outcome, audience
   and constraints. When combining strengths, explain how one enables the
   next and where incentives conflict. Identify the first experience that
   improves, the capability we can sustain and the tradeoff we accept.
   Ask what would change without each component. Prefer the simpler option
   when outcomes match. State who would still prefer the alternative and why.
4. Challenge the leading choice before writing the conclusion. Reconstruct
   the strongest case for the incumbent using the evidence without relying on
   the proposed explanation. Ask what happens if a rival copies the visible
   feature or a major source is wrong. If an independent reviewer is already
   involved, give them the evidence and decision before revealing the preferred
   answer where practical. Preserve substantive dissent and resolve it by
   evidence or a test. Do not imply an independent review when working alone.
5. Recommend building, testing, deferring or rejecting the option at the
   strength the evidence permits. Specify the cheapest comparison that could
   reverse it, the intended users, outcome, downside to watch and what to
   do if results are mixed. Set decision criteria before seeing results. Use
   the same task and realistic inputs, vary presentation order when relevant,
   and distinguish stated preference from observed choice, payment and reuse.
   An experiment proposal grants no permission to run it. For a requested
   product proposal, pass supported findings and open assumptions to
   [product planning](../../../../product-patterns/skills/product-planning/SKILL.md).

**Example of a decision that can change.** Some readers praise detail while
others save long reports to finish later. This could reflect time pressure,
different audiences or enjoyment of rereading. Compare a short overview with
optional depth against the same full text and the user's existing workaround.
Observe whether readers can find and explain an answer without losing access
to supporting detail. If comprehension falls, keep the full view. If the free
workaround performs equally well, do not infer a reason to switch. Even a
clear usability gain leaves willingness to pay open.

### Deliver and challenge the answer

Lead with the finding that affects the decision. Put evidence and limits near
each material claim. Carry source links and the requested coverage into the
final artifact. Explain what to adopt, adapt or avoid, the strongest rejected
alternative, and what would change the recommendation. Where cause remains
unknown, give the narrowest supported finding and a discriminating check with
a metric and decision rule. Keep independent findings when one source fails.

For a product recommendation, review the highest priority in both directions.
Trace it back to a specific user experience and a checked gap in the current
product or concept. Then follow the proposed change forward to an observable
result, a cost or regression to watch and a reason to keep the current design.
If the evidence only identifies a possible problem, prioritize reproducing
it before prescribing a fix. For example, several five-star reviews about
lost access on one date justify testing purchase recovery. They cannot show
that purchases were lost or that a redesign would improve retention.

Before delivery, remove the names, counts and feature list mentally. Can the
reader still explain the difference, assess the evidence and choose an action?
If only a catalog remains, revisit the missing comparison or state the evidence
gap. Do not fill it with a confident story. For a reversible, low-risk choice,
stop once further evidence is unlikely to change it and scope is covered.

## Implementation planning

Apply the following when planning an implementation or code change.

### Read

- `workflows/skills/agent-task-lifecycle/SKILL.md`
- `common/skills/architecture-selection/SKILL.md` or `common/skills/architecture-design/SKILL.md` when structure is affected
- `common/skills/product-spec-to-implementation/SKILL.md` when behavior or acceptance criteria are unclear
- `common/skills/security-privacy-review/SKILL.md` when sensitive surfaces are involved
- platform or product-pattern cards from `index.md` for the affected domain

### Steps

1. State the question, decision, or plan outcome being produced.
2. Separate facts found locally, assumptions, unknowns, and user decisions.
3. Inspect existing code, docs, issues, tests, and conventions before proposing structure.
4. Identify affected boundaries, risks, and verification paths.
5. Prefer the smallest reversible plan that proves the goal.
6. Report recommended path, rejected alternatives, risks, and next concrete step.

### Evidence

Planning output should distinguish:

- observed local facts from repo files, docs, tests, commands, or source code
- external facts that were verified with current sources
- assumptions that need user or owner confirmation
- options rejected and the concrete tradeoff behind each rejection
- verification that would prove the recommended path during implementation

Do not present an implementation plan as settled architecture when the relevant
code, contracts, product policy, or external facts were not inspected.

### Stop If

- The plan would require product, legal, billing, security, or release policy that is not present.
- Current external information is required but cannot be verified.
- The recommendation depends on code or docs that have not been inspected.
