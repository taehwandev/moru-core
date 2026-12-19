//! Owner: finish-gate test evidence validation (structured and unstructured).
//! Allowed imports: serde_json, std collections, and private matcher submodules.
//! Forbidden imports: filesystem, shells, providers, or lifecycle state writes.
//! Callers/tests: agent_finish_gate_doc_test_validators.validate_tests; test_finish_test_gate_native_callers.
//! Verification: focused Python adapter tests and rustfmt --check.

#[path = "finish_test_gate_negation.rs"]
mod negation;
#[path = "finish_test_gate_results.rs"]
mod results;

use negation::NegationMatcher as M;
use results::ResultMatcher as R;
use serde_json::{json, Value};
use std::collections::HashMap;

const STRUCTURED_FIELDS: &[&str] = &["executed", "passed", "failed", "skipped", "exit_code"];
const TEST_SIGNAL: &str =
    "test|pytest|unittest|unit|integration|regression|smoke|verification|manual|not applicable";
const TEST_PASSED: &str = "passed|pass|0 failures|no failures|green|성공|통과";
const SKIPPED_WORDS: &str = "skipped|not run|unable|cannot run";
const EXPLAINED_SKIP: &str = "because|reason|not applicable|docs-only|no useful test|by design|environment-gated|environment gated|intentional|설계|의도|환경";
const FAILING_ZERO_MSG: &str = "tests evidence reports zero tests run, negated/skipped execution, a nonzero failure/error count, or a nonzero exit status and cannot satisfy a passing tests gate";
const RESULT_REQ_MSG: &str = "tests evidence claims a check ran but is not falsifiable: name either a passing result (exit 0, a positive verification count such as \"1163 tests\" or \"35 captured stills\", a unit-qualified ratio such as \"14/14 frames\", explicit zero-error output such as \"0 console errors\", \"0 findings\", \"검증 0건 오류\", \"failed []\", or an executed script with pass outcome such as \"node tools/check.mjs passed\") or a recognized test runner/selector. A pass word alone is equally true of a suite that never ran";

pub(super) fn validate(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    if obj.len() != 2 {
        return None;
    }
    let evidence = obj.get("evidence")?.as_str()?;
    // The scanner uses lowercase offsets to preserve original values in diagnostics.
    if !evidence.is_ascii() && evidence.chars().any(|c| c.to_lowercase().count() != 1) {
        return None;
    }
    let fields = match obj.get("fields")? {
        Value::Null => None,
        Value::Object(map) => {
            let mut out = HashMap::new();
            for (k, v) in map {
                if let Some(s) = v.as_str() {
                    out.insert(k.clone(), s.to_owned());
                } else if !v.is_null() {
                    return None;
                }
            }
            Some(out)
        }
        _ => return None,
    };
    Some(json!({"failures": evaluate(evidence, fields.as_ref())}))
}

fn has_any(text: &str, pipe: &str) -> bool {
    pipe.split('|').any(|p| text.contains(p))
}

fn py_repr(raw: &str) -> String {
    if raw.contains('\'') && !raw.contains('"') {
        format!("\"{raw}\"")
    } else {
        format!("'{}'", raw.replace('\\', "\\\\").replace('\'', "\\'"))
    }
}

fn parse_structured(
    evidence: &str,
    fields: Option<&HashMap<String, String>>,
) -> (HashMap<String, String>, Vec<char>) {
    let mut parsed = HashMap::new();
    if let Some(map) = fields {
        for &name in STRUCTURED_FIELDS {
            if let Some(v) = map.get(name).map(|s| s.trim()).filter(|s| !s.is_empty()) {
                parsed.insert(name.to_owned(), v.to_owned());
            }
        }
    }
    let use_inline = parsed.is_empty();
    let lower = evidence.to_lowercase();
    let chars: Vec<char> = lower.chars().collect();
    let orig: Vec<char> = evidence.chars().collect();
    let mut spans = Vec::new();
    let mut i = 0;
    while i < chars.len() {
        let hit = STRUCTURED_FIELDS
            .iter()
            .find_map(|&k| M::match_word(&chars, i, k).map(|e| (k, e)));
        if let Some((k, e)) = hit {
            let mut p = M::skip_ws(&chars, e);
            if chars.get(p) == Some(&'=') {
                p = M::skip_ws(&chars, p + 1);
                let vs = p;
                while p < chars.len() && !chars[p].is_whitespace() && !matches!(chars[p], ';' | ',')
                {
                    p += 1;
                }
                if p > vs {
                    spans.push((i, p));
                    if use_inline && orig[i..e].iter().copied().eq(k.chars()) {
                        let val: String = orig[vs..p].iter().collect();
                        parsed.insert(k.to_owned(), val.trim().to_owned());
                    }
                    i = p;
                    continue;
                }
            }
        }
        i += 1;
    }
    let mut rem = Vec::new();
    let mut last = 0;
    for (s, e) in spans {
        rem.extend_from_slice(&chars[last..s]);
        last = e;
    }
    rem.extend_from_slice(&chars[last..]);
    (parsed, rem)
}

