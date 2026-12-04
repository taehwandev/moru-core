//! owner: offline marketing decisions; allowed imports: serde_json;
//! forbidden imports: filesystem, providers, subprocesses, and campaign text;
//! callers/tests: completion probe and test_marketing_optimizer;
//! verification: bounded numeric DTOs, decision precedence, and Python fallback.

use serde_json::{json, Value};

pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 2 {
        return None;
    }
    match operation {
        "marketing-funnel-stage" => {
            let counts: [i64; 4] = serde_json::from_value(payload.get("counts")?.clone()).ok()?;
            let thresholds: [f64; 3] =
                serde_json::from_value(payload.get("thresholds")?.clone()).ok()?;
            if counts[0] < 1
                || counts.iter().any(|count| count.unsigned_abs() > 1 << 53)
                || thresholds.iter().any(|rate| !(0.0..=1.0).contains(rate))
            {
                return None;
            }
            let stage = counts
                .windows(2)
                .zip(thresholds)
                .position(|(pair, threshold)| {
                    (pair[1] as f64) / (pair[0].max(1) as f64) < threshold
                })
                .unwrap_or(3);
            Some(json!({"stage": stage}))
        }
        "marketing-bot-score" => {
            let on_page: [u8; 5] = serde_json::from_value(payload.get("on_page")?.clone()).ok()?;
            let off_page: [u8; 3] =
                serde_json::from_value(payload.get("off_page")?.clone()).ok()?;
            let on_score: u16 = on_page.into_iter().map(u16::from).sum();
            let off_score: u16 = off_page.into_iter().map(u16::from).sum();
            if on_score > 70 || off_score > 30 {
                return None;
            }
            Some(json!({"scores": [on_score, off_score]}))
        }
        _ => None,
    }
}
