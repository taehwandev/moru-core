//! owner: opt-in loop enrollment configuration validation;
//! allowed imports: typed JSON; forbidden imports: authorization, run state, filesystem and process effects;
//! callers/tests: LoopRun.start and the loop contract fixture;
//! verification: exact keys, text bounds, typed budgets and optional numeric threshold.

use serde_json::{json, Value};

pub(super) fn validate(payload: &Value) -> Option<Value> {
    let config = payload.as_object()?;
    if config.len() != 10 {
        return None;
    }
    for (key, limit) in [
        ("objective", 280),
        ("directory", 240),
        ("goal_pattern", 240),
        ("regression_pattern", 240),
    ] {
        let text = config.get(key)?.as_str()?;
        if text.trim().is_empty()
            || text.chars().count() > limit
            || text.chars().any(|character| character < ' ')
        {
            return None;
        }
    }
    for (key, limit) in [
        ("max_iterations", 1000),
        ("max_seconds", 86400),
        ("max_model_calls", 10000),
    ] {
        if !(1..=limit).contains(&config.get(key)?.as_u64()?) {
            return None;
        }
    }
    for key in ["owned", "verifiers"] {
        if !(1..=64).contains(&config.get(key)?.as_array()?.len()) {
            return None;
        }
    }
    let metric = config.get("metric")?;
    if !metric.is_null() {
        let metric = metric.as_object()?;
        let delta = metric.get("min_delta")?.as_f64()?;
        if metric.len() != 2
            || !matches!(metric.get("direction")?.as_str()?, "min" | "max")
            || !delta.is_finite()
            || delta <= 0.0
        {
            return None;
        }
    }
    Some(json!({"valid": true}))
}