fn evaluate_structured(structured: &HashMap<String, String>, rem: &[char]) -> Vec<String> {
    let missing: Vec<&str> = STRUCTURED_FIELDS
        .iter()
        .copied()
        .filter(|n| !structured.contains_key(*n))
        .collect();
    if !missing.is_empty() {
        return vec![format!(
            "tests structured evidence requires executed, passed, failed, skipped, and exit_code; missing: {}",
            missing.join(", ")
        )];
    }
    let mut counts = HashMap::new();
    for &name in STRUCTURED_FIELDS {
        let raw = &structured[name];
        let digits = raw.strip_prefix('-').unwrap_or(raw);
        if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_digit()) {
            return vec![format!(
                "tests structured field {name} must be an integer, got {}",
                py_repr(raw)
            )];
        }
        let Ok(v) = raw.parse::<i128>() else {
            return vec![format!(
                "tests structured field {name} must be an integer, got {}",
                py_repr(raw)
            )];
        };
        counts.insert(name, v);
    }
    if ["executed", "passed", "failed", "skipped"]
        .iter()
        .any(|k| counts[k] < 0)
    {
        return vec![
            "tests structured counts (executed, passed, failed, skipped) cannot be negative".into(),
        ];
    }
    if counts["exit_code"] != 0
        || counts["failed"] > 0
        || counts["executed"] <= 0
        || counts["passed"] <= 0
    {
        return vec![FAILING_ZERO_MSG.into()];
    }
    if counts["passed"] + counts["failed"] > counts["executed"] {
        return vec![
            "tests structured counts are inconsistent: passed + failed exceeds executed".into(),
        ];
    }
    if M::has_hard_neg(rem) || M::has_failing_or_zero(rem) || M::ratio_verdict(rem).1 {
        return vec![FAILING_ZERO_MSG.into()];
    }
    Vec::new()
}

fn evaluate(evidence: &str, fields: Option<&HashMap<String, String>>) -> Vec<String> {
    let (structured, rem) = parse_structured(evidence, fields);
    if !structured.is_empty() {
        return evaluate_structured(&structured, &rem);
    }
    let text = evidence.to_lowercase();
    if text.is_empty() {
        return Vec::new();
    }
    let c: Vec<char> = text.chars().collect();
    if M::has_negation(&c) {
        return vec![FAILING_ZERO_MSG.into()];
    }
    let res = R::has_result(&c);
    let run = R::has_runner(&c);
    let signal = has_any(&text, TEST_SIGNAL) || res || run;
    let skipped = has_any(&text, SKIPPED_WORDS);
    let explained = has_any(&text, EXPLAINED_SKIP);
    let passed = has_any(&text, TEST_PASSED);
    let claims = !text.contains("not applicable") && !(skipped && explained);
    if claims && (M::has_failing_or_zero(&c) || M::ratio_verdict(&c).1) {
        return vec![FAILING_ZERO_MSG.into()];
    }
    if signal && (!skipped || explained || passed) {
        return if claims && !res && !run {
            vec![RESULT_REQ_MSG.into()]
        } else {
            Vec::new()
        };
    }
    let sig_hint: Vec<&str> = TEST_SIGNAL.split('|').take(8).collect();
    let pass_hint: Vec<&str> = TEST_PASSED.split('|').take(6).collect();
    vec![format!(
        "tests evidence must name the test/check run or explain skipped/not-applicable tests with a reason. accepted wording includes: {}, ... a run that passed also clears it on: {}, ...",
        sig_hint.join(", "),
        pass_hint.join(", "),
    )]
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn structured_fields_precede_inline_and_expanding_case_declines() {
        let evidence = "executed=2 passed=2 failed=0 skipped=0 exit_code=0";
        for fields in [json!({}), json!({"check": "unit"}), Value::Null] {
            assert_eq!(
                validate(&json!({"evidence": evidence, "fields": fields})),
                Some(json!({"failures": []}))
            );
        }
        let explicit = json!({"executed": "1"});
        let reply = validate(&json!({"evidence": evidence, "fields": explicit})).unwrap();
        assert_eq!(reply["failures"].as_array().unwrap().len(), 1);
        assert_eq!(
            validate(&json!({"evidence": "İ executed=1", "fields": null})),
            None
        );
    }
}
