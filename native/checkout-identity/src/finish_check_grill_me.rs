//! Owner: finish check-step request-intake and Grill-Me policy validation.
//! Allowed imports: serde_json only.
//! Forbidden imports: filesystem, shells, providers, or lifecycle state writes.
//! Callers/tests: finish_check_steps and agent_finish_check_steps; test_finish_check_steps_native_callers.
//! Verification: focused Python adapter tests and rustfmt --check.

use serde_json::{json, Value};

const GRILL_ME_GATES: &[&str] = &[
    "grill-me if needed",
    "grill-me",
    "question drill if needed",
    "ask blockers",
    "question drill",
    "clarification drill",
];
const LEGACY_GRILL_FLAGS: &str =
    "grill_me: true|grill_me true|question_drill: true|question_drill true";
const GRILL_SKILL: &str = "grill-me|grill me|grillme|/grilling|grilling|그릴미";
const GRILL_SESSION: &str =
    "skill|/grilling|grilling|session|started|ran|used|invocation|invoked|output|result";
const GRILL_OUTCOME: &str = "completed|asked|answered|blocker|questions|one question|recommended answer|feedback|decisions|resolved|no blockers|clarified";

pub(super) struct FinishGrillMe;

impl FinishGrillMe {
    pub(super) fn grill_me_check(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 2 {
            return None;
        }
        match obj.get("mode")?.as_str()? {
            "requested" => {
                Some(json!({"requested": Self::grill_me_requested(obj.get("text")?.as_str()?)}))
            }
            "skill_evidence" => {
                Some(json!({"failures": Self::skill_failures(obj.get("evidence")?.as_str()?)}))
            }
            _ => None,
        }
    }

    pub(super) fn request_intake(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 7 {
            return None;
        }
        let request_classified = obj.get("request_classified")?.as_bool()?;
        let classification_evidence = obj.get("classification_evidence")?.as_str()?;
        // Resolved classified routes use Python None for an absent blocker.
        let block_reason = match obj.get("block_reason")? {
            Value::Null => "",
            value => value.as_str()?,
        };
        let clarification_required = obj.get("clarification_required")?.as_bool()?;
        let request_text = obj.get("request_text")?.as_str()?;
        let classification = obj.get("request_classification")?.as_object()?;
        let gate_evidence = obj.get("gate_evidence")?.as_object()?;

        let mut signals = Vec::new();
        let mut missed: Vec<String> = Vec::new();
        let mut failures: Vec<String> = Vec::new();
        let mut push_missed = |name: &str| {
            if !missed.iter().any(|m| m == name) {
                missed.push(name.to_owned());
            }
        };
        if request_classified && classification_evidence.is_empty() {
            push_missed("request intake");
            signals.push(Self::signal(
                "FAIL",
                "request intake",
                "missed",
                "--request-classified used without classification evidence",
            ));
            failures.push("--request-classified used without classification evidence".into());
        }
        if !block_reason.is_empty() {
            push_missed("request intake");
            signals.push(Self::signal(
                "FAIL",
                "request intake",
                "failed",
                block_reason,
            ));
            failures.push(block_reason.to_owned());
        }
        let class_grill = Self::truthy(classification.get("grill_me"))
            || Self::truthy(classification.get("question_drill"));
        let grill_required =
            class_grill || clarification_required || Self::grill_me_requested(request_text);
        let found_gate = GRILL_ME_GATES.iter().copied().find(|g| {
            gate_evidence
                .get(*g)
                .and_then(Value::as_str)
                .is_some_and(|s| !s.is_empty())
        });
        if grill_required {
            if let Some(gate) = found_gate {
                let ev = gate_evidence.get(gate)?.as_str()?;
                let ev_failures = Self::skill_failures(ev);
                if ev_failures.is_empty() {
                    signals.push(Self::signal(
                        "SUCCESS",
                        "grill-me",
                        "executed",
                        &format!("{gate}: {ev}"),
                    ));
                } else {
                    push_missed("grill-me");
                    for f in ev_failures {
                        signals.push(Self::signal("FAIL", "grill-me", "failed", &f));
                        failures.push(f);
                    }
                }
            } else {
                push_missed("grill-me");
                signals.push(Self::signal(
                    "FAIL",
                    "grill-me",
                    "missed",
                    "request classification required the Grill-Me protocol but no Grill-Me evidence was provided",
                ));
                failures.push(
                    "Grill-Me protocol was required by request classification but no Grill-Me gate evidence was provided".into(),
                );
            }
        }
        Some(json!({
            "grill_me_required": grill_required,
            "signals": signals,
            "missed_gates": missed,
            "failures": failures,
        }))
    }

    fn has_any(text: &str, pipe: &str) -> bool {
        pipe.split('|').any(|p| text.contains(p))
    }

    fn is_word(c: char) -> bool {
        c.is_alphanumeric() || c == '_'
    }

    fn truthy(value: Option<&Value>) -> bool {
        match value {
            Some(Value::Bool(true)) => true,
            Some(Value::String(s)) => s.trim_matches(Self::space).eq_ignore_ascii_case("true"),
            _ => false,
        }
    }

    fn signal(kind: &str, gate: &str, status: &str, evidence: &str) -> Value {
        json!({"gate": gate, "signal": kind, "status": status, "evidence": evidence})
    }

