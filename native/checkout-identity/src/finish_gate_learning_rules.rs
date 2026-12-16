//! owner: FinishGateLearningRules; allowed imports: serde_json and Rust stdlib;
//! forbidden imports: filesystem writes, shells, providers, lifecycle authority;
//! callers/tests: agent_finish_gate_learning_validators, FinishGatePolicyBatch,
//! test_agent_finish_gate_learning_validators;
//! verification: retrospective check rules, skill slug normalization, causal/efficiency/memory checks.

use serde_json::{json, Value};
use std::collections::BTreeSet;

const NO_SKILL_IDS: &[&str] = &["none", "none_loaded", "no_skill_used"];
const KNOWN_LABELS: &[&str] = &[
    "skills checked", "outcome", "observation", "alignment evidence", "causal assessment",
    "learning decision", "memory decision", "memory reason", "memory record",
    "efficiency evidence", "efficiency cause", "efficiency reduction", "efficiency verification", "efficiency",
];
const GROUND_WORDS: &[&str] = &[
    "keep", "keeps", "kept", "retain", "retains", "retained", "preserve", "preserves", "preserved", "because", "since",
];
const ALREADY_VERBS: &[&str] = &[
    "cover", "covers", "covered", "enforce", "enforces", "enforced", "block", "blocks", "blocked",
    "validate", "validates", "validated", "handle", "handles", "handled", "check", "checks", "checked",
];

pub(super) struct FinishGateLearningRules;

