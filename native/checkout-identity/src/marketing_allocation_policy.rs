//! owner: MarketingAllocationPolicy; allowed imports: serde_json;
//! forbidden imports: filesystem, providers, subprocesses, environment, or clocks;
//! callers/tests: marketing_policy.rs, scripts/marketing-optimizer.py, marketing_policy_tests.rs, test_marketing_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_marketing_optimizer tests.test_marketing_policy_native.

use serde_json::{json, Map, Value};

const MAX_EXACT_INT: i64 = 1i64 << 53;

pub(super) struct MarketingAllocationPolicy;

impl MarketingAllocationPolicy {
    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("mode")?.as_str()? {
            "explore_check" => explore_check(obj),
            "normalize_shares" => normalize_shares(obj),
            "validate_constraints" => validate_constraints(obj),
            _ => None,
        }
    }
}

fn round_4(value: f64) -> Option<f64> {
    if !value.is_finite() {
        return None;
    }
    if value == 0.0 {
        return Some(0.0);
    }
    format!("{value:.4}").parse::<f64>().ok()
}

fn bounded_floor(value: &Value) -> Option<f64> {
    value
        .as_f64()
        .filter(|f| f.is_finite() && (0.0..=1.0).contains(f))
}

fn explore_check(obj: &Map<String, Value>) -> Option<Value> {
    let pairs = obj.get("pairs")?.as_array()?;
    let draws = obj
        .get("draws")?
        .as_i64()
        .filter(|&d| d > 0 && d <= MAX_EXACT_INT)?;
    let min_floor = bounded_floor(obj.get("min_explore_floor")?)?;
    if pairs.is_empty() {
        return None;
    }
    let mut has_low = false;
    let mut beta = Vec::with_capacity(pairs.len());
    for item in pairs {
        let row = item.as_array()?;
        if row.len() != 2 {
            return None;
        }
        let raw_trials = row[0].as_i64().filter(|&n| n.abs() < MAX_EXACT_INT)?;
        let raw_hits = row[1].as_i64().filter(|&n| n.abs() < MAX_EXACT_INT)?;
        if raw_trials < 100 {
            has_low = true;
        }
        let trials = raw_trials.max(1);
        let hits = raw_hits.clamp(0, trials);
        beta.push(json!([1 + hits, 1 + (trials - hits)]));
    }
    let explore = pairs.len() > 1 && has_low;
    let effective_floor = if explore {
        min_floor.min(1.0 / (pairs.len() as f64))
    } else {
        0.0
    };
    Some(json!({
        "explore": explore,
        "draws": draws,
        "effective_floor": effective_floor,
        "beta": beta,
    }))
}

fn normalize_shares(obj: &Map<String, Value>) -> Option<Value> {
    let wins_arr = obj.get("wins")?.as_array()?;
    let draws = obj
        .get("draws")?
        .as_i64()
        .filter(|&d| d > 0 && d <= MAX_EXACT_INT)?;
    let explore = obj.get("explore")?.as_bool()?;
    let min_floor = bounded_floor(obj.get("min_explore_floor")?)?;
    if wins_arr.is_empty() {
        return None;
    }
    let wins: Vec<i64> = wins_arr
        .iter()
        .map(|v| v.as_i64().filter(|&w| (0..=MAX_EXACT_INT).contains(&w)))
        .collect::<Option<Vec<_>>>()?;
    if wins.iter().try_fold(0i64, |acc, &w| acc.checked_add(w))? != draws {
        return None;
    }
    let floor = if explore {
        min_floor.min(1.0 / (wins.len() as f64))
    } else {
        0.0
    };
    let shares: Vec<f64> = if explore {
        let adjusted: Vec<f64> = wins
            .iter()
            .map(|&w| floor.max((w as f64) / (draws as f64)))
            .collect();
        let total: f64 = adjusted.iter().sum();
        if !total.is_finite() || total <= 0.0 {
            return None;
        }
        adjusted
            .into_iter()
            .map(|s| round_4(s / total))
            .collect::<Option<Vec<_>>>()?
    } else {
        wins.iter()
            .map(|&w| round_4((w as f64) / (draws as f64)))
            .collect::<Option<Vec<_>>>()?
    };
    let sum_shares = round_4(shares.iter().sum())?;
    Some(json!({"shares": shares, "effective_floor": floor, "sum_shares": sum_shares}))
}

fn validate_constraints(obj: &Map<String, Value>) -> Option<Value> {
    let variants = obj.get("variants")?.as_array()?;
    let min_floor = match obj.get("min_explore_floor") {
        None | Some(Value::Null) => None,
        Some(v) => Some(bounded_floor(v)?),
    };
    let mut violations = Vec::new();
    if variants.is_empty() {
        violations.push("empty_variants".to_string());
        return Some(json!({"valid": false, "violations": violations, "share_sum": 0.0}));
    }
    let mut share_sum = 0.0f64;
    let eff_floor = min_floor.map(|f| f.min(1.0 / (variants.len() as f64)));
    for (idx, item) in variants.iter().enumerate() {
        let row = item.as_object()?;
        let share = row
            .get("thompson_traffic_share")?
            .as_f64()
            .filter(|f| f.is_finite())?;
        if !(0.0..=1.0).contains(&share) {
            violations.push(format!("share_out_of_range:{idx}"));
        }
        if let Some(floor) = eff_floor {
            if floor > 0.0 && share + 0.0005 < floor {
                violations.push(format!("share_below_floor:{idx}"));
            }
        }
        share_sum += share;
        let code = row.get("bottleneck_code")?.as_str()?;
        if !matches!(
            code,
            "headline_intent_mismatch"
                | "cta_activation_friction"
                | "onboarding_signup_drop"
                | "healthy_funnel"
        ) {
            violations.push(format!("invalid_bottleneck:{idx}"));
        }
        for key in ["engaged_rate", "activation_cvr", "account_cvr", "paid_cvr"] {
            let rate = row.get(key)?.as_f64().filter(|f| f.is_finite())?;
            if rate < 0.0 {
                violations.push(format!("negative_rate:{key}:{idx}"));
            }
        }
    }
    if (share_sum - 1.0).abs() > 0.01 {
        violations.push("share_sum_mismatch".to_string());
    }
    Some(json!({
        "valid": violations.is_empty(),
        "violations": violations,
        "share_sum": round_4(share_sum)?,
    }))
}
