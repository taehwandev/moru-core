//! owner: Pure observability trend helpers (route extraction, reused-gate count, period bucket, and run summary stats) for Unit #8.
//! allowed imports: crate::python_text::PythonText, serde_json.
//! forbidden imports: filesystem, SQLite, process execution, environment reads, credentials, clocks, locks, and writes.
//! callers/tests: completion_process, agent_observability, os_status_trend_helpers_tests, and test_agent_os_status_phase2_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};

const MAX_ITEMS: usize = 4096;
const EXACT_F64_INT_LIMIT: f64 = 9_007_199_254_740_992.0;

pub(super) struct OsStatusTrendHelpers;

impl OsStatusTrendHelpers {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "os-status-trend-helpers" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "extract_route_name" if obj.len() == 5 => Self::extract_route_name(obj),
            "count_reused_gates" if obj.len() == 2 => Self::count_reused_gates(obj),
            "period_bucket" if obj.len() == 3 => Self::period_bucket(obj),
            "summarize_runs" if obj.len() == 2 => Self::summarize_runs(obj),
            _ => None,
        }
    }

    fn extract_route_name(obj: &Map<String, Value>) -> Option<Value> {
        for key in ["reg_command", "route_command", "workflow_command"] {
            if let Some(tok) = valid_route_token(obj.get(key)?) {
                return Some(json!({"route": tok}));
            }
        }
        if let Some(argv) = obj.get("route_argv")?.as_array() {
            if argv.len() >= 4 && argv[2].as_str() == Some("route") {
                if let Some(tok) = valid_route_token(&argv[3]) {
                    return Some(json!({"route": tok}));
                }
            }
        }
        Some(json!({"route": "unknown"}))
    }

    fn count_reused_gates(obj: &Map<String, Value>) -> Option<Value> {
        let Some(entries) = obj.get("entries")?.as_array() else {
            return Some(json!({"count": 0}));
        };
        if entries.len() > MAX_ITEMS {
            return None;
        }
        let mut count = 0usize;
        for entry in entries {
            let Some(row) = entry.as_object() else {
                continue;
            };
            let reused_flag = row.get("reused").is_some_and(is_truthy);
            let source_reuse = row
                .get("source")
                .and_then(Value::as_str)
                .map(|s| s.trim_matches(PythonText::whitespace).to_ascii_lowercase())
                .is_some_and(|s| matches!(s.as_str(), "reuse" | "reused"));
            let has_prov = row.get("reuse_provenance").is_some_and(Value::is_object);
            if reused_flag || source_reuse || has_prov {
                count += 1;
            }
        }
        Some(json!({"count": count}))
    }

    fn period_bucket(obj: &Map<String, Value>) -> Option<Value> {
        let ts = obj.get("timestamp")?.as_str()?;
        let single_month = obj.get("single_month")?.as_bool()?;
        let chars: Vec<char> = ts.chars().collect();
        let ym: String = if chars.len() >= 7 {
            chars[..7].iter().collect()
        } else {
            "unknown".to_owned()
        };
        if single_month && chars.len() >= 10 {
            let (d0, d1) = (chars[8], chars[9]);
            if !d0.is_ascii() || !d1.is_ascii() {
                return None;
            }
            if d0.is_ascii_digit() && d1.is_ascii_digit() {
                let day = ((d0 as i32 - '0' as i32) * 10) + (d1 as i32 - '0' as i32);
                let week = ((day - 1).div_euclid(7) + 1).min(4);
                return Some(json!({"bucket": format!("{ym}-W{week}")}));
            }
        }
        Some(json!({"bucket": ym}))
    }

    fn summarize_runs(obj: &Map<String, Value>) -> Option<Value> {
        let items = obj.get("items")?.as_array()?;
        if items.len() > MAX_ITEMS {
            return None;
        }
        if items.is_empty() {
            return Some(json!({
                "run_count": 0, "completed_runs": 0,
                "turns_p50": 0.0, "turns_p90": 0.0, "turns_mean": 0.0,
                "weighted_tokens_m_p50": 0.0, "weighted_tokens_m_p90": 0.0,
                "weighted_tokens_m_mean": 0.0,
                "avg_required_docs": 0.0, "avg_reused_gates": 0.0,
                "reasoning_tokens_per_turn": 0.0,
            }));
        }
        let n = items.len();
        let mut turns = Vec::with_capacity(n);
        let mut weighted_m = Vec::with_capacity(n);
        let (mut completed, mut total_turns, mut total_reasoning) = (0usize, 0i128, 0i128);
        let (mut total_docs, mut total_reused) = (0i128, 0i128);
        for item in items {
            let row = item.as_object()?;
            let t = strict_i64(row.get("turns")?)?;
            let wt = num_f64(row.get("weighted_tokens")?)?;
            let r = strict_i64(row.get("reasoning_tokens")?)?;
            let docs = strict_i64(row.get("required_docs_count")?)?;
            let reused = strict_i64(row.get("reused_gate_count")?)?;
            if row.get("state")?.as_str()? == "completed" {
                completed += 1;
            }
            turns.push(t as f64);
            weighted_m.push(wt / 1_000_000.0);
            total_turns += i128::from(t);
            total_reasoning += i128::from(r);
            total_docs += i128::from(docs);
            total_reused += i128::from(reused);
        }
        if (total_reasoning.abs() as f64) >= EXACT_F64_INT_LIMIT
            || (total_docs.abs() as f64) >= EXACT_F64_INT_LIMIT
            || (total_reused.abs() as f64) >= EXACT_F64_INT_LIMIT
            || (total_turns.abs() as f64) >= EXACT_F64_INT_LIMIT
        {
            return None;
        }
        turns.sort_by(f64::total_cmp);
        weighted_m.sort_by(f64::total_cmp);
        let nf = n as f64;
        let avg_docs = if total_docs % (n as i128) == 0 {
            json!((total_docs / (n as i128)) as i64)
        } else {
            json!(py_round((total_docs as f64) / nf, 2))
        };
        let avg_reused = if total_reused % (n as i128) == 0 {
            json!((total_reused / (n as i128)) as i64)
        } else {
            json!(py_round((total_reused as f64) / nf, 2))
        };
        let rpt = if total_turns == 0 {
            0.0
        } else {
            py_round((total_reasoning as f64) / (total_turns as f64), 1)
        };
        Some(json!({
            "run_count": n,
            "completed_runs": completed,
            "turns_p50": py_round(median_f64(&turns), 1),
            "turns_p90": py_round(percentile_f64(&turns, 0.9), 1),
            "turns_mean": py_round(turns.iter().sum::<f64>() / nf, 1),
            "weighted_tokens_m_p50": py_round(median_f64(&weighted_m), 3),
            "weighted_tokens_m_p90": py_round(percentile_f64(&weighted_m, 0.9), 3),
            "weighted_tokens_m_mean": py_round(weighted_m.iter().sum::<f64>() / nf, 3),
            "avg_required_docs": avg_docs,
            "avg_reused_gates": avg_reused,
            "reasoning_tokens_per_turn": rpt,
        }))
    }
}

