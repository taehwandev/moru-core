//! owner: FinishGateDocRules; allowed imports: FinishGateGuardRules, serde_json, stdlib;
//! forbidden imports: filesystem writes, shells, providers, lifecycle authority;
//! callers/tests: agent_finish_gate_validators, agent_finish_gate_policy, test_agent_finish_gate_validators;
//! verification: parity on source_docs, documentation_impact (EN+KO negation masking), and source_to_artifact.

use super::finish_gate_guard_rules::FinishGateGuardRules as Guard;
use serde_json::{json, Value};

const DOC_ARTIFACT: &[&str] = &[
    "artifact", "doc type", "doc class", "prd", "product requirements", "spec", "feature spec", "functional spec",
    "ard", "architecture note", "architecture doc", "adr", "rfc", "decision record", "module readme", "readme",
    "api contract", "api reference", "schema", "event contract", "runbook", "ops guide", "operator guide",
    "migration note", "release note", "changelog", "test plan", "qa plan", "skill card", "platform card",
    "workflow card", "agent instruction", "agents.md", "contributing", "wiki", "knowledge-base",
    "요구사항", "스펙", "아키텍처", "런북", "마이그레이션", "릴리즈", "테스트 계획",
];
const NO_DURABLE_REASONS: &[&str] = &[
    "answer-only", "purely local", "local-only", "mechanical", "no durable behavior", "no durable change",
    "no user-visible", "no workflow policy", "no public contract", "no operator action", "no acceptance criteria",
    "no product behavior", "no architecture", "no runtime behavior", "docs-only typo", "format-only",
    "no workflow policy changed", "no public contract changed", "no operator action changed",
    "no acceptance criteria changed", "no product behavior changed", "no architecture changed",
    "no release behavior changed", "no test plan changed", "답변만", "기계적", "동작 변경 없음", "문서 영향 없음",
];
const NON_CREATION: &[&str] = &["unchanged", "not applicable", "no doc", "no docs", "변경 없음", "해당 없음"];
const UNCHANGED_DEC: &[&str] = &["unchanged", "변경 없음"];
const NO_DOC_DEC: &[&str] = &["not applicable", "no doc", "no docs", "해당 없음"];
const INSPECTION_PROOF: &[&str] = &[
    "inspected", "opened", "re-read", "reread", "read the", "reviewed", "checked ", "verified", "looked at",
    "examined", "confirmed by reading", "opened and", "re-opened", "열어", "열람", "확인", "검토", "재검토", "읽어", "읽고",
];
const COVERAGE_STATE: &[&str] = &[
    "already covered", "already cover", "already covers", "already documented", "already contains",
    "contains the requested", "contains the required", "existing doc", "existing docs", "current doc", "current docs",
    "up to date", "still current", "no edit needed", "covered by", "coverage:", "covered_by=", "covers the",
    "remains accurate", "remain accurate", "still accurate", "stays accurate", "stays correct", "still correct",
    "accurate as written", "correct as written", "이미", "커버", "반영되어", "반영됨", "이미 포함", "현재 문서", "여전히 정확",
];
const DURABLE_NOUNS_EN: &[&str] = &[
    "acceptance criteria", "product behavior", "workflow policy", "public contract", "operator action",
    "api contract", "test plan", "requirements", "requirement", "architecture", "migration", "planning",
    "release", "runbook", "schema", "scope", "spec", "plan",
];
const DURABLE_VERBS_EN: &[&str] = &["changed", "change", "updated", "update", "new", "added", "removed", "revised", "revise"];
const DURABLE_NOUNS_KO: &[&str] = &[
    "워크플로우 정책", "운영자 조치", "테스트 계획", "수용 기준", "수락 기준", "제품 동작", "공개 계약",
    "마이그레이션", "아키텍처", "요구사항", "릴리즈", "스키마", "런북", "기획", "요건", "스펙", "범위", "배포", "api",
];
const DURABLE_VERBS_KO: &[&str] = &["변경", "수정", "갱신", "추가", "삭제"];
const NEG_VERBS: &[&str] = &[
    "changed", "change", "updated", "update", "added", "add", "removed", "remove", "revised", "revise",
    "created", "create", "new", "the", "a", "an", "this", "that", "we", "i",
];
const CONTRAST_WORDS: &[&str] = &["but", "however", "though", "although", "yet", "except", "whereas"];

