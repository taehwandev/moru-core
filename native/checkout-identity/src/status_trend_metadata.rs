//! Owner: project ordinary trend run sources into normalized run metadata.
//! Allowed imports: Python text and UTC helpers, SHA-256, JSON and projection budget.
//! Forbidden imports: filesystem, database, network and provider clients.
//! Callers/tests: status trend completion probe and observability report tests.
use super::status_trend_run_files::projection_budget::ProjectionBudget;
use crate::python_text::PythonText;
use serde_json::{json, Value};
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

pub(super) fn read(
    request: &Value,
    mut sources: impl FnMut(&Value) -> Option<Value>,
) -> Option<Value> {
    let Some(states) = request.get("state_dirs") else {
        return project(&sources(request)?);
    };
    let states = states.as_array()?;
    if request.as_object()?.len() != 1 || !(2..=8).contains(&states.len()) {
        return None;
    }
    // Reserve all bindings, separators and the completion envelope before reading.
    // A declined project is null, distinct from a valid project with zero runs.
    let mut budget = ProjectionBudget::new(1024 * 1024 - 128);
    let mut groups = Vec::with_capacity(states.len());
    for (index, state) in states.iter().enumerate() {
        let state = state.as_str()?;
        if !state.starts_with('/')
            || !state.ends_with("/.moru")
            || state.contains('\0')
            || state.split('/').any(|part| part == "..")
        {
            return None;
        }
        let group = json!({"index": index, "state_dir": state, "runs": null});
        budget.reserve_row(&group)?;
        groups.push(group);
    }
    for group in &mut groups {
        let input = json!({"state_dir": group["state_dir"]});
        let Some(mut result) = sources(&input).and_then(|rows| project(&rows)) else {
            continue;
        };
        if budget.reserve_row(&result["runs"]).is_none() {
            continue;
        }
        group["runs"] = result["runs"].take();
    }
    Some(json!({"groups": groups}))
}

fn project(sources: &Value) -> Option<Value> {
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
    fn grouped_metadata_binds_aliases_and_declines_only_unreadable_sources() {
        let request = json!({"state_dirs":["/a/.moru","/b/.moru","/c/.moru","/a/.moru"]});
        let mut calls = Vec::new();
        let result = super::read(&request, |source| {
            calls.push(source["state_dir"].clone());
            match source["state_dir"].as_str()? {
                "/b/.moru" => None,
                "/c/.moru" => Some(json!({"runs":[]})),
                _ => Some(json!({"runs":[["run", {}, {
                    "timestamp":"2026-01-02", "prompt":"private input", "request":"private text"
                }, 1, 0]]})),
            }
        })
        .unwrap();
        assert_eq!(json!(calls), request["state_dirs"]);
        assert!(!result.to_string().contains("private"));
        for (i, row) in result["groups"].as_array().unwrap().iter().enumerate() {
            assert_eq!(row["index"], i);
            assert_eq!(row["state_dir"], request["state_dirs"][i]);
            match i {
                1 => assert!(row["runs"].is_null()),
                2 => assert_eq!(row["runs"], json!([])),
                _ => assert_eq!(row["runs"][0]["run_id"], "run"),
            }
        }
    }

    #[test]
    fn grouped_metadata_bounds_escaped_response_and_rejects_bad_paths_before_reads() {
        let request = json!({"state_dirs":vec!["/a/.moru"; 3]});
        let result = super::read(&request, |_| {
            Some(json!({"runs":[["r", {}, {
                "timestamp":"2026-01-02","work":{"id":"\n한".repeat(100_000)}
            }, 0, 0]]}))
        })
        .unwrap();
        assert!(result["groups"][1]["runs"].is_array());
        assert!(result["groups"][2]["runs"].is_null());
        let envelope = json!({"schema_version":1,"result":result});
        assert!(serde_json::to_vec(&envelope).unwrap().len() < 1024 * 1024);
        for bad in [
            json!({"state_dirs":["/a/.moru"]}),
            json!({"state_dirs":vec!["/a/.moru"; 9]}),
            json!({"state_dirs":["/a/.moru","relative/.moru"]}),
            json!({"state_dirs":["/a/.moru","/b/../.moru"]}),
            json!({"state_dirs":["/a/.moru","/b/.moru"],"state_dir":"/a/.moru"}),
        ] {
            assert!(super::read(&bad, |_| panic!("unexpected read")).is_none());
        }
    }

    #[test]
    fn oversized_group_keeps_the_remaining_budget_for_later_projects() {
        let states = [
            "/a/.moru",
            "/b/.moru",
            "/big/.moru",
            "/empty/.moru",
            "/z/.moru",
        ];
        let mut calls = 0;
        let result = super::read(&json!({"state_dirs": states}), |source| {
            calls += 1;
            let state = source["state_dir"].as_str()?;
            // Each source fits the 512 KiB per-project cap. The first two
            // leave less than the escaped size of the third.
            let work = match state {
                "/empty/.moru" => return Some(json!({"runs":[]})),
                "/z/.moru" => "last".to_owned(),
                "/big/.moru" => "\n한".repeat(20_000),
                _ => "a".repeat(480_000),
            };
            Some(json!({"runs":[["run", {}, {
                "timestamp":"2026-01-02","work":{"id":work}
            }, 0, 0]]}))
        })
        .unwrap();
        assert_eq!(calls, states.len());
        let groups = result["groups"].as_array().unwrap();
        assert_eq!(groups.len(), states.len());
        for (i, group) in groups.iter().enumerate() {
            assert_eq!(group["index"], i);
            assert_eq!(group["state_dir"], states[i]);
        }
        assert!(groups[0]["runs"].is_array() && groups[1]["runs"].is_array());
        assert!(groups[2]["runs"].is_null());
        assert_eq!(groups[3]["runs"], json!([]));
        assert_eq!(groups[4]["runs"][0]["work_id"], "last");
        let envelope = json!({"schema_version":1,"result":result});
        assert!(serde_json::to_vec(&envelope).unwrap().len() < 1024 * 1024);
    }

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
