//! owner: usage-budget parsing, UTF-8 context byte measurement, and bounded-context abbreviation/boundary policy.
//! allowed imports: serde_json and crate::python_text::PythonText.
//! forbidden imports: filesystem, process execution, environment reads, credentials, clocks, and writes.
//! callers/tests: completion_process, agent_context_budget, context_budget_policy_tests, and test_agent_context_budget_policy_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::python_text::PythonText;
use serde_json::{json, Value};

const DEFAULT_MODEL_CALLS: u64 = 500;
const MIN_TOKENS: u64 = 100_000;
const FORMAT_ERROR: &str = "budget must be TOKENS[:CALLS], both positive integers";
const MIN_TOKENS_ERROR: &str =
    "minimum 100,000 tokens. Use TOKENS[:CALLS], for example 5000000:200";

pub(super) struct ContextBudgetPolicy;

impl ContextBudgetPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "context-budget-parse-usage" => Self::parse_usage(payload),
            "context-budget-measure" => Self::measure(payload),
            "context-budget-truncate-plan" => Self::truncate_plan(payload),
            _ => None,
        }
    }

    fn parse_usage(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 1)?;
        let value = obj.get("value")?.as_str()?;
        let parts: Vec<&str> = value.split(':').collect();
        if !(1..=2).contains(&parts.len()) {
            return Some(json!({"valid": false, "error": FORMAT_ERROR, "budget": null}));
        }
        let mut parsed = Vec::with_capacity(parts.len());
        for part in parts {
            if part.is_empty() || !part.chars().all(PythonText::decimal) {
                return Some(json!({"valid": false, "error": FORMAT_ERROR, "budget": null}));
            }
            let num = parse_python_decimal_u64(part)?;
            if num == 0 {
                return Some(json!({"valid": false, "error": FORMAT_ERROR, "budget": null}));
            }
            parsed.push(num);
        }
        let tokens = parsed[0];
        let calls = parsed.get(1).copied().unwrap_or(DEFAULT_MODEL_CALLS);
        if tokens < MIN_TOKENS {
            return Some(json!({"valid": false, "error": MIN_TOKENS_ERROR, "budget": null}));
        }
        Some(json!({
            "valid": true,
            "error": null,
            "budget": {"totalTokens": tokens, "modelCalls": calls},
        }))
    }

    fn measure(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "text" if obj.len() == 3 => {
                let original = obj.get("original")?.as_str()?;
                let delivered = obj.get("delivered")?.as_str()?;
                Some(json!({
                    "originalBytes": original.len(),
                    "injectedBytes": delivered.len(),
                }))
            }
            "sizes" if obj.len() == 3 => {
                let original = obj.get("original_bytes")?.as_u64()?;
                let delivered = obj.get("delivered_bytes")?.as_u64()?;
                Some(json!({"originalBytes": original, "injectedBytes": delivered}))
            }
            _ => None,
        }
    }

    fn truncate_plan(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "fit" if obj.len() == 3 => {
                let original_bytes = obj.get("original_bytes")?.as_u64()?;
                let limit = obj.get("limit")?.as_i64()?;
                let fits = limit >= 0 && original_bytes <= limit as u64;
                let usage = fits.then(
                    || json!({"originalBytes": original_bytes, "injectedBytes": original_bytes}),
                );
                Some(json!({"fits": fits, "usage": usage}))
            }
            "abbreviate" if obj.len() == 5 => {
                let original_bytes = obj.get("original_bytes")?.as_u64()?;
                let limit = obj.get("limit")?.as_i64()?;
                let path = obj.get("path")?.as_str()?;
                let tail_raw = obj.get("preview_tail")?.as_array()?;
                if tail_raw.len() > 4 {
                    return None;
                }
                let mut tail = Vec::with_capacity(tail_raw.len());
                for item in tail_raw {
                    let byte = item.as_u64().filter(|&n| n <= 255)?;
                    tail.push(byte as u8);
                }
                let suffix = format!("\n\n[Context abbreviated; read the full text at {path}]");
                let suffix_bytes = i64::try_from(suffix.len()).ok()?;
                let remaining = limit.checked_sub(suffix_bytes)?;
                if remaining < 0 {
                    return Some(json!({
                        "valid": false,
                        "error": "context budget is smaller than the reference path",
                        "suffix": null,
                        "consumed_bytes": 0,
                        "usage": null,
                    }));
                }
                let expected_tail = usize::try_from(remaining).ok()?.min(4);
                if tail.len() != expected_tail {
                    return None;
                }
                let trim = i64::try_from(trailing_incomplete_utf8(&tail)?).ok()?;
                let consumed = remaining.checked_sub(trim)?;
                let injected = consumed.checked_add(suffix_bytes)?;
                Some(json!({
                    "valid": true,
                    "error": null,
                    "suffix": suffix,
                    "consumed_bytes": consumed,
                    "usage": {"originalBytes": original_bytes, "injectedBytes": injected},
                }))
            }
            _ => None,
        }
    }
}

fn parse_python_decimal_u64(part: &str) -> Option<u64> {
    let mut total = 0u64;
    for ch in part.chars() {
        let digit = u64::from(PythonText::decimal_value(ch)?);
        total = total.checked_mul(10)?.checked_add(digit)?;
    }
    Some(total)
}

fn trailing_incomplete_utf8(tail: &[u8]) -> Option<usize> {
    if tail.is_empty() {
        return Some(0);
    }
    let lead_idx = tail.iter().rposition(|&b| (b & 0xC0) != 0x80)?;
    let width = match tail[lead_idx] {
        0x00..=0x7F => 1,
        0xC2..=0xDF => 2,
        0xE0..=0xEF => 3,
        0xF0..=0xF4 => 4,
        _ => return None,
    };
    let available = tail.len() - lead_idx;
    if available > width {
        return None;
    }
    Some(if available < width { available } else { 0 })
}

#[cfg(test)]
#[path = "context_budget_policy_tests.rs"]
mod tests;
