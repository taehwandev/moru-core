//! owner: FinishGateGuardRules; allowed imports: serde_json and Rust stdlib;
//! forbidden imports: filesystem writes, shells, providers, lifecycle authority;
//! callers/tests: agent_finish_gate_skip_policy, agent_finish_gate_surface_validators,
//! agent_finish_gate_validators, test_agent_finish_gate_surface_validators, test_agent_finish_gate_validators;
//! verification: parity on skip/unresolved guards, surface resolution, and PRD/reentry/platform/readiness validators.

use serde_json::{json, Value};

const SKIP_PHRASES: &[&str] = &[
    "skipped because", "skipped due", "skipped:", "was skipped", "gate skipped",
    "verification skipped", "check skipped", "test skipped", "docs skipped", "review skipped",
    "skip because", "skip reason", "skip/not", "recording a skip", "deferred until",
    "deferred to", "will do later", "스킵", "생략", "해당 없음", "미실행",
];
const LEADING_SKIP_REASONS: &[&str] = &[
    "not applicable", "not run", "did not run", "unable to run", "unable to complete",
    "unable because", "cannot run", "cannot complete", "can't run", "can't complete",
];
const SCOPED_SKIP_PHRASES: &[&str] = &[
    "gate not applicable", "gate not run", "gate not checked", "gate not reviewed",
    "evidence not applicable", "evidence not checked", "verification not run",
    "verification not checked", "check not run", "check not checked", "test not run",
    "docs not checked", "review not run", "review not checked",
    "넘어감", "실행 안", "실행 못", "확인 안", "못함", "못 함",
];
const RESOLVED_PHRASES: &[&str] = &[
    "no unresolved", "none unresolved", "no known issue", "no blocking issue",
    "none found", "resolved", "없음", "해결",
];
const UNRESOLVED_PHRASES: &[&str] = &[
    "must fix:", "must fix -", "needs fix", "needs to be fixed", "should fix:", "should fix -",
    "should fix later", "must fix later", "needs fix later", "should be fixed", "unresolved issue",
    "unresolved:", "not fixed", "left unfixed", "fix later", "follow-up required",
    "known issue remains", "known issue left", "known issue:", "blocking issue",
    "고쳐야", "수정 필요", "미해결", "남겨", "후속 수정 필요", "후속 조치 필요", "문제 있음",
];
const SURFACE_LABELS: &[&str] = &[
    "result=", "owner=", "anchors=", "evidence chain=", "verified surface paths=",
    "concerns=", "search hops=", "nearest falsifying verification=",
];
const SURFACE_EMPTY: &[&str] = &["", "none", "n/a", "not applicable", "unknown"];
const PRD_CREATED: &[&str] = &[
    "created", "drafted", "written", "saved", "wrote", "file", ".md", "doc path",
    "path:", "artifact", "document", "생성", "작성", "저장", "파일",
];
const PRD_CONTENT: &[&str] = &[
    "acceptance criteria", "given", "when", "then", "in scope", "out of scope", "actor",
    "outcome", "user story", "states", "open decisions", "desired outcome", "proposed behavior",
    "요구사항", "수용 기준", "범위", "액터", "결과", "수락 기준",
];
const IMPL_PROPOSAL: &[&str] = &[
    "implementation", "implement", "build the", "roadmap", "backlog", "milestone", "phase 1",
    "phase 2", "next feature", "new feature", "task list", "epic", "user story", "deliver the",
    "build out", "구현", "로드맵", "백로그", "기능 추가", "마일스톤", "다음 기능",
];
const NO_PROPOSAL: &[&str] = &[
    "no implementation", "no new product", "no roadmap", "no backlog", "status only",
    "classification only", "recommendation only", "no product work", "triage only",
    "no feature proposed", "no implementation proposed", "no new work proposed",
    "구현 없음", "구현 제안 없음", "제안 없음", "현황만", "분류만", "추천만",
];
const PRD_COVERAGE: &[&str] = &[
    "accepted prd", "prd coverage", "prd link", "linked prd", "prd:", "product route",
    "product re-entry", "product reentry", "re-enter product", "reenter product",
    "coverage matrix", "product 재진입", "prd 커버리지", "prd 링크", "수락된 prd",
];

pub(super) struct FinishGateGuardRules;

impl FinishGateGuardRules {
    pub(super) fn has_any(text: &str, phrases: &[&str]) -> bool {
        phrases.iter().any(|phrase| text.contains(phrase))
    }

    pub(super) fn accepted(phrases: &[&str], limit: usize) -> String {
        Self::render("accepted wording includes", phrases, limit)
    }

