//! owner: prepared Grok statusline and setup decisions; allowed imports: serde_json;
//! forbidden imports: files, clocks, providers and launcher state;
//! callers/tests: completion probe and Grok Python adapters;
//! verification: inline Rust fixtures and offline Grok caller fixtures.
use serde_json::{json, Value};

pub(crate) fn probe(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "grok-statusline-batch" => statusline_batch(payload),
        "grok-session-totals" => {
            let total = optional_number(payload.get("total")?)?;
            let tokens = payload.get("tokens")?.as_f64()?;
            let ticks = optional_number(payload.get("ticks")?)?;
            let file_tokens = optional_number(payload.get("file_tokens")?)?;
            let total = total.or_else(|| ticks.map(|value| value / 1e10));
            let tokens = if tokens == 0.0 {
                file_tokens.unwrap_or(0.0)
            } else {
                tokens
            };
            Some(json!({"total": total, "tokens": tokens}))
        }
        "grok-limit-marker" => {
            let at = payload.get("at")?;
            let valid = if at.is_number() {
                fresh(payload, exact_timestamp(at)?)?
            } else {
                false
            };
            Some(json!({"valid": valid}))
        }
        "grok-window-display" => {
            let used = payload.get("used")?.as_f64()?;
            if !used.is_finite() {
                return None;
            }
            Some(window_display(used))
        }
        "grok-cached-windows" => {
            let windows = if fresh(payload, payload.get("fetched")?.as_f64()?)? {
                windows::plan_windows(payload.get("data")?)?
            } else {
                Vec::new()
            };
            if payload.get("display").and_then(Value::as_bool) == Some(true) {
                let display: Vec<_> = windows
                    .iter()
                    .map(|(_, used)| window_display(*used))
                    .collect();
                Some(json!({"windows": windows, "display": display}))
            } else {
                Some(json!({"windows": windows}))
            }
        }
        "grok-setup-keep-statusline" => {
            let held = match payload.get("kind")?.as_str()? {
                "disabled" | "off" | "none" | "hidden" => false,
                "other" => true,
                _ => return None,
            };
            let has_moru_alias = payload.get("has_moru_alias")?.as_bool()?;
            Some(json!({"keep": held && !has_moru_alias}))
        }
        "grok-setup-table-conflict" => {
            let layout = payload.get("layout")?.as_array()?;
            if layout.len() > 4096 {
                return None;
            }
            let layout = layout
                .iter()
                .map(TableLine::parse)
                .collect::<Option<Vec<_>>>()?;
            Some(json!({"conflict": table_conflict(&layout)}))
        }
        _ => None,
    }
}

fn statusline_batch(payload: &Value) -> Option<Value> {
    let jobs = payload.as_object()?;
    if !(2..=3).contains(&jobs.len()) {
        return None;
    }
    let mut replies = serde_json::Map::new();
    for (operation, facts) in jobs {
        match operation.as_str() {
            "grok-cached-windows" if facts.get("data").is_some() => {
                // A plan may have an unsupported numeric alias even when the
                // session totals and marker are usable. An empty object asks
                // the caller to interpret only that original cache snapshot.
                let windows = probe(operation, facts).unwrap_or_else(|| json!({}));
                replies.insert(operation.clone(), windows);
            }
            "grok-session-totals" | "grok-limit-marker" => {
                replies.insert(operation.clone(), probe(operation, facts)?);
            }
            _ => return None,
        }
    }
    Some(Value::Object(replies))
}

fn window_display(used: f64) -> Value {
    let remaining = (100.0 - used).round_ties_even().clamp(0.0, 100.0);
    let eighths = (remaining / 100.0 * 8.0 * 8.0).round_ties_even() as u8;
    let level = match remaining as u8 {
        0..=15 => "low",
        16..=40 => "caution",
        _ => "normal",
    };
    json!({"remaining": remaining as u8, "eighths": eighths, "level": level})
}

enum TableLine {
    Parent,
    Header,
    Root,
    Child,
}

impl TableLine {
    fn parse(value: &Value) -> Option<Self> {
        match value.as_str()? {
            "parent" => Some(Self::Parent),
            "header" => Some(Self::Header),
            "root" => Some(Self::Root),
            "child" => Some(Self::Child),
            _ => None,
        }
    }
}

fn table_conflict(layout: &[TableLine]) -> bool {
    let mut in_root = true;
    let mut in_parent = false;
    for line in layout {
        match line {
            TableLine::Root if in_root => return true,
            TableLine::Child if in_parent => return true,
            TableLine::Parent | TableLine::Header if in_parent => return false,
            TableLine::Parent => {
                in_root = false;
                in_parent = true;
            }
            TableLine::Header => in_root = false,
            TableLine::Root | TableLine::Child => (),
        }
    }
    false
}

fn optional_number(value: &Value) -> Option<Option<f64>> {
    if value.is_null() {
        Some(None)
    } else {
        Some(Some(value.as_f64()?))
    }
}

fn exact_timestamp(value: &Value) -> Option<f64> {
    let number = value.as_f64()?;
    // Python can compare integers beyond the exact range of the JSON float.
    (value.is_f64() || number.abs() < (1_u64 << 53) as f64).then_some(number)
}

fn fresh(payload: &Value, fetched: f64) -> Option<bool> {
    let now = exact_timestamp(payload.get("now")?)?;
    let max_age = exact_timestamp(payload.get("max_age")?)?;
    Some(now - fetched <= max_age)
}

