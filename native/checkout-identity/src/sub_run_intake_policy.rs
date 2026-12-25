//! owner: sub-run intake title/text normalization, discussion parameter validation, and keep-checkout reason parsing.
//! allowed imports: serde_json, std::collections::BTreeSet, crate::python_text::PythonText, and super helpers.
//! forbidden imports: filesystem, process execution, environment reads, credentials, clocks, and writes.
//! callers/tests: sub_run_policy, sub_run_policy_tests, and test_agent_sub_run_policy_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use super::{opt_str, valid_runtime};
use crate::python_text::PythonText;
use serde_json::{json, Map, Value};
use std::collections::BTreeSet;

pub(super) struct SubRunIntakePolicy;

impl SubRunIntakePolicy {
    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "intake" if obj.len() == 3 => Self::intake(obj),
            "discuss" if obj.len() == 5 => Self::discuss(obj),
            "keep_reasons" if obj.len() == 3 => Self::keep_reasons(obj),
            _ => None,
        }
    }

    fn intake(obj: &Map<String, Value>) -> Option<Value> {
        let request = obj.get("request")?.as_str()?;
        let title = opt_str(obj.get("title")?)?;
        let text = request.trim_matches(PythonText::whitespace);
        if text.is_empty() || text.chars().count() > 20_000 || text.contains('\0') {
            return Some(json!({
                "valid": false,
                "error": "request must be non-empty and at most 20000 characters",
                "text": null,
                "title": null,
            }));
        }
        let first_line = PythonText::splitlines(text).first().copied().unwrap_or("");
        let raw_title = title.filter(|s| !s.is_empty()).unwrap_or(first_line);
        let mut line = raw_title
            .split(PythonText::whitespace)
            .filter(|part| !part.is_empty())
            .collect::<Vec<_>>()
            .join(" ");
        if line.chars().count() > 80 {
            line = format!("{}\u{2026}", line.chars().take(79).collect::<String>());
        }
        Some(json!({"valid": true, "error": null, "text": text, "title": line}))
    }

    fn discuss(obj: &Map<String, Value>) -> Option<Value> {
        let runtimes = obj
            .get("runtimes")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?;
        let question_len = obj.get("question_len")?.as_u64()?;
        let question_blank = obj.get("question_blank")?.as_bool()?;
        let timeout = match obj.get("timeout")? {
            Value::Null => None,
            Value::Number(num) => num.as_f64(),
            _ => return None,
        };
        let unique: BTreeSet<&str> = runtimes.iter().copied().collect();
        let error = if !(2..=3).contains(&runtimes.len())
            || unique.len() != runtimes.len()
            || runtimes.iter().any(|r| !valid_runtime(r))
        {
            Some("choose two or three distinct runtimes")
        } else if question_blank
            || question_len > 2000
            || !timeout.is_some_and(|t| t.is_finite() && t > 0.0 && t <= 1800.0)
        {
            Some(
                "question must be 1\u{2013}2000 characters and timeout must be 0\u{2013}1800 seconds",
            )
        } else {
            None
        };
        Some(json!({"valid": error.is_none(), "error": error}))
    }

    fn keep_reasons(obj: &Map<String, Value>) -> Option<Value> {
        let options = obj
            .get("options")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?;
        let runs: BTreeSet<&str> = obj
            .get("runs")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<BTreeSet<_>>>()?;
        let mut reasons = Map::new();
        for option in options {
            let (run, raw) = option.split_once(':').unwrap_or((option, ""));
            let cleaned = raw
                .split(PythonText::whitespace)
                .filter(|part| !part.is_empty())
                .collect::<Vec<_>>()
                .join(" ");
            if !runs.contains(run)
                || run.starts_with("subreq-")
                || cleaned.is_empty()
                || reasons.contains_key(run)
            {
                return Some(json!({
                    "valid": false,
                    "error": "--keep-checkout requires a unique RUN_ID:REASON for a sub run of this request",
                    "reasons": {},
                }));
            }
            let clipped: String = cleaned.chars().take(300).collect();
            reasons.insert(run.to_owned(), Value::String(clipped));
        }
        Some(json!({"valid": true, "error": null, "reasons": reasons}))
    }
}
