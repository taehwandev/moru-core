//! owner: microsoft_decision CLI option validation, per-item evaluation gating, provider error classification, and report/cost summary rollup.
//! allowed imports: serde_json and std::cmp::Ordering.
//! forbidden imports: filesystem, network, process execution, environment reads, credentials, clocks, and writes.
//! callers/tests: completion_process, scripts/research-triage/microsoft_decision.py, research_triage_policy_tests, and test_research_triage_policy_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Value};
use std::cmp::Ordering;

const MAX_ROWS: usize = 16_384;
const CLI_BOUNDS_ERROR: &str =
    "max-calls must be nonnegative and ttl-hours must be positive and finite";

pub(super) struct ResearchTriagePolicy;

impl ResearchTriagePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "triage-cli-policy" => Self::cli_policy(payload),
            "triage-item-gate" => Self::item_gate(payload),
            "triage-error-classify" => Self::error_classify(payload),
            "triage-report-assemble" => Self::report_assemble(payload),
            _ => None,
        }
    }

    fn cli_policy(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 6)?;
        let model = obj.get("model")?.as_str()?;
        let allowed: Vec<&str> = obj
            .get("allowed_models")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<_>>()?;
        if allowed.is_empty() {
            return None;
        }
        let max_calls = obj.get("max_calls")?.as_i64()?;
        let ttl_val = obj.get("ttl_hours")?;
        let ttl_hours = if ttl_val.is_null() {
            None
        } else {
            Some(ttl_val.as_f64()?)
        };
        let execute = obj.get("execute")?.as_bool()?;
        let refresh = obj.get("refresh")?.as_bool()?;

        if !allowed.contains(&model) {
            return Some(json!({"valid": false, "error": "invalid model"}));
        }
        let ttl_seconds = ttl_hours
            .filter(|h| h.is_finite() && *h > 0.0)
            .map(|h| h * 3600.0)
            .filter(|s| s.is_finite());
        if max_calls < 0 || ttl_seconds.is_none() {
            return Some(json!({"valid": false, "error": CLI_BOUNDS_ERROR}));
        }
        Some(json!({
            "valid": true,
            "mode": if execute { "execute" } else { "cache_only" },
            "paid_model": model != allowed[0],
            "ttl_seconds": ttl_seconds?,
            "refresh": refresh,
        }))
    }

    fn item_gate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 8)?;
        let has_cached = obj.get("has_cached")?.as_bool()?;
        let execute = obj.get("execute")?.as_bool()?;
        let has_api_key = obj.get("has_api_key")?.as_bool()?;
        let can_call = obj.get("can_call")?.as_bool()?;
        let calls = obj.get("calls")?.as_u64()?;
        let max_calls = obj.get("max_calls")?.as_u64()?;
        let max_request_bytes = obj.get("max_request_bytes")?.as_u64()?;
        let bytes_val = obj.get("request_bytes")?;
        let request_bytes = if bytes_val.is_null() {
            None
        } else {
            Some(bytes_val.as_u64()?)
        };

        if has_cached {
            return Some(json!({
                "action": "cached",
                "reason": Value::Null,
                "increment_hits": true,
                "increment_calls": false,
            }));
        }
        if !can_call || calls >= max_calls {
            let reason = if !execute {
                "cache_miss"
            } else if !has_api_key {
                "missing_key"
            } else if calls >= max_calls {
                "call_limit"
            } else {
                "provider_unavailable"
            };
            return Some(json!({
                "action": "unscored",
                "reason": reason,
                "increment_hits": false,
                "increment_calls": false,
            }));
        }
        if request_bytes? > max_request_bytes {
            return Some(json!({
                "action": "unscored",
                "reason": "request_too_large",
                "increment_hits": false,
                "increment_calls": false,
            }));
        }
        Some(json!({
            "action": "call_provider",
            "reason": Value::Null,
            "increment_hits": false,
            "increment_calls": true,
        }))
    }

    fn error_classify(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 2)?;
        let kind = obj.get("kind")?.as_str()?;
        let status_val = obj.get("http_status")?;
        let http_status = if status_val.is_null() {
            None
        } else {
            Some(u16::try_from(status_val.as_u64()?).ok()?)
        };
        let (status, reason, keep_can_call, warning, record_http_status) = match (kind, http_status)
        {
            ("http_error", Some(400 | 413)) => {
                ("unscored", Some("source_rejected"), true, None, true)
            }
            ("http_error", Some(_)) => ("unscored", Some("provider_failed"), false, None, true),
            ("network_error", None) => ("unscored", Some("provider_failed"), false, None, false),
            ("invalid_response", None) => ("unscored", Some("invalid_response"), true, None, false),
            ("cache_write_failed", None) => {
                ("scored", None, false, Some("cache_write_failed"), false)
            }
            _ => return None,
        };
        Some(json!({
            "status": status,
            "reason": reason,
            "keep_can_call": keep_can_call,
            "warning": warning,
            "record_http_status": record_http_status,
        }))
    }

    fn report_assemble(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 7)?;
        let model = obj.get("model")?.as_str()?;
        let network_calls = obj.get("network_calls")?.as_u64()?;
        let cache_hits = obj.get("cache_hits")?.as_u64()?;
        let known_costs = obj.get("known_costs")?.as_u64()?;
        let cost_total = obj
            .get("cost_total")?
            .as_f64()
            .filter(|v| v.is_finite() && *v >= 0.0)?;
        let warnings: Vec<&str> = obj
            .get("warnings")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<_>>()?;
        let raw_rows = obj.get("rows")?.as_array()?;
        if warnings.len() > MAX_ROWS
            || raw_rows.len() > MAX_ROWS
            || known_costs > network_calls
            || cache_hits > raw_rows.len() as u64
        {
            return None;
        }
        let mut unscored = 0usize;
        let mut ranked: Vec<(bool, f64, &str)> = Vec::with_capacity(raw_rows.len());
        for row in raw_rows {
            let [id, required, is_unscored, relevance] = row.as_array()?.as_slice() else {
                return None;
            };
            let id = id.as_str()?;
            let required = required.as_bool()?;
            let is_unscored = is_unscored.as_bool()?;
            let relevance = relevance.as_f64().filter(|v| (0.0..=1.0).contains(v))?;
            if is_unscored {
                unscored += 1;
            }
            ranked.push((!(required || is_unscored), relevance, id));
        }
        ranked.sort_by(|a, b| {
            a.0.cmp(&b.0)
                .then_with(|| b.1.partial_cmp(&a.1).unwrap_or(Ordering::Equal))
        });
        let ranked_ids: Vec<&str> = ranked.into_iter().map(|(_, _, id)| id).collect();
        let new_cost = if known_costs > 0 {
            json!(cost_total)
        } else {
            Value::Null
        };
        Some(json!({
            "model": model,
            "network_calls": network_calls,
            "cache_hits": cache_hits,
            "unscored": unscored,
            "new_reported_cost_usd": new_cost,
            "cost_complete": known_costs == network_calls,
            "warnings": warnings,
            "ranked_ids": ranked_ids,
        }))
    }
}

#[cfg(test)]
#[path = "research_triage_policy_tests.rs"]
mod tests;
