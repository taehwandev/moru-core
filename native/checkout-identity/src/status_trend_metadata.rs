//! Owner: project ordinary trend run sources into normalized run metadata.
//! Allowed imports: Python text and UTC helpers, SHA-256, JSON.
//! Forbidden imports: filesystem, database, network and provider clients.
//! Callers/tests: status trend completion probe and observability report tests.
use super::{status_trend_route::route_token, status_trend_stamp::utc};
use crate::{discovery_fs::DiscoveryFs, python_text::PythonText, text::Text};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

// Python's "value or fallback" applied to projected scalar JSON.
fn present(value: &Value) -> Option<&Value> {
    match value {
        Value::Null | Value::Bool(false) => None,
        Value::String(s) if s.is_empty() => None,
        Value::Number(n) if n.as_f64() == Some(0.0) => None,
        other => Some(other),
    }
}

fn scalar(value: Option<&Value>, default: &str) -> Option<String> {
    match value {
        None => Some(default.into()),
        Some(Value::String(s)) => Some(s.clone()),
        Some(Value::Bool(true)) => Some("True".into()),
        Some(Value::Number(n)) if n.is_i64() || n.is_u64() => Some(n.to_string()),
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
    for source in sources.get("runs")?.as_array()? {
        let [name, reg, preflight, docs, gates] = source.as_array()?.as_slice() else {
            return None;
        };
        let started = present(&reg["started_at"]).or_else(|| present(&preflight["timestamp"]));
        let started = utc(&scalar(started, "")?)?;
        if started.is_empty() {
            continue;
        }
        let name = name.as_str()?;
        let session = &preflight["runtime_session"];
        let mut runtime =
            DiscoveryFs::lower(Text::py_strip(&scalar(present(&session["runtime"]), "")?))?;
        if runtime == "agy" {
            runtime = "antigravity".into();
        }
        let sid_raw = scalar(present(&session["session_id"]), "")?;
        let sid = Text::py_strip(&sid_raw);
        let spill = match runtime.as_str() {
            "" => String::new(),
            "codex" | "antigravity" if !sid.is_empty() => {
                let digest = format!("{:x}", Sha256::digest(sid.as_bytes()));
                format!("run_{}", &digest[..24])
            }
            _ => sid.to_owned(),
        };
        let work = &preflight["work"];
        let resume = generation(
            present(&reg["resume_generation"]).or_else(|| present(&session["resume_generation"])),
        )?;
        let previous = scalar(present(&work["previous_action"]), "")?;
        let continuation = resume > 0 || !Text::py_strip(&previous).is_empty();
        let route = &preflight["route"];
        let argv = &preflight["route_command"]["command"];
        let mut candidates = vec![
            &reg["command"],
            &route["command"],
            &route["workflow_command"],
        ];
        if argv.get(2).and_then(Value::as_str) == Some("route") {
            if let Some(word) = argv.get(3) {
                candidates.push(word);
            }
        }
        let route = candidates
            .into_iter()
            .filter_map(Value::as_str)
            .find_map(route_token)
            .unwrap_or("unknown");
        let state = scalar(present(&reg["state"]), "unknown")?;
        let settled = if matches!(state.as_str(), "completed" | "cancelled") {
            utc(&scalar(present(&reg["updated_at"]), "")?)?
        } else {
            String::new()
        };
        let model = scalar(present(&session["model"]), "")?;
        let effort = scalar(present(&session["reasoning_effort"]), "")?;
        runs.push(json!({
            "run_id": name, "work_id": scalar(present(&work["id"]), name)?,
            "runtime": runtime, "session_id": sid, "spill_run_id": spill,
            "stamped_model": Text::py_strip(&model), "stamped_effort": DiscoveryFs::lower(Text::py_strip(&effort))?,
            "route": route, "state": state, "same_work_mode": if continuation {"continuation"} else {"fresh"},
            "resume_generation": resume, "required_docs_count": docs.as_u64()?, "reused_gate_count": gates.as_u64()?,
            "started_at": started, "settled_at": settled,
        }));
    }
    Some(Value::Object(serde_json::Map::from_iter([(
        "runs".into(),
        Value::Array(runs),
    )])))
}

#[cfg(test)]
mod tests {
    use super::{generation, json};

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