    pub(super) fn triggers(text: &str, phrases: &[&str], limit: usize) -> String {
        if let Some(hit) = phrases.iter().find(|p| !p.is_empty() && text.contains(**p)) {
            return format!(" refused on the wording: {hit}");
        }
        Self::render("reads as such on wording like", phrases, limit)
    }

    fn render(label: &str, phrases: &[&str], limit: usize) -> String {
        let shown: Vec<&str> = phrases.iter().copied().filter(|p| !p.is_empty()).take(limit).collect();
        if shown.is_empty() { return String::new(); }
        let more = if phrases.len() > shown.len() { ", ..." } else { "" };
        format!(" {label}: {}{more}", shown.join(", "))
    }

    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let kind = obj.get("kind")?.as_str()?;
        let evidence = obj.get("evidence")?.as_str()?;
        let failures = match kind {
            "skip" => {
                let gate = obj.get("gate")?.as_str()?;
                let allowed: Vec<&str> = obj.get("skip_allowed_gates")?.as_array()?
                    .iter().map(|v| v.as_str()).collect::<Option<Vec<_>>>()?;
                Self::skip(gate, evidence, &allowed)
            }
            "work_surface_resolution" => Self::surface(evidence)?,
            "prd_draft" => Self::prd_draft(evidence),
            "product_reentry" => Self::product_reentry(evidence),
            "platform_selection" => Self::platform_selection(evidence),
            "review_readiness" => Self::review_readiness(evidence),
            _ => return None,
        };
        Some(json!({ "failures": failures }))
    }

    pub(super) fn skip(gate: &str, evidence: &str, skip_allowed: &[&str]) -> Vec<String> {
        let text = evidence.to_lowercase();
        if text.is_empty() { return Vec::new(); }
        let mut failures = Vec::new();
        let norm = text.trim();
        let has_skip = Self::has_any(&text, SKIP_PHRASES)
            || LEADING_SKIP_REASONS.iter().any(|p| {
                norm.starts_with(p) || text.contains(&format!("; {p}")) || text.contains(&format!("\n{p}"))
            })
            || Self::has_any(&text, SCOPED_SKIP_PHRASES);
        if has_skip && !skip_allowed.iter().any(|allowed| *allowed == gate) {
            failures.push(format!(
                "{gate} evidence cannot pass by recording a skip/not-applicable reason; \
                 complete the required gate or report FAIL and run missed-gate recovery.{}",
                Self::triggers(&text, SKIP_PHRASES, 8)
            ));
        }
        if !Self::has_any(&text, RESOLVED_PHRASES) && Self::has_any(&text, UNRESOLVED_PHRASES) {
            failures.push(format!(
                "{gate} evidence names an unresolved issue; required gates must fail instead of \
                 passing with a deferred fix. State that nothing is outstanding instead.{}",
                Self::accepted(RESOLVED_PHRASES, 8)
            ));
        }
        failures
    }

    pub(super) fn surface(evidence: &str) -> Option<Vec<String>> {
        let text = evidence.trim();
        let norm = text.to_lowercase();
        let text_chars: Vec<char> = text.chars().collect();
        let norm_chars: Vec<char> = norm.chars().collect();
        if text_chars.len() != norm_chars.len() { return None; }
        let mut positions = Vec::with_capacity(SURFACE_LABELS.len());
        let mut missing = Vec::new();
        for &label in SURFACE_LABELS {
            let label_chars: Vec<char> = label.chars().collect();
            match norm_chars.windows(label_chars.len()).position(|w| w == label_chars.as_slice()) {
                Some(p) => positions.push((label, p, label_chars.len())),
                None => missing.push(label.trim_end_matches('=')),
            }
        }
        if !missing.is_empty() {
            return Some(vec![format!(
                "work surface resolution evidence must contain structured status for {}",
                missing.join(", ")
            )]);
        }
        let mut values = Vec::with_capacity(positions.len());
        for (idx, &(label, pos, len)) in positions.iter().enumerate() {
            let start = pos + len;
            let finish = positions[idx + 1..].iter()
                .filter_map(|&(_, next_pos, _)| (next_pos >= start).then_some(next_pos))
                .min().unwrap_or(text_chars.len());
            let raw: String = text_chars[start..finish].iter().collect();
            values.push((label, raw.trim_matches(|c| c == ' ' || c == ';').to_owned()));
        }
        let get = |key: &str| values.iter().find(|(k, _)| *k == key).map(|(_, v)| v.as_str()).unwrap_or("");
        let is_empty = |v: &str| SURFACE_EMPTY.contains(&v.to_lowercase().as_str());
        let mut failures = Vec::new();
        if get("result=").to_lowercase() != "resolved" {
            failures.push("work surface resolution result must be resolved; ambiguous and not_found are terminal failed results".into());
        }
        if !matches!(get("search hops="), "1" | "2" | "3" | "4") {
            failures.push("work surface resolution search hops must be one to four".into());
        }
        for (label, desc) in [("owner=", "owner"), ("anchors=", "anchors"), ("verified surface paths=", "verified surface paths")] {
            if is_empty(get(label)) { failures.push(format!("work surface resolution requires a non-empty {desc}")); }
        }
        let chain = get("evidence chain=");
        if is_empty(chain) || !chain.contains("->") {
            failures.push("work surface resolution evidence chain must trace an anchor to the verified owner".into());
        }
        if is_empty(get("nearest falsifying verification=")) {
            failures.push("work surface resolution requires the nearest falsifying verification".into());
        }
        Some(failures)
    }

    pub(super) fn prd_draft(evidence: &str) -> Vec<String> {
        let text = evidence.to_lowercase();
        if text.is_empty() || (Self::has_any(&text, PRD_CREATED) && Self::has_any(&text, PRD_CONTENT)) {
            return Vec::new();
        }
        vec!["PRD draft evidence must confirm the PRD was created or drafted (name the file \
              path or artifact) and include content evidence such as acceptance criteria, \
              scope, actor/outcome, states, or open decisions".into()]
    }

    pub(super) fn product_reentry(evidence: &str) -> Vec<String> {
        let text = evidence.to_lowercase();
        if text.is_empty() {
            return vec!["product route re-entry evidence is required and cannot be empty: \
                         state whether the triage/plan proposed any new product or \
                         implementation work, and if so name the PRD coverage or product-\
                         route re-entry that must precede implementation".into()];
        }
        let disclaims = Self::has_any(&text, NO_PROPOSAL);
        let mut searchable = text.clone();
        for phrase in NO_PROPOSAL { searchable = searchable.replace(phrase, " "); }
        let proposes = Self::has_any(&searchable, IMPL_PROPOSAL);
        if (disclaims && !proposes) || (proposes && Self::has_any(&text, PRD_COVERAGE)) {
            return Vec::new();
        }
        vec![format!(
            "product route re-entry evidence must either state that the triage/plan \
             proposed no new product or implementation work, or, when it proposes \
             implementation ordering/roadmap/backlog, name the PRD coverage (Accepted \
             PRD link, or explicit product-route re-entry to create and accept the \
             PRD, plus an ARD link when structure/module boundaries change) that must \
             precede any implementation task or PR.{}",
            Self::accepted(NO_PROPOSAL, 8).replace("accepted wording includes", "a no-proposal disclaimer is recognised on")
        )]
    }

    pub(super) fn platform_selection(evidence: &str) -> Vec<String> {
        let text = evidence.to_lowercase();
        if text.is_empty() { return Vec::new(); }
        let na = (text.contains("not applicable") || text.contains("no platform"))
            && Self::has_any(&text, &["because", "reason", "not affected", "docs-only", "workflow-only", "no ui", "no runtime", "no platform-specific"]);
        let ok = na || (
            Self::has_any(&text, &["selected platform", "platform:", "platforms:", "android", "ios", "swift", "web", "server", "application", "flutter", "kmp"])
            && Self::has_any(&text, &["platform card", "platform cards", "platforms/", "android-", "ios-", "swift-", "web-", "server-", "application-", "read", "loaded"])
            && Self::has_any(&text, &["before prd", "before ard", "before architecture", "before implementation", "before code", "pre-code", "prd/ard"])
        );
        if ok { Vec::new() } else {
            vec!["platform selection evidence must name the selected platform(s) and \
                  platform card/docs read before PRD/ARD/architecture work, or state no \
                  platform is applicable with a reason".into()]
        }
    }

    pub(super) fn review_readiness(evidence: &str) -> Vec<String> {
        let text = evidence.to_lowercase();
        if text.is_empty() { return Vec::new(); }
        let ok = Self::has_any(&text, &["review readiness", "readiness", "frontmatter", "status", "type", "human-reviewed-needed", "ai-generated", "review queue"])
            && Self::has_any(&text, &[".md", "markdown", "docs", "common/", "workflows/", "platforms/", "templates/", "product-patterns/", "agents.md", "readme", "index.md"])
            && Self::has_any(&text, &["count", "counts", "queue", "missing", "malformed", "none", "0", "stable", "review", "risk", "needs", "found"]);
        if ok { Vec::new() } else {
            vec!["review readiness evidence must report markdown/frontmatter status/type \
                  readiness or human-review queue results for the reviewed doc scope".into()]
        }
    }
}