#[path = "grok_plan_windows.rs"]
pub(crate) mod windows;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn overlays_match_individual_probes_and_decline_unknown_or_incomplete_jobs() {
        let mut jobs = json!({
            "grok-session-totals": {"total": null, "tokens": 0, "ticks": 5e9, "file_tokens": 5000},
            "grok-limit-marker": {"now": 100, "max_age": 90, "at": 10},
            "grok-cached-windows": {
                "now": 100, "max_age": 90, "fetched": 20, "display": true,
                "data": {"week": {"percent": 10}}
            }
        });
        let batch = probe("grok-statusline-batch", &jobs).unwrap();
        for (name, facts) in jobs.as_object().unwrap() {
            assert_eq!(batch.get(name), probe(name, facts).as_ref());
        }
        jobs.as_object_mut().unwrap().remove("grok-limit-marker");
        assert!(statusline_batch(&jobs).is_some());
        jobs["grok-statusline-batch"] = json!({});
        assert!(statusline_batch(&jobs).is_none());
        jobs.as_object_mut()
            .unwrap()
            .remove("grok-statusline-batch");
        jobs["grok-session-totals"] = json!({});
        assert!(statusline_batch(&jobs).is_none());
    }

    #[test]
    fn unsupported_plan_does_not_drop_independent_usage_facts() {
        let jobs = json!({
            "grok-session-totals": {"total":null,"tokens":0,"ticks":5e9,"file_tokens":5000},
            "grok-limit-marker": {"now":100,"max_age":90,"at":10},
            "grok-cached-windows": {"now":100,"max_age":90,"fetched":20,"display":true,
                "data":{"week":{"percent":"Infinity"}}}
        });
        let batch = statusline_batch(&jobs).unwrap();
        assert_eq!(
            batch["grok-session-totals"],
            json!({"total":0.5,"tokens":5000.0})
        );
        assert_eq!(batch["grok-limit-marker"], json!({"valid":true}));
        assert_eq!(batch["grok-cached-windows"], json!({}));
    }

    #[test]
    fn cached_window_display_rounds_clamps_and_classifies() {
        for (used, remaining, eighths, level) in [
            (101.0, 0, 0, "low"),
            (99.0, 1, 1, "low"),
            (85.0, 15, 10, "low"),
            (84.5, 16, 10, "caution"),
            (60.0, 40, 26, "caution"),
            (59.0, 41, 26, "normal"),
            (-1.0, 100, 64, "normal"),
        ] {
            assert_eq!(
                probe("grok-window-display", &json!({"used": used})),
                Some(json!({"remaining": remaining, "eighths": eighths, "level": level}))
            );
        }
        assert_eq!(probe("grok-window-display", &json!({"used": "85"})), None);
    }

    #[test]
    fn setup_keeps_active_foreign_statusline_only() {
        for (kind, has_moru_alias, keep) in [
            ("other", false, true),
            ("other", true, false),
            ("disabled", false, false),
            ("off", false, false),
            ("none", false, false),
            ("hidden", false, false),
        ] {
            assert_eq!(
                probe(
                    "grok-setup-keep-statusline",
                    &json!({"kind": kind, "has_moru_alias": has_moru_alias})
                ),
                Some(json!({"keep": keep}))
            );
        }
        assert_eq!(
            probe(
                "grok-setup-keep-statusline",
                &json!({"kind": "other", "has_moru_alias": 0})
            ),
            None
        );
    }

    #[test]
    fn setup_checks_root_and_first_parent_section_only() {
        for (layout, conflict) in [
            (json!([]), false),
            (json!(["root", "header"]), true),
            (json!(["header", "root"]), false),
            (json!(["header", "parent", "child"]), true),
            (json!(["parent", "header", "child"]), false),
            (json!(["parent", "parent", "child"]), false),
        ] {
            assert_eq!(
                probe("grok-setup-table-conflict", &json!({"layout": layout})),
                Some(json!({"conflict": conflict}))
            );
        }
        assert_eq!(
            probe(
                "grok-setup-table-conflict",
                &json!({"layout": ["unrecognized"]})
            ),
            None
        );
    }

    #[test]
    fn session_preserves_independent_payload_precedence() {
        assert_eq!(
            probe(
                "grok-session-totals",
                &json!({"total": null, "tokens": 33.0, "ticks": 5e9, "file_tokens": 90.0})
            ),
            Some(json!({"total": 0.5, "tokens": 33.0}))
        );
    }

    #[test]
    fn quota_preserves_order_deduplicates_and_clamps() {
        let data = json!([
            {"name": "weekly", "remainingPercent": -2},
            {"name": "week", "usedPercent": 2},
            {"windowMinutes": 300.5, "usedFraction": 0.5},
            {"name": "daily", "usedPercent": "25%"},
            {"name": "monthly", "usedPercent": 12}
        ]);
        let mut input = json!({"now": 4000, "fetched": 400.0, "max_age": 3600, "data": data});
        assert_eq!(
            probe("grok-cached-windows", &input),
            Some(json!({"windows": [["7d", 100.0], ["5h", 50.0], ["1d", 25.0]]}))
        );
        input["display"] = json!(true);
        assert_eq!(
            probe("grok-cached-windows", &input),
            Some(json!({
                "windows": [["7d", 100.0], ["5h", 50.0], ["1d", 25.0]],
                "display": [window_display(100.0), window_display(50.0), window_display(25.0)],
            }))
        );
        input["display"] = json!(false);
        input["now"] = json!(4001);
        assert_eq!(
            probe("grok-cached-windows", &input),
            Some(json!({"windows": []}))
        );
    }

    #[test]
    fn marker_checks_type_and_inclusive_expiry() {
        for (at, valid) in [
            (json!(50), true),
            (json!(49), false),
            (json!(true), false),
            (json!("50"), false),
        ] {
            assert_eq!(
                probe(
                    "grok-limit-marker",
                    &json!({"at": at, "now": 150, "max_age": 100})
                ),
                Some(json!({"valid": valid}))
            );
        }
    }
}