impl FinishGateLearningRules {
    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let evidence = obj.get("evidence")?.as_str()?;
        let contract = obj.get("contract")?.as_str()?;
        let mem_contract = obj.get("memory_contract")?.as_str()?;
        let has_project = obj.get("has_project")?.as_bool()?;
        let allowed = Self::opt_str_vec(obj.get("allowed_skill_ids"))?;
        let loaded = Self::opt_str_vec(obj.get("loaded_skill_ids"))?;
        let (failures, store_ref) = if obj.get("memory_only").and_then(Value::as_bool) == Some(true) {
            Self::memory_failures(evidence, contract, mem_contract, has_project)
        } else {
            Self::retrospective(evidence, allowed.as_deref(), loaded.as_deref(), contract, mem_contract, has_project)
        };
        Some(json!({ "failures": failures, "memory_store_check": store_ref }))
    }

    pub(super) fn str_vec(value: &Value) -> Option<Vec<&str>> {
        value.as_array()?.iter().map(|v| v.as_str()).collect()
    }

    pub(super) fn opt_str_vec(value: Option<&Value>) -> Option<Option<Vec<&str>>> {
        match value { None | Some(Value::Null) => Some(None), Some(v) => Some(Some(Self::str_vec(v)?)) }
    }

    pub(super) fn retrospective(
        evidence: &str, allowed: Option<&[&str]>, loaded: Option<&[&str]>,
        contract: &str, mem_contract: &str, has_project: bool,
    ) -> (Vec<String>, Option<String>) {
        let text = evidence.trim();
        if text.is_empty() { return (vec!["retrospective check evidence is required".into()], None); }
        let skills_checked = Self::field(text, "skills checked");
        let outcome = Self::field(text, "outcome").to_lowercase();
        let observation = Self::field(text, "observation").to_lowercase();
        let missing: Vec<&str> = [("skills checked", &skills_checked), ("outcome", &outcome), ("observation", &observation)]
            .into_iter().filter_map(|(k, v)| v.is_empty().then_some(k)).collect();
        if !missing.is_empty() {
            return (vec![format!("retrospective check evidence must state {}", missing.join(", "))], None);
        }
        let mut failures = Vec::new();
        if !matches!(outcome.as_str(), "no_reusable_gap" | "reusable_gap" | "no_skill_used") {
            failures.push("retrospective check outcome must be no_reusable_gap, reusable_gap, or no_skill_used".into());
        }
        if !matches!(observation.as_str(), "not_needed" | "recorded") {
            failures.push("retrospective check observation must be not_needed or recorded".into());
        }
        if !failures.is_empty() { return (failures, None); }
        if outcome == "reusable_gap" && observation != "recorded" {
            failures.push("retrospective check with reusable_gap must record one skill observation before same-closeout maintenance".into());
        }
        if matches!(outcome.as_str(), "no_reusable_gap" | "no_skill_used") && observation != "not_needed" {
            failures.push(format!("retrospective check with {outcome} must use observation: not_needed"));
        }
        let raw_skills: Vec<&str> = skills_checked.split(',').map(str::trim).filter(|s| !s.is_empty()).collect();
        let norm_skills: Vec<String> = raw_skills.iter().map(|s| Self::normalize_skill_id(s)).collect();
        let is_no_skill = NO_SKILL_IDS.contains(&skills_checked.to_lowercase().as_str());
        if outcome == "no_skill_used" && !is_no_skill { failures.push("retrospective check with no_skill_used must set skills checked to none".into()); }
        if outcome != "no_skill_used" && is_no_skill { failures.push("retrospective check must name the skill or skills evaluated".into()); }
        if outcome != "no_skill_used" {
            if raw_skills.is_empty() || norm_skills.len() != raw_skills.len() || norm_skills.iter().any(String::is_empty) {
                failures.push("retrospective check skills checked must contain canonical skill slugs".into());
            } else {
                if let Some(allow) = allowed {
                    let unknown: Vec<&str> = raw_skills.iter().zip(&norm_skills)
                        .filter(|(_, n)| !allow.contains(&Self::normalize_skill_id(n).as_str())).map(|(&r, _)| r).collect();
                    if !unknown.is_empty() { failures.push(format!("retrospective check named unknown canonical skills: {}", unknown.join(", "))); }
                }
                if let Some(load) = loaded.filter(|l| !l.is_empty()) {
                    let mut set: BTreeSet<&str> = load.iter().copied().collect();
                    set.insert("retrospective_learning");
                    if !norm_skills.iter().any(|s| set.contains(s.as_str())) {
                        let list: Vec<&str> = set.into_iter().collect();
                        failures.push(format!("retrospective check must name at least one skill this run actually loaded; this run loaded {}", list.join(", ")));
                    }
                }
            }
        }
        failures.extend(Self::causal_failures(text, contract, &outcome));
        failures.extend(Self::efficiency_failures(text, &outcome));
        let (mf, store_ref) = Self::memory_failures(text, contract, mem_contract, has_project);
        failures.extend(mf);
        (failures, store_ref)
    }

    fn causal_failures(text: &str, mut contract: &str, outcome: &str) -> Vec<String> {
        if contract == "compact_v1" {
            if matches!(outcome, "no_reusable_gap" | "no_skill_used") {
                let d = Self::full_field(text, "learning decision");
                return if d.is_empty() || Self::ungrounded(&d) {
                    vec!["compact retrospective requires one grounded learning decision naming the observed check or owner".into()]
                } else { Vec::new() };
            }
            contract = "causal_v1";
        }
        if !matches!(contract, "legacy" | "causal_v1") { return vec![format!("unsupported retrospective contract: '{contract}'")]; }
        let labels = ["alignment evidence", "causal assessment", "learning decision"];
        if contract == "legacy" && !labels.iter().any(|l| !Self::field(text, l).is_empty()) { return Vec::new(); }
        let missing: Vec<&str> = labels.into_iter().filter(|l| Self::field(text, l).is_empty()).collect();
        if !missing.is_empty() { return vec![format!("retrospective causal assessment requires {}", missing.join(", "))]; }
        if contract == "causal_v1" && Self::ungrounded(&Self::full_field(text, "learning decision")) {
            return if outcome == "reusable_gap" {
                vec!["retrospective learning decision for reusable_gap must name the repair artifact and verification check, not a no-change dismissal".into()]
            } else {
                vec!["retrospective learning decision must name the specific existing check, rule, or owner kept (e.g. 'Keep existing <check/rule>; ...') or the owner repaired and its test (e.g. 'Repaired <owner> with <test>; no reusable skill gap'), or use reusable_gap when a skill document must change, not an ungrounded 'No skill change needed' dismissal".into()]
            };
        }
        Vec::new()
    }

    fn efficiency_failures(text: &str, outcome: &str) -> Vec<String> {
        let assessment = Self::field(text, "efficiency");
        let labels = ["efficiency evidence", "efficiency cause", "efficiency reduction", "efficiency verification"];
        if assessment.is_empty() && !labels.iter().any(|l| !Self::field(text, l).is_empty()) { return Vec::new(); }
        if !matches!(assessment.as_str(), "no_waste" | "unmeasured" | "improvement_needed") {
            return vec!["retrospective efficiency must be no_waste, unmeasured, or improvement_needed".into()];
        }
        let req = if assessment == "improvement_needed" { &labels[..] } else { &labels[..1] };
        let missing: Vec<&str> = req.iter().copied().filter(|l| Self::field(text, l).is_empty()).collect();
        let mut out = if missing.is_empty() { Vec::new() } else { vec![format!("retrospective efficiency requires {}", missing.join(", "))] };
        if assessment == "improvement_needed" && outcome != "reusable_gap" {
            out.push("retrospective efficiency improvement_needed requires reusable_gap and same-closeout maintenance".into());
        }
        out
    }

    fn memory_failures(text: &str, contract: &str, mem_contract: &str, has_project: bool) -> (Vec<String>, Option<String>) {
        let outcome = Self::field(text, "outcome").to_lowercase();
        let compact_ok = contract == "compact_v1" && matches!(outcome.as_str(), "no_reusable_gap" | "no_skill_used");
        let (dec, reason, reference) = (Self::field(text, "memory decision"), Self::field(text, "memory reason"), Self::field(text, "memory record"));
        if mem_contract == "decision_v1" && compact_ok && dec.is_empty() && reason.is_empty() && reference.is_empty() { return (Vec::new(), None); }
        if mem_contract == "legacy" { return (Vec::new(), None); }
        if mem_contract != "decision_v1" { return (vec![format!("unsupported project memory contract: '{mem_contract}'")], None); }
        if !matches!(dec.as_str(), "stored" | "not_needed") || reason.is_empty() {
            return (vec!["retrospective memory decision requires memory_decision (stored|not_needed) and memory_reason".into()], None);
        }
        if dec == "not_needed" {
            return (if reference.is_empty() { Vec::new() } else { vec!["memory_record must be absent for not_needed".into()] }, None);
        }
        let valid_ref = reference.split_once(':').is_some_and(|(id, dig)| {
            id.len() == 16 && dig.len() == 64
                && id.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
                && dig.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
        });
        if !has_project || !valid_ref { return (vec!["stored memory decision requires this project's memory_record as <id>:<digest>".into()], None); }
        (Vec::new(), Some(reference))
    }

    fn normalize_skill_id(value: &str) -> String {
        let mut raw = value.trim().to_owned();
        if raw.contains('/') || raw.contains('\\') {
            let parts: Vec<&str> = raw.split(['/', '\\']).filter(|p| !p.is_empty()).collect();
            for (idx, part) in parts.iter().enumerate().take(parts.len().saturating_sub(1)) {
                if matches!(*part, "skills" | "llm-skills") { raw = parts[idx + 1].to_owned(); break; }
            }
        }
        let mut norm = raw.trim().to_ascii_lowercase().replace('-', "_");
        if norm == "small_change" { norm = "agent_operating_skill".into(); }
        let b = norm.as_bytes();
        if (2..=81).contains(&b.len()) && b[0].is_ascii_lowercase() && b[1..].iter().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || *c == b'_') { norm } else { String::new() }
    }

    fn match_label_header(c: &[char], mut i: usize, label: &str) -> Option<usize> {
        while i < c.len() && c[i].is_whitespace() { i += 1; }
        for ch in label.chars() { if i < c.len() && c[i].to_ascii_lowercase() == ch { i += 1; } else { return None; } }
        while i < c.len() && c[i].is_whitespace() { i += 1; }
        if i >= c.len() || (c[i] != ':' && c[i] != '=') { return None; }
        i += 1;
        while i < c.len() && c[i].is_whitespace() { i += 1; }
        Some(i)
    }

    fn field(evidence: &str, label: &str) -> String {
        let c: Vec<char> = evidence.chars().collect();
        for p in 0..=c.len() {
            let start = if p == 0 { 0 } else if matches!(c[p - 1], ';' | '\n') { p } else { continue; };
            if let Some(vs) = Self::match_label_header(&c, start, label) {
                let ve = (vs..c.len()).find(|&q| matches!(c[q], ';' | '\n')).unwrap_or(c.len());
                if ve > vs { return c[vs..ve].iter().collect::<String>().trim().to_owned(); }
            }
        }
        String::new()
    }

    fn full_field(evidence: &str, label: &str) -> String {
        let c: Vec<char> = evidence.chars().collect();
        let low = label.to_ascii_lowercase();
        for p in 0..=c.len() {
            let start = if p == 0 { 0 } else if matches!(c[p - 1], ';' | '\n') { p } else { continue; };
            if let Some(vs) = Self::match_label_header(&c, start, &low) {
                for q in (vs + 1)..=c.len() {
                    let stop = q == c.len() || c[q] == '\n'
                        || (c[q] == ';' && KNOWN_LABELS.iter().any(|&other| other != low && Self::match_label_header(&c, q + 1, other).is_some()));
                    if stop { return c[vs..q].iter().collect::<String>().trim().to_owned(); }
                }
            }
        }
        Self::field(evidence, label)
    }

    fn ungrounded(decision: &str) -> bool {
        let cleaned = decision.trim().trim_matches(|c| matches!(c, '"' | '\'' | '`' | '-' | '.' | ';' | ':' | ' '));
        if cleaned.is_empty() { return true; }
        let low = cleaned.to_ascii_lowercase();
        let tokens: Vec<&str> = low.split(|c: char| c.is_whitespace() || c == '_').filter(|t| !t.is_empty()).collect();
        let bare = matches!(low.as_str(), "none" | "n/a" | "na" | "no-op" | "noop" | "nothing" | "skip" | "skipped")
            || (tokens.len() == 2 && tokens[0] == "not" && matches!(tokens[1], "needed" | "applicable" | "required"))
            || (tokens.first() == Some(&"no") && tokens.get(1).is_some_and(|w| matches!(*w, "change" | "changes" | "update" | "updates" | "action" | "edit" | "edits" | "modification" | "modifications"))
                && match &tokens[2..] {
                    [] => true,
                    [a] => matches!(*a, "is" | "are" | "needed" | "required" | "necessary" | "warranted"),
                    [a, b] => matches!(*a, "is" | "are") && matches!(*b, "needed" | "required" | "necessary" | "warranted"),
                    _ => false,
                });
        if bare { return true; }
        if let Some(rem) = Self::strip_no_change_prefix(&low) { return !Self::has_grounding(rem); }
        false
    }

    fn strip_no_change_prefix(s: &str) -> Option<&str> {
        let mut rest = s.strip_prefix("no")?;
        if !rest.starts_with(char::is_whitespace) { return None; }
        rest = rest.trim_start();
        for opt in ["additional", "further"] {
            if let Some(r) = rest.strip_prefix(opt).filter(|r| r.starts_with(char::is_whitespace)) { rest = r.trim_start(); break; }
        }
        if let Some(r) = rest.strip_prefix("canonical").filter(|r| r.starts_with(char::is_whitespace)) { rest = r.trim_start(); }
        let nouns = ["skill-doc", "skill doc", "skill file", "documentation", "script.md", "skill.md", "guidance", "skill", "rule", "doc"];
        rest = nouns.iter().find_map(|n| rest.strip_prefix(n))?;
        if let Some(r) = rest.strip_prefix(|c: char| c.is_whitespace()).map(str::trim_start)
            .and_then(|r| r.strip_prefix("or")).filter(|r| r.starts_with(char::is_whitespace))
        {
            if let Some(r2) = ["documentation", "guidance", "skill", "rule", "doc"].iter().find_map(|n| r.trim_start().strip_prefix(n)) { rest = r2; }
        }
        if !rest.starts_with(char::is_whitespace) { return None; }
        let rem = ["modifications", "modification", "changes", "change", "updates", "update", "edits", "edit", "action"].iter().find_map(|v| rest.trim_start().strip_prefix(v))?;
        rem.chars().next().map_or(true, |c| !c.is_alphanumeric() && c != '_').then_some(rem)
    }

    fn has_grounding(s: &str) -> bool {
        let words: Vec<&str> = s.split(|c: char| !c.is_alphanumeric() && c != '_').filter(|w| !w.is_empty()).collect();
        if words.iter().any(|w| GROUND_WORDS.contains(w)) || words.windows(2).any(|w| w[0] == "already" && ALREADY_VERBS.contains(&w[1])) { return true; }
        if words.iter().any(|w| w.split_once('_').is_some_and(|(a, b)| !a.is_empty() && !b.is_empty() && a.bytes().all(|x| x.is_ascii_lowercase() || x.is_ascii_digit()) && b.bytes().all(|x| x.is_ascii_lowercase() || x.is_ascii_digit() || x == b'_'))) { return true; }
        if s.split_whitespace().any(|t| {
            let trimmed = t.trim_matches(|c: char| !c.is_ascii_alphanumeric() && !matches!(c, '_' | '.' | '-' | '/'));
            matches!(trimmed, "skill.md" | "agents.md" | "readme.md")
                || trimmed.split_once('/').is_some_and(|(a, b)| !a.is_empty() && !b.is_empty() && a.bytes().chain(b.bytes()).all(|x| x.is_ascii_alphanumeric() || matches!(x, b'_' | b'.' | b'-' | b'/')))
        }) { return true; }
        s.split(|c: char| !c.is_ascii_alphanumeric() && c != '-' && c != '_').any(|t| {
            ["issue", "ac", "pr", "t"].iter().any(|p| {
                t.strip_prefix(p).map(|r| r.strip_prefix(['-', '_']).unwrap_or(r))
                    .is_some_and(|r| !r.is_empty() && r.bytes().all(|b| b.is_ascii_digit()))
            })
        })
    }
}