    fn match_word(chars: &[char], i: usize, word: &str) -> Option<usize> {
        if i > 0 && Self::is_word(chars[i - 1]) {
            return None;
        }
        let mut p = i;
        for ch in word.chars() {
            if chars.get(p).copied() != Some(ch) {
                return None;
            }
            p += 1;
        }
        (p == chars.len() || !Self::is_word(chars[p])).then_some(p)
    }

    fn space(c: char) -> bool {
        // Python str.strip and regex \s also include the four ASCII separators.
        c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}')
    }

    fn skip_ws(chars: &[char], mut i: usize) -> usize {
        while i < chars.len() && Self::space(chars[i]) {
            i += 1;
        }
        i
    }

    fn match_grill_token(chars: &[char], i: usize) -> Option<usize> {
        if i > 0 && Self::is_word(chars[i - 1]) {
            return None;
        }
        let mut p = i;
        for ch in "grill".chars() {
            if chars.get(p).copied() != Some(ch) {
                return None;
            }
            p += 1;
        }
        if matches!(chars.get(p), Some('-' | ' ')) {
            p += 1;
        }
        for ch in "me".chars() {
            if chars.get(p).copied() != Some(ch) {
                return None;
            }
            p += 1;
        }
        (p == chars.len() || !Self::is_word(chars[p])).then_some(p)
    }

    fn grill_me_requested(text: &str) -> bool {
        let lower = text.to_lowercase();
        if Self::has_any(&lower, LEGACY_GRILL_FLAGS) {
            return true;
        }
        if !Self::has_any(
            &lower,
            "grill|ask me questions|help define requirements|question drill|그릴미",
        ) {
            return false;
        }
        let c: Vec<char> = lower.chars().collect();
        for i in 0..c.len() {
            if !matches!(c[i], 'g' | 'a' | 'h' | 'q' | 'r' | 'u' | 'i' | 's' | 'd') {
                continue;
            }
            for phrase in [
                "grill me",
                "ask me questions",
                "help define requirements",
                "question drill",
            ] {
                if Self::match_word(&c, i, phrase).is_some() {
                    return true;
                }
            }
            if ["run", "use", "invoke", "start", "do"]
                .iter()
                .find_map(|v| Self::match_word(&c, i, v))
                .is_some_and(|e| {
                    let mut p = Self::skip_ws(&c, e);
                    if p == e {
                        return false;
                    }
                    if let Some(te) = Self::match_word(&c, p, "the") {
                        let np = Self::skip_ws(&c, te);
                        if np > te {
                            p = np;
                        }
                    }
                    Self::match_grill_token(&c, p).is_some()
                })
            {
                return true;
            }
            if let Some(ge) = Self::match_grill_token(&c, i) {
                let p = Self::skip_ws(&c, ge);
                if p > ge
                    && ["this", "me", "my", "us", "please"]
                        .iter()
                        .any(|w| Self::match_word(&c, p, w).is_some())
                {
                    return true;
                }
            }
        }
        for (pos, _) in lower.match_indices("그릴미") {
            let after = lower[pos + "그릴미".len()..].trim_start_matches(Self::space);
            if [
                "해줘",
                "해주세요",
                "해",
                "하자",
                "돌려",
                "실행",
                "써",
                "질문",
            ]
            .iter()
            .any(|s| after.starts_with(s))
            {
                return true;
            }
        }
        false
    }

    fn skill_failures(evidence: &str) -> Vec<String> {
        let text = evidence.to_lowercase();
        if text.is_empty()
            || (Self::has_any(&text, GRILL_SKILL)
                && Self::has_any(&text, GRILL_SESSION)
                && Self::has_any(&text, GRILL_OUTCOME))
        {
            return Vec::new();
        }
        vec!["Grill-Me evidence must name the Grill-Me protocol, skill, or /grilling session and its output; unstructured manual blocker questions alone are not enough".into()]
    }
}

#[cfg(test)]
#[test]
fn intake_matches_python_whitespace_and_keeps_every_request_form() {
    for text in [
        "use\u{1f}the\u{1d}grill-me",
        "그릴미\u{1e}해주세요",
        "grillme please",
        "ask me questions",
        "HELP DEFINE REQUIREMENTS",
        "question drill",
        "question_drill: true",
    ] {
        assert!(FinishGrillMe::grill_me_requested(text), "{text}");
    }
    assert!(FinishGrillMe::truthy(Some(&json!("\u{1c}TrUe"))));
    assert!(!FinishGrillMe::grill_me_requested("mygrill me"));
}

#[cfg(test)]
#[test]
fn resolved_classification_accepts_null_without_skipping_grill_checks() {
    let mut input = json!({"request_classified":true,"classification_evidence":"clear-scoped",
        "block_reason":null,"clarification_required":false,"request_text":"",
        "request_classification":{},"gate_evidence":{}});
    let resolved = FinishGrillMe::request_intake(&input).unwrap();
    assert_eq!(resolved["failures"], json!([]));
    input["request_classification"] = json!({"question_drill":true});
    let required = FinishGrillMe::request_intake(&input).unwrap();
    assert_eq!(required["missed_gates"], json!(["grill-me"]));
    input["block_reason"] = json!(false);
    assert!(FinishGrillMe::request_intake(&input).is_none());
}