pub(super) struct FinishGateDocRules;

impl FinishGateDocRules {
    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let failures = match obj.get("kind")?.as_str()? {
            "source_docs" => {
                let req = match obj.get("required_docs") {
                    None | Some(Value::Null) => None,
                    Some(Value::Array(items)) => Some(items.iter().map(|v| v.as_str()).collect::<Option<Vec<_>>>()?),
                    _ => return None,
                };
                Self::source_docs(obj.get("evidence")?.as_str()?, req.as_deref())
            }
            "documentation_impact" => Self::documentation_impact(obj.get("evidence")?.as_str()?),
            "source_to_artifact" => Self::source_to_artifact(
                obj.get("source_evidence")?.as_str()?,
                obj.get("impact_evidence")?.as_str()?,
            ),
            _ => return None,
        };
        Some(json!({ "failures": failures }))
    }

    pub(super) fn source_docs(evidence: &str, required_docs: Option<&[&str]>) -> Vec<String> {
        let text = evidence.to_lowercase();
        if text.is_empty() { return Vec::new(); }
        let chars: Vec<char> = text.chars().collect();
        let empty_manifest = Self::empty_manifest(&chars);
        let reads_required = Self::reads_required_docs(&chars);
        let has_discovery = Guard::has_any(&text, &[
            "searched", "discovered", "found", "opened", "read", "checked", "no prd", "no spec", "none found",
            "검색", "발견", "열", "읽", "확인", "없음",
        ]);
        let names_source = Guard::has_any(&text, &[
            "prd", "spec", "ard", "requirements", "acceptance criteria", "design note", "issue", "source-of-truth",
            "source of truth", "product docs", "task doc", "planning doc", "adr", "rfc", "module readme",
            "api contract", "runbook", "migration note", "release note", "test plan", "skill card", "platform card",
            "workflow card", "agent instruction", "문서", "요구사항", "스펙", "기획",
        ]);
        let before_work = Guard::has_any(&text, &[
            "before code", "before coding", "before implementation", "before edit", "before edits", "before work",
            "pre-code", "pre implementation", "구현 전", "수정 전", "작업 전",
        ]);
        let takeaway = Guard::has_any(&text, &[
            "applied takeaway", "takeaway:", "takeaway=", "rule applied", "applied", "used", "informed", "guided",
            "adopted", "반영", "적용", "핵심 규칙", "배운 점",
        ]);
        if let Some(docs) = required_docs {
            if empty_manifest && !docs.is_empty() { return vec![format!("source docs evidence claims the required_docs manifest is empty, but the current route requires: {}", docs.join(", "))]; }
            if docs.is_empty() && !empty_manifest { return vec!["source docs evidence must record that the current required_docs manifest is empty for this document-free route".into()]; }
            let missing: Vec<&str> = docs.iter().copied().filter(|d| !text.contains(&d.to_lowercase())).collect();
            if !missing.is_empty() { return vec![format!("source docs evidence must include the current route required_docs manifest; missing: {}", missing.join(", "))]; }
        }
        if (empty_manifest && has_discovery && before_work && takeaway) || (reads_required && has_discovery && names_source && before_work && takeaway) { return Vec::new(); }
        vec!["source docs evidence must state that every route required_docs entry was opened/read directly before implementation or edits and name the task-specific takeaway that was applied. It must also identify the relevant source-of-truth docs searched, or state that none were found. Source docs can be PRD/spec/ARD, issue/design note, ADR/RFC, module README, API contract, runbook, migration note, release note, test plan, skill/platform/workflow card, or agent instruction".into()]
    }

    pub(super) fn documentation_impact(evidence: &str) -> Vec<String> {
        let text = evidence.to_lowercase();
        if text.is_empty() { return Vec::new(); }
        let pre_edit = Guard::has_any(&text, &["before code", "before implementation", "before edit", "before edits", "pre-code", "pre-edit", "구현 전", "수정 전"]);
        let artifact = Guard::has_any(&text, DOC_ARTIFACT);
        let decision = Guard::has_any(&text, &["impact", "affected", "documentation decision", "update", "create", "unchanged", "not applicable", "no doc", "no docs", "갱신", "생성", "영향", "변경 없음", "해당 없음"]);
        let reason = Guard::has_any(&text, &["because", "reason", "why", "changed", "behavior", "workflow policy", "public contract", "acceptance criteria", "operator action", "이유", "왜", "변경"]);
        let explicit = Self::explicit_doc_decision(&text);
        let target = explicit.as_deref().unwrap_or(&text);
        let no_doc = Guard::has_any(target, NO_DOC_DEC);
        let unchanged = Guard::has_any(target, UNCHANGED_DEC);
        if no_doc && Self::has_durable_change(&text) {
            return vec!["documentation impact evidence cannot use not-applicable/no-docs when it also names a durable planning, requirements, acceptance, workflow policy, public contract, operator, architecture, API, release, or test-plan change".into()];
        }
        if unchanged && !((text.contains(".md") || text.contains("docs/") || text.contains('/')) && Guard::has_any(&text, INSPECTION_PROOF) && Guard::has_any(&text, COVERAGE_STATE)) {
            return vec![format!(
                "documentation impact evidence can use unchanged only when it names the existing doc path it opened/inspected and states why that already-read doc covers the planning, behavior, contract, or acceptance change; a bare coverage claim is not enough.{}{}",
                Guard::accepted(INSPECTION_PROOF, 8).replace("accepted wording includes", "inspection proof is recognised on"),
                Guard::accepted(COVERAGE_STATE, 6).replace("accepted wording includes", "and the coverage claim on"),
            )];
        }
        if no_doc && !Guard::has_any(&text, NO_DURABLE_REASONS) {
            return vec!["documentation impact evidence cannot use not-applicable/no-docs without a no-durable-doc reason such as answer-only, purely local, mechanical, no durable behavior, no public contract, no operator action, or no acceptance criteria".into()];
        }
        if pre_edit && artifact && decision && reason { return Vec::new(); }
        vec!["documentation impact evidence must state the pre-code/pre-edit documentation artifact selection, the impact decision, and why behavior, workflow policy, public contract, operator action, or acceptance criteria do or do not require creating/updating that artifact".into()]
    }

    pub(super) fn source_to_artifact(source_evidence: &str, impact_evidence: &str) -> Vec<String> {
        let (s, i) = (source_evidence.to_lowercase(), impact_evidence.to_lowercase());
        if s.is_empty() || i.is_empty() { return Vec::new(); }
        let no_src = Guard::has_any(&s, &["none found", "no source", "no source docs", "no source-of-truth", "source not found", "not found", "없음"]);
        if no_src && Guard::has_any(&i, NON_CREATION) && !Guard::has_any(&i, NO_DURABLE_REASONS) {
            return vec!["when source docs are missing, documentation impact cannot choose unchanged/not-applicable/no-docs unless it states why the work has no durable documentation artifact. New durable behavior should create the smallest useful PRD/spec, ADR/RFC, module README, API contract, runbook, migration note, release note, test plan, skill card, platform card, workflow card, or agent instruction update".into()];
        }
        Vec::new()
    }

    fn is_word(c: char) -> bool { c.is_alphanumeric() || c == '_' }
    fn skip_ws(c: &[char], mut i: usize) -> usize { while i < c.len() && c[i].is_whitespace() { i += 1; } i }
    fn match_ws(c: &[char], mut i: usize, pat: &str) -> Option<usize> {
        for ch in pat.chars() {
            if ch == ' ' {
                let s = i;
                while i < c.len() && c[i].is_whitespace() { i += 1; }
                if i == s { return None; }
            } else if i < c.len() && c[i] == ch { i += 1; } else { return None; }
        }
        Some(i)
    }
    fn match_word(c: &[char], pos: usize, pat: &str) -> Option<usize> {
        if pos > 0 && Self::is_word(c[pos - 1]) { return None; }
        let end = Self::match_ws(c, pos, pat)?;
        (end == c.len() || !Self::is_word(c[end])).then_some(end)
    }
    fn match_lit(c: &[char], mut i: usize, pat: &str) -> Option<usize> {
        for ch in pat.chars() { if i < c.len() && c[i] == ch { i += 1; } else { return None; } }
        Some(i)
    }

    fn explicit_doc_decision(text: &str) -> Option<String> {
        let c: Vec<char> = text.chars().collect();
        let vals = ["updated", "created", "added", "unchanged", "not applicable", "no docs", "no doc", "변경 없음", "해당 없음"];
        for pos in 0..c.len() {
            let Some(mut i) = Self::match_word(&c, pos, "documentation decision").or_else(|| Self::match_word(&c, pos, "impact decision")) else { continue; };
            i = Self::skip_ws(&c, i);
            if i >= c.len() || (c[i] != ':' && c[i] != '=') { continue; }
            i = Self::skip_ws(&c, i + 1);
            for val in vals {
                if let Some(end) = Self::match_lit(&c, i, val) {
                    if end == c.len() || !Self::is_word(c[end]) { return Some(val.to_owned()); }
                }
            }
        }
        None
    }

    fn empty_manifest(c: &[char]) -> bool {
        let heads = ["route required_docs", "required_docs", "route required-docs manifest", "route required-doc manifest", "route required docs manifest", "route required doc manifest", "required-docs manifest", "required-doc manifest", "required docs manifest", "required doc manifest"];
        let tails = ["empty", "none", "no entries", "zero", "0"];
        for p in 0..c.len() {
            if let Some(end) = heads.iter().find_map(|h| Self::match_word(c, p, h)) {
                for off in 0..=48 {
                    if end + off >= c.len() || (off > 0 && c[end + off - 1] == '\n') { break; }
                    if tails.iter().any(|t| Self::match_word(c, end + off, t).is_some()) { return true; }
                }
            }
            let Some(mut i) = Self::match_ko_req(c, p) else { continue; };
            let s1 = Self::skip_ws(c, i);
            if let Some(m) = ["manifest", "목록", "매니페스트"].iter().find_map(|w| Self::match_lit(c, s1, w)) { i = m; }
            i = Self::skip_ws(c, i);
            if i < c.len() && matches!(c[i], '가' | '은' | '는' | '이') { i = Self::skip_ws(c, i + 1); }
            if Self::match_lit(c, i, "없음").is_some()
                || (Self::match_lit(c, i, "0개").is_some() && (i == 0 || !c[i - 1].is_ascii_digit()))
                || Self::match_lit(c, i, "비어").is_some()
            { return true; }
        }
        false
    }

    fn match_ko_req(c: &[char], pos: usize) -> Option<usize> {
        let mut i = pos;
        if let Some(after) = Self::match_lit(c, i, "route의") { i = Self::skip_ws(c, after); }
        Self::match_lit(c, i, "required_docs").or_else(|| {
            let a = Self::match_lit(c, i, "필수")?;
            Self::match_lit(c, Self::skip_ws(c, a), "문서")
        })
    }

    fn reads_required_docs(c: &[char]) -> bool {
        let verbs = ["read", "opened", "reviewed", "loaded"];
        let targets = ["route required_docs", "required_docs", "route required docs", "required-docs manifest", "required-doc manifest", "required docs manifest", "required doc manifest", "required-documents manifest", "required-document manifest", "required documents manifest", "required document manifest", "every required doc", "all required docs"];
        let ko_verbs = ["읽", "열람", "검토"];
        let near = |end: usize, limit: usize, f: &dyn Fn(usize) -> bool| -> bool {
            for off in 0..=limit {
                if end + off >= c.len() || (off > 0 && c[end + off - 1] == '\n') { break; }
                if f(end + off) { return true; }
            }
            false
        };
        for p in 0..c.len() {
            if let Some(e) = verbs.iter().find_map(|v| Self::match_word(c, p, v)) { if near(e, 80, &|q| targets.iter().any(|t| Self::match_word(c, q, t).is_some())) { return true; } }
            if let Some(e) = targets.iter().find_map(|t| Self::match_word(c, p, t)) { if near(e, 80, &|q| verbs.iter().any(|v| Self::match_word(c, q, v).is_some())) { return true; } }
            if let Some(e) = Self::match_ko_req(c, p) { if near(e, 40, &|q| ko_verbs.iter().any(|v| Self::match_lit(c, q, v).is_some())) { return true; } }
            if let Some(e) = ko_verbs.iter().find_map(|v| Self::match_lit(c, p, v)) { if near(e, 40, &|q| Self::match_ko_req(c, q).is_some()) { return true; } }
        }
        false
    }

    fn mask_negated_spans(text: &str) -> String {
        let src: Vec<char> = text.chars().collect();
        let mut out = src.clone();
        for p in 0..src.len() {
            if let Some(end) = Self::match_word(&src, p, "no").or_else(|| Self::match_word(&src, p, "without")) {
                let stop = (end..src.len()).find(|&q| {
                    matches!(src[q], '.' | ';' | '(' | ')' | '[' | ']' | '\n')
                        || CONTRAST_WORDS.iter().any(|w| Self::match_word(&src, q, w).is_some())
                        || Self::match_lit(&src, q, ",").or_else(|| Self::match_word(&src, q, "and")).or_else(|| Self::match_word(&src, q, "or"))
                            .is_some_and(|a| { let s = Self::skip_ws(&src, a); s > a && NEG_VERBS.iter().any(|v| Self::match_word(&src, s, v).is_some()) })
                }).unwrap_or(src.len());
                for ch in &mut out[p..stop] { *ch = ' '; }
            }
            if src[p] == '없' {
                let end = ["습니다", "음", "이", "는", "다", "었"].iter().find_map(|s| Self::match_lit(&src, p + 1, s)).unwrap_or(p + 1);
                let start = (0..p).rev().find(|&q| matches!(src[q], '.' | ';' | ':' | ',' | '(' | ')' | '[' | ']' | '\n')).map_or(0, |q| q + 1);
                for ch in &mut out[start..end] { *ch = ' '; }
            }
        }
        out.into_iter().collect()
    }

    fn has_durable_change(text: &str) -> bool {
        let mut searchable = Self::mask_negated_spans(text);
        let mut reasons: Vec<&str> = NO_DURABLE_REASONS.to_vec();
        reasons.sort_by(|a, b| b.chars().count().cmp(&a.chars().count()));
        for r in reasons { searchable = searchable.replace(r, ""); }
        for line in searchable.split('\n') {
            let c: Vec<char> = line.chars().collect();
            let (mut n_spans, mut v_spans) = (Vec::new(), Vec::new());
            for p in 0..c.len() {
                if let Some(e) = DURABLE_NOUNS_EN.iter().find_map(|n| Self::match_word(&c, p, n)) { n_spans.push((p, e)); }
                if let Some(e) = DURABLE_VERBS_EN.iter().find_map(|v| Self::match_word(&c, p, v)) { v_spans.push((p, e)); }
                if let Some(e) = DURABLE_NOUNS_KO.iter().find_map(|n| Self::match_lit(&c, p, n)) {
                    if DURABLE_VERBS_KO.iter().any(|v| Self::match_lit(&c, Self::skip_ws(&c, e), v).is_some()) { return true; }
                }
                if let Some(e) = DURABLE_VERBS_KO.iter().find_map(|v| Self::match_lit(&c, p, v)) {
                    if (e..c.len()).any(|q| DURABLE_NOUNS_KO.iter().any(|n| Self::match_lit(&c, q, n).is_some())) { return true; }
                }
            }
            if n_spans.iter().any(|&(ns, ne)| v_spans.iter().any(|&(vs, ve)| ne <= vs || ve <= ns)) { return true; }
        }
        false
    }
}
