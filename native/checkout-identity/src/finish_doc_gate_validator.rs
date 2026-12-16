//! Owner: finish-gate documentation evidence validation.
//! Allowed imports: serde_json only.
//! Forbidden imports: filesystem, shells, providers, or lifecycle state writes.
//! Callers/tests: agent_finish_gate_doc_test_validators.validate_documentation; test_finish_doc_gate_native_callers.
//! Verification: focused Python adapter tests and rustfmt --check.

use serde_json::{json, Value};

const DOC_REQUIRED: &str = "documentation evidence is required and cannot be empty: name the documentation decision (updated/created/unchanged), the affected source-of-truth doc path, and why that decision matches the change";
const DOC_SKIP_APPROVAL: &str = "documentation cannot be skipped (not-applicable/no-docs/skipped) on the agent's own judgment or a reason alone: ask the user '문서를 스킵할까요?' / 'Should I skip the doc?', get explicit approval, and record that approval in the evidence — otherwise write the doc";

const NO_DOC_DECISIONS: &str = "not applicable|no doc|no docs|해당 없음";
const UNCHANGED_DECISIONS: &str = "unchanged|변경 없음";
const DOC_SKIP_APPROVAL_PHRASES: &str = "user approved|user confirmed|user agreed|user reviewed and approved|approved skipping|approved the skip|skip approved by|user said skip|user asked to skip|user chose to skip|human approved|operator approved|confirmed with the user to skip|user approved skipping|사용자 승인|사용자가 승인|사용자 확인|사용자 검토 후|검토받아|검토받고|스킵 승인|문서 스킵 승인|물어보고 승인|사용자에게 확인받";
const DOC_INSPECTION_PROOF: &str = "inspected|opened|re-read|reread|read the|reviewed|checked |verified|looked at|examined|confirmed by reading|opened and|re-opened|열어|열람|확인|검토|재검토|읽어|읽고";
const DOC_COVERAGE_STATE: &str = "already covered|already cover|already covers|already documented|already contains|contains the requested|contains the required|existing doc|existing docs|current doc|current docs|up to date|still current|no edit needed|covered by|coverage:|covered_by=|covers the|remains accurate|remain accurate|still accurate|stays accurate|stays correct|still correct|accurate as written|correct as written|이미|커버|반영되어|반영됨|이미 포함|현재 문서|여전히 정확";
const NO_DURABLE_DOC_REASONS: &str = "no acceptance criteria changed|no workflow policy changed|no product behavior changed|no release behavior changed|no operator action changed|no public contract changed|no architecture changed|no test plan changed|no acceptance criteria|no runtime behavior|no workflow policy|no product behavior|no operator action|no public contract|no durable behavior|no user-visible|no durable change|no architecture|docs-only typo|purely local|format-only|answer-only|local-only|mechanical|동작 변경 없음|문서 영향 없음|답변만|기계적";
const SKIP_PHRASES: &str = "skipped because|skipped due|skipped:|was skipped|gate skipped|verification skipped|check skipped|test skipped|docs skipped|review skipped|skip because|skip reason|skip/not|recording a skip|deferred until|deferred to|will do later|스킵|생략|해당 없음|미실행";
const LEADING_SKIP: &str = "not applicable|not run|did not run|unable to run|unable to complete|unable because|cannot run|cannot complete|can't run|can't complete";
const SCOPED_SKIP: &str = "gate not applicable|gate not run|gate not checked|gate not reviewed|evidence not applicable|evidence not checked|verification not run|verification not checked|check not run|check not checked|test not run|docs not checked|review not run|review not checked|넘어감|실행 안|실행 못|확인 안|못함|못 함";
const KO_NOUNS: &str = "기획|요구사항|요건|스펙|범위|수용 기준|수락 기준|제품 동작|워크플로우 정책|공개 계약|운영자 조치|아키텍처|api|스키마|마이그레이션|배포|릴리즈|런북|테스트 계획";
const KO_VERBS: &str = "변경|수정|갱신|추가|삭제";

pub(super) fn validate(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    if obj.len() != 1 {
        return None;
    }
    let evidence = obj.get("evidence")?.as_str()?;
    Some(json!({"failures": evaluate(evidence)}))
}

fn has_any(text: &str, pipe_phrases: &str) -> bool {
    pipe_phrases.split('|').any(|p| text.contains(p))
}

