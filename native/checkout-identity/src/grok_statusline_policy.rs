//! owner: GrokStatuslinePolicy; allowed imports: serde_json, crate::statusline::GrokStatusline;
//! forbidden imports: filesystem reads/writes, network, subprocesses, environment, or clocks;
//! callers/tests: scripts/grok_statusline.py, grok_statusline_policy_tests.rs, test_grok_statusline_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_grok_statusline tests.test_grok_offline_decisions tests.test_grok_statusline_policy_native.

use crate::statusline::GrokStatusline;
use serde_json::{json, Value};
use std::fmt::Write;

const CONTEXT_WARN_PERCENT: f64 = 80.0;
const SEPARATOR: &str = " · ";

pub(super) struct GrokStatuslinePolicy;

impl GrokStatuslinePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "grok-statusline-render-policy" => render_policy(payload),
            "grok-statusline-segment-policy" => segment_policy(payload),
            _ => None,
        }
    }
}

fn optional_str<'a>(obj: &'a serde_json::Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(v) => Some(Some(v.as_str()?)),
    }
}

fn optional_finite(obj: &serde_json::Map<String, Value>, key: &str) -> Option<Option<f64>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(v) => {
            let n = v.as_f64()?;
            if n.is_finite() {
                Some(Some(n))
            } else {
                None
            }
        }
    }
}

fn rounded_integer(value: f64) -> Option<String> {
    if !value.is_finite() {
        return None;
    }
    Some(if value.abs() <= (1_u64 << 52) as f64 {
        (value.round_ties_even() as i64).to_string()
    } else {
        format!("{value:.0}")
    })
}

fn render_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let payload_text = obj.get("payload_text")?.as_str()?;
    let home = obj.get("home")?.as_str()?;
    let color = obj.get("color")?.as_bool()?;
    let usage_raw = optional_str(obj, "usage_raw")?;
    let plan_raw = optional_str(obj, "plan_raw")?;
    let now = obj.get("now")?.as_f64()?;
    if !now.is_finite() {
        return None;
    }
    let limit_text = obj.get("limit_text")?.as_str()?;

    let base = GrokStatusline::render(payload_text, home, color, |_| usage_raw.map(str::to_owned))?;
    let plan = match plan_raw {
        None | Some("") => String::new(),
        Some(raw) => GrokStatusline::plan(raw, now, color)?,
    };
    let line = {
        let mut parts = Vec::with_capacity(3);
        if !base.is_empty() {
            parts.push(base.as_str());
        }
        if !limit_text.is_empty() {
            parts.push(limit_text);
        }
        if !plan.is_empty() {
            parts.push(plan.as_str());
        }
        parts.join(SEPARATOR)
    };
    let write_stdout = !line.is_empty();
    Some(json!({
        "base": base,
        "plan": plan,
        "line": line,
        "write_stdout": write_stdout,
        "trailing_newline": true,
        "exit_code": 0,
    }))
}

fn segment_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "context" => {
            let color = obj.get("color")?.as_bool()?;
            let Some(used) = optional_finite(obj, "used")? else {
                return Some(json!({"text": "", "warn": false}));
            };
            let threshold = match optional_finite(obj, "threshold")? {
                Some(v) if v != 0.0 => v,
                _ => CONTEXT_WARN_PERCENT,
            };
            let warn = used >= threshold;
            let plain = format!("ctx {}%", rounded_integer(used)?);
            let text = if color && warn {
                format!("\x1b[33m{plain}\x1b[0m")
            } else {
                plain
            };
            Some(json!({"text": text, "warn": warn}))
        }
        "session" => {
            let total_in = optional_finite(obj, "total")?;
            let tokens_in = obj.get("tokens")?.as_f64()?;
            if !tokens_in.is_finite() {
                return None;
            }
            let ticks = optional_finite(obj, "ticks")?;
            let file_tokens = optional_finite(obj, "file_tokens")?;
            let total = total_in.or_else(|| ticks.map(|v| v / 1e10));
            if let Some(v) = total {
                if !v.is_finite() {
                    return None;
                }
            }
            let tokens = if tokens_in == 0.0 {
                file_tokens.unwrap_or(0.0)
            } else {
                tokens_in
            };
            if !tokens.is_finite() {
                return None;
            }
            let mut text = String::new();
            if let Some(cost) = total {
                if cost >= 0.005 {
                    write!(text, "${cost:.2}").ok()?;
                }
            }
            if tokens != 0.0 {
                if !text.is_empty() {
                    text.push(' ');
                }
                if tokens >= 1_000_000.0 {
                    write!(text, "{:.1}M", tokens / 1_000_000.0).ok()?;
                } else if tokens >= 1_000.0 {
                    text.push_str(&rounded_integer(tokens / 1_000.0)?);
                    text.push('k');
                } else {
                    text.push_str(&rounded_integer(tokens)?);
                }
                text.push_str(" tok");
            }
            Some(json!({"total": total, "tokens": tokens, "text": text}))
        }
        "trigger_output" => {
            let trigger = optional_str(obj, "trigger")?;
            let line = obj.get("line")?.as_str()?;
            Some(json!({
                "refresh_cache": trigger == Some("refresh_interval"),
                "write_stdout": !line.is_empty(),
                "trailing_newline": true,
                "exit_code": 0,
            }))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "grok_statusline_policy_tests.rs"]
mod tests;