fn valid_route_token(val: &Value) -> Option<&str> {
    let s = val.as_str()?.trim_matches(PythonText::whitespace);
    let b = s.as_bytes();
    if (2..=33).contains(&b.len())
        && b[0].is_ascii_lowercase()
        && b[1..]
            .iter()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || matches!(c, b'_' | b'-'))
    {
        Some(s)
    } else {
        None
    }
}

fn median_f64(sorted: &[f64]) -> f64 {
    let n = sorted.len();
    if n % 2 == 1 {
        sorted[n / 2]
    } else {
        (sorted[n / 2 - 1] + sorted[n / 2]) / 2.0
    }
}

fn percentile_f64(sorted: &[f64], ratio: f64) -> f64 {
    let idx = py_round_int(((sorted.len() - 1) as f64) * ratio).clamp(0, (sorted.len() - 1) as i64);
    sorted[idx as usize]
}

fn py_round_int(x: f64) -> i64 {
    let f = x.floor();
    let frac = x - f;
    if frac < 0.5 {
        f as i64
    } else if frac > 0.5 {
        (f + 1.0) as i64
    } else {
        let fi = f as i64;
        if fi % 2 == 0 {
            fi
        } else {
            fi + 1
        }
    }
}

fn py_round(x: f64, digits: u32) -> f64 {
    let factor = 10f64.powi(digits as i32);
    (py_round_int(x * factor) as f64) / factor
}

fn strict_i64(v: &Value) -> Option<i64> {
    (!v.is_boolean()).then(|| v.as_i64()).flatten()
}

fn num_f64(v: &Value) -> Option<f64> {
    if v.is_boolean() {
        return None;
    }
    v.as_f64().filter(|f| f.is_finite())
}

fn is_truthy(val: &Value) -> bool {
    match val {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|v| v != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(m) => !m.is_empty(),
    }
}

#[cfg(test)]
#[path = "os_status_trend_helpers_tests.rs"]
mod tests;