fn is_word(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

fn render_hint(label: &str, pipe_phrases: &str, limit: usize) -> String {
    let all: Vec<&str> = pipe_phrases.split('|').filter(|p| !p.is_empty()).collect();
    let shown: Vec<&str> = all.iter().copied().take(limit).collect();
    let more = if all.len() > shown.len() { ", ..." } else { "" };
    format!(" {label}: {}{more}", shown.join(", "))
}

fn match_word_prefix(chars: &[char], idx: usize, token: &str) -> Option<usize> {
    if idx > 0 && is_word(chars[idx - 1]) {
        return None;
    }
    let mut pos = idx;
    for expected in token.chars() {
        if chars.get(pos).copied() != Some(expected) {
            return None;
        }
        pos += 1;
    }
    if pos < chars.len() && is_word(chars[pos]) {
        return None;
    }
    Some(pos)
}

fn explicit_decision(text: &str) -> Option<&'static str> {
    let chars: Vec<char> = text.chars().collect();
    let decisions = [
        "not applicable",
        "no docs",
        "no doc",
        "updated",
        "created",
        "added",
        "unchanged",
        "변경 없음",
        "해당 없음",
    ];
    for idx in 0..chars.len() {
        let after_key = match_word_prefix(&chars, idx, "documentation")
            .or_else(|| match_word_prefix(&chars, idx, "impact"));
        let Some(mut pos) = after_key else { continue };
        let ws_start = pos;
        while pos < chars.len() && chars[pos].is_whitespace() {
            pos += 1;
        }
        if pos == ws_start {
            continue;
        }
        let Some(mut pos) = match_word_prefix(&chars, pos, "decision") else {
            continue;
        };
        while pos < chars.len() && chars[pos].is_whitespace() {
            pos += 1;
        }
        if !matches!(chars.get(pos), Some(':' | '=')) {
            continue;
        }
        pos += 1;
        while pos < chars.len() && chars[pos].is_whitespace() {
            pos += 1;
        }
        for decision in decisions {
            if match_word_prefix(&chars, pos, decision).is_some() {
                return Some(decision);
            }
        }
    }
    None
}

fn is_negation_end(chars: &[char], pos: usize) -> bool {
    if matches!(chars[pos], '.' | ';' | '(' | ')' | '[' | ']' | '\n') {
        return true;
    }
    let contrast = [
        "but", "however", "though", "although", "yet", "except", "whereas",
    ];
    if contrast
        .iter()
        .any(|w| match_word_prefix(chars, pos, w).is_some())
    {
        return true;
    }
    let sep_end = if chars[pos] == ',' {
        Some(pos + 1)
    } else {
        match_word_prefix(chars, pos, "and").or_else(|| match_word_prefix(chars, pos, "or"))
    };
    let Some(mut next) = sep_end else {
        return false;
    };
    let ws = next;
    while next < chars.len() && chars[next].is_whitespace() {
        next += 1;
    }
    if next == ws {
        return false;
    }
    let breaks = [
        "changed", "change", "updated", "update", "added", "add", "removed", "remove", "revised",
        "revise", "created", "create", "new", "the", "a", "an", "this", "that", "we", "i",
    ];
    breaks
        .iter()
        .any(|w| match_word_prefix(chars, next, w).is_some())
}

fn mask_negated_spans(text: &str) -> String {
    let orig: Vec<char> = text.chars().collect();
    let mut masked = orig.clone();
    let mut i = 0;
    while i < orig.len() {
        let neg_end =
            match_word_prefix(&orig, i, "without").or_else(|| match_word_prefix(&orig, i, "no"));
        if let Some(after) = neg_end {
            let mut end = after;
            while end < orig.len() && !is_negation_end(&orig, end) {
                end += 1;
            }
            for ch in &mut masked[i..end] {
                *ch = ' ';
            }
            i = after;
            continue;
        }
        if orig[i] == '없' {
            let mut end = i + 1;
            if orig.get(end..end + 3) == Some(&['습', '니', '다']) {
                end += 3;
            } else if matches!(orig.get(end), Some('음' | '이' | '는' | '다' | '었')) {
                end += 1;
            }
            let mut clause_start = 0;
            for j in 0..i {
                if matches!(
                    orig[j],
                    '.' | ';' | ':' | ',' | '(' | ')' | '[' | ']' | '\n'
                ) {
                    clause_start = j + 1;
                }
            }
            for ch in &mut masked[clause_start..end] {
                *ch = ' ';
            }
            i = end;
            continue;
        }
        i += 1;
    }
    masked.into_iter().collect()
}

fn find_word_spans(chars: &[char], pipe_terms: &str) -> Vec<(usize, usize)> {
    let terms: Vec<&str> = pipe_terms.split('|').collect();
    let mut spans = Vec::new();
    for idx in 0..chars.len() {
        for term in &terms {
            if let Some(end) = match_word_prefix(chars, idx, term) {
                spans.push((idx, end));
            }
        }
    }
    spans
}

