//! Owner: project ordinary trend run sources into normalized run metadata.
//! Allowed imports: Python text and UTC helpers, SHA-256, JSON.
//! Forbidden imports: filesystem, database, network and provider clients.
//! Callers/tests: status trend completion probe and observability report tests.
use crate::python_text::PythonText;
use serde_json::Value;
use std::borrow::Cow;

#[path = "status_trend_normalized_runs.rs"]
pub(super) mod normalized_runs;

// Python's "value or fallback" applied to projected scalar JSON.
fn present(value: &Value) -> Option<&Value> {
    match value {
        Value::Null | Value::Bool(false) => None,
        Value::String(s) if s.is_empty() => None,
        Value::Array(items) if items.is_empty() => None,
        Value::Object(items) if items.is_empty() => None,
        Value::Number(n) if n.as_f64() == Some(0.0) => None,
        other => Some(other),
    }
}

fn scalar<'a>(value: Option<&'a Value>, default: &'a str) -> Option<Cow<'a, str>> {
    match value {
        None => Some(Cow::Borrowed(default)),
        Some(Value::String(s)) => Some(Cow::Borrowed(s)),
        Some(Value::Bool(true)) => Some(Cow::Borrowed("True")),
        Some(Value::Number(n)) if n.is_i64() || n.is_u64() => Some(Cow::Owned(n.to_string())),
        _ => None,
    }
}

fn generation(value: Option<&Value>) -> Option<i64> {
    match value {
        None => Some(0),
        Some(Value::Number(n)) if n.is_f64() => {
            let value = n.as_f64()?;
            (value >= i64::MIN as f64 && value < -(i64::MIN as f64)).then(|| value.trunc() as i64)
        }
        Some(Value::Number(n)) => n.as_i64(),
        Some(Value::Bool(b)) => Some(i64::from(*b)),
        Some(Value::String(s)) => {
            // Stay below every configurable Python conversion limit. int()
            // accepts non-ASCII whitespace but rejects ASCII file separators.
            if s.len() > 640 {
                return None;
            }
            let text = s.trim_matches(|ch: char| {
                matches!(ch, ' ' | '\t' | '\n' | '\r' | '\x0b' | '\x0c')
                    || (!ch.is_ascii() && PythonText::whitespace(ch))
            });
            let normalized;
            let text = if text.is_ascii() {
                text
            } else {
                normalized = text
                    .chars()
                    .map(|ch| {
                        if ch.is_ascii() {
                            ch
                        } else {
                            PythonText::decimal_value(ch)
                                .map_or('?', |digit| char::from(b'0' + digit))
                        }
                    })
                    .collect::<String>();
                normalized.as_str()
            };
            let digits = text.strip_prefix(['+', '-']).unwrap_or(text);
            if !digits
                .split('_')
                .all(|group| !group.is_empty() && group.bytes().all(|b| b.is_ascii_digit()))
            {
                return Some(0);
            }
            if text.contains('_') {
                text.replace('_', "").parse().ok()
            } else {
                text.parse().ok()
            }
        }
        _ => None,
    }
}

pub(super) fn project(sources: &Value) -> Option<Value> {
    let mut runs = Vec::new();
    normalized_runs::append_runs(sources, &mut runs, usize::MAX)?;
    Some(Value::Object(serde_json::Map::from_iter([(
        "runs".into(),
        Value::Array(runs),
    )])))
}

#[cfg(test)]
mod tests {
    use super::{generation, normalized_runs as bounded};
    use serde_json::json;

    #[test]
    fn ordinary_metadata_borrows_text_and_declines_unsupported_scalars() {
        use super::{scalar, Cow};
        let text = json!("한글");
        assert!(matches!(
            scalar(Some(&text), ""),
            Some(Cow::Borrowed("한글"))
        ));
        assert_eq!(scalar(None, "fallback").unwrap(), "fallback");
        assert_eq!(scalar(Some(&json!(true)), "").unwrap(), "True");
        assert_eq!(scalar(Some(&json!(-12)), "").unwrap(), "-12");
        assert!(scalar(Some(&json!(1.2)), "").is_none());
        assert!(scalar(Some(&json!([])), "").is_none());
    }

    #[test]
    fn report_limit_counts_only_normalized_rows_across_projects() {
        let source = json!({"runs":[["skip", {}, {}, 0, 0],
            ["keep", {"started_at":"2026-01-01T00:00:00Z"}, {}, 1, 0]]});
        let mut rows = vec![json!("previous")];
        bounded::append_runs(&source, &mut rows, 2).unwrap();
        assert_eq!(rows.len(), 2);
        assert_eq!(rows[1], super::project(&source).unwrap()["runs"][0]);
        assert!(bounded::append_runs(&source, &mut rows, 2).is_none());
        assert_eq!(rows.len(), 2);
        assert!(bounded::append_runs(&json!({"runs":[[]]}), &mut rows, 3).is_none());
    }

    #[test]
    fn empty_registry_fields_select_timestamp_and_session_defaults() {
        let mut source = json!({"runs":[["run",{"started_at":[], "resume_generation":{}, "state":-0.0},
            {"timestamp":"2024-01-01","runtime_session":{"resume_generation":3, "model":{}},
             "work":{"id":[], "previous_action":{}}},0,0]]});
        let result = super::project(&source).unwrap();
        let row = &result["runs"][0];
        assert_eq!(row["same_work_mode"], "continuation");
        assert_eq!(row["work_id"], "run");
        assert_eq!(row["state"], "unknown");
        assert_eq!(row["stamped_model"], "");
        source["runs"][0][1]["started_at"] = json!(["unknown"]);
        assert!(super::project(&source).is_none());
    }

    #[test]
    fn resume_values_preserve_continuation_decisions() {
        for (raw, expected) in [
            (" +0_03\t", 3),
            ("-1_000", -1000),
            ("1__2", 0),
            ("+_2", 0),
            ("1_", 0),
            ("1.5", 0),
            ("\x1c2", 0),
            ("unknown", 0),
            ("１２", 12),
            ("\u{2003}+١_２\u{a0}", 12),
            ("²", 0),
            ("１__٢", 0),
        ] {
            assert_eq!(generation(Some(&json!(raw))), Some(expected));
        }
        assert_eq!(generation(Some(&json!(-3.9))), Some(-3));
        assert_eq!(generation(Some(&json!(1e30))), None);
        assert!(super::present(&json!(-0.0)).is_none());
        for raw in ["9223372036854775808", "９223372036854775808"] {
            assert_eq!(generation(Some(&json!(raw))), None);
        }
    }
}