fn has_durable_doc_change(text: &str) -> bool {
    let mut searchable = mask_negated_spans(text);
    for phrase in NO_DURABLE_DOC_REASONS.split('|') {
        searchable = searchable.replace(phrase, "");
    }
    let nouns = "planning|plan|requirements|requirement|spec|scope|acceptance criteria|product behavior|workflow policy|public contract|operator action|architecture|api contract|schema|migration|release|runbook|test plan";
    let verbs = "changed|change|updated|update|new|added|removed|revised|revise";
    for line in searchable.split('\n') {
        let chars: Vec<char> = line.chars().collect();
        let noun_spans = find_word_spans(&chars, nouns);
        let verb_spans = find_word_spans(&chars, verbs);
        if noun_spans
            .iter()
            .any(|&(ns, ne)| verb_spans.iter().any(|&(vs, ve)| ne <= vs || ve <= ns))
        {
            return true;
        }
        for noun in KO_NOUNS.split('|') {
            for (pos, _) in line.match_indices(noun) {
                let after = line[pos + noun.len()..].trim_start();
                if KO_VERBS.split('|').any(|v| after.starts_with(v)) {
                    return true;
                }
            }
        }
        for verb in KO_VERBS.split('|') {
            for (pos, _) in line.match_indices(verb) {
                let after = &line[pos + verb.len()..];
                if KO_NOUNS.split('|').any(|n| after.contains(n)) {
                    return true;
                }
            }
        }
    }
    false
}

fn records_skip_reason(text: &str) -> bool {
    if has_any(text, SKIP_PHRASES) || has_any(text, SCOPED_SKIP) {
        return true;
    }
    let trimmed = text.trim();
    LEADING_SKIP.split('|').any(|phrase| {
        trimmed.starts_with(phrase)
            || text.contains(&format!("; {phrase}"))
            || text.contains(&format!("\n{phrase}"))
    })
}

fn evaluate(evidence: &str) -> Vec<String> {
    let text = evidence.to_lowercase();
    if text.is_empty() {
        return vec![DOC_REQUIRED.into()];
    }
    let explicit = explicit_decision(&text);
    let decision_scope = explicit.unwrap_or(&text);
    if has_any(decision_scope, NO_DOC_DECISIONS) && has_durable_doc_change(&text) {
        return vec!["documentation evidence cannot use not-applicable/no-docs when it also names a durable planning, requirements, acceptance, workflow policy, public contract, operator, architecture, API, release, or test-plan change".into()];
    }
    let is_skip = match explicit {
        Some(val) => has_any(val, NO_DOC_DECISIONS),
        None => has_any(&text, NO_DOC_DECISIONS) || records_skip_reason(&text),
    };
    if is_skip && !has_any(&text, DOC_SKIP_APPROVAL_PHRASES) {
        return vec![DOC_SKIP_APPROVAL.into()];
    }
    let grounded = (text.contains(".md") || text.contains("docs/") || text.contains('/'))
        && has_any(&text, DOC_INSPECTION_PROOF)
        && has_any(&text, DOC_COVERAGE_STATE);
    if has_any(decision_scope, UNCHANGED_DECISIONS) && !grounded {
        return vec![format!(
            "documentation evidence can use unchanged only when it names the existing doc path it opened/inspected and states why that already-read doc covers the planning, behavior, contract, or acceptance change; a bare coverage claim is not enough.{}{}",
            render_hint("inspection proof is recognised on", DOC_INSPECTION_PROOF, 8),
            render_hint("and the coverage claim on", DOC_COVERAGE_STATE, 6),
        )];
    }
    let has_decision = has_any(
        &text,
        "updated|created|added|not applicable|unchanged|no doc update|no docs update|docs unchanged|source-of-truth updated|source of truth updated",
    );
    let names_target = has_any(
        &text,
        ".md|readme|agents|prd|spec|ard|runbook|wiki|source-of-truth|source of truth|docs/|workflows/|common/|platforms/|product-patterns/",
    );
    let explains_reason = has_any(
        &text,
        "because|reason|why|due to|changed|no durable|no user-visible|workflow policy|public contract|acceptance criteria|behavior|architecture|operator action|왜|이유|변경|문서 영향",
    );
    if has_decision && names_target && explains_reason {
        return Vec::new();
    }
    vec!["documentation evidence must name the documentation decision (updated/created/unchanged/not applicable), the affected source-of-truth doc path or doc class, and why that decision matches the behavior, workflow policy, public contract, or durable acceptance criteria changed".into()]
}
