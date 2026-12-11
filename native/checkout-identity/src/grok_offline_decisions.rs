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
            let mut windows = Vec::new();
            if fresh(payload, payload.get("fetched")?.as_f64()?)? {
                collect(payload.get("data")?, "", 0, &mut windows)?;
            }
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
            "grok-session-totals" | "grok-cached-windows" | "grok-limit-marker" => {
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

fn collect(value: &Value, key: &str, depth: usize, windows: &mut Vec<(String, f64)>) -> Option<()> {
    if depth > 4 || windows.len() == 3 {
        return Some(());
    }
    if let Some(entry) = value.as_object() {
        if let Some(used) = used_percent(value)? {
            let label = label(key, value)?;
            if !label.is_empty() && !windows.iter().any(|(seen, _)| seen == &label) {
                let used = if used <= 0.0 { 0.0 } else { used.min(100.0) };
                windows.push((label, used));
            }
            return Some(());
        }
        for (child_key, child) in entry {
            collect(child, child_key, depth + 1, windows)?;
        }
    } else if let Some(entries) = value.as_array() {
        for child in entries {
            collect(child, key, depth + 1, windows)?;
        }
    }
    Some(())
}

fn first_number(entry: &Value, keys: &[&str]) -> Option<Option<f64>> {
    for key in keys {
        let value = &entry[*key];
        if let Some(number) = value.as_f64() {
            return Some(Some(number));
        }
        if let Some(text) = value.as_str() {
            // Python accepts additional float spellings (Unicode, underscores,
            // and non-finite values). Defer unfamiliar strings to Python.
            if !text.is_ascii() {
                return None;
            }
            let number = text
                .trim()
                .trim_end_matches('%')
                .trim()
                .parse::<f64>()
                .ok()?;
            return number.is_finite().then_some(Some(number));
        }
    }
    Some(None)
}

fn used_percent(entry: &Value) -> Option<Option<f64>> {
    if let Some(used) = first_number(
        entry,
        &[
            "used_percentage",
            "used_percent",
            "usedPercent",
            "usedPercentage",
            "percent_used",
            "percentUsed",
            "percent",
            "utilization",
        ],
    )? {
        return Some(Some(used));
    }
    if let Some(fraction) = first_number(
        entry,
        &["used_fraction", "usedFraction", "fraction", "ratio"],
    )?
    .filter(|value| (0.0..=1.0).contains(value))
    {
        return Some(Some(fraction * 100.0));
    }
    if let Some(remaining) = first_number(
        entry,
        &[
            "remaining_percentage",
            "remaining_percent",
            "remainingPercent",
            "percentRemaining",
        ],
    )? {
        return Some(Some(100.0 - remaining));
    }
    let amount = first_number(entry, &["used", "usage", "consumed", "spent"])?;
    let limit = first_number(entry, &["limit", "max", "quota", "allowance", "total"])?;
    Some(
        amount
            .zip(limit.filter(|&value| value != 0.0))
            .map(|(used, limit)| used / limit * 100.0),
    )
}

fn label(key: &str, entry: &Value) -> Option<String> {
    if let Some(minutes) = first_number(
        entry,
        &[
            "window_minutes",
            "windowMinutes",
            "period_minutes",
            "periodMinutes",
        ],
    )?
    .filter(|&value| value > 0.0)
    {
        if minutes >= (1_u64 << 53) as f64 {
            return None;
        }
        let minutes = minutes.round_ties_even() as u64;
        return Some(if minutes % 1440 == 0 {
            format!("{}d", minutes / 1440)
        } else if minutes % 60 == 0 {
            format!("{}h", minutes / 60)
        } else {
            format!("{minutes}m")
        });
    }
    let mut names = Vec::new();
    for field in ["name", "window", "period", "kind", "label", "type"] {
        match &entry[field] {
            Value::Null => (),
            Value::String(name) => names.push(name.as_str()),
            _ => return None,
        }
    }
    names.push(key);
    for name in names.iter().copied() {
        if !name.is_ascii() {
            return None;
        }
        let name = name.to_ascii_lowercase();
        for (label, aliases) in [
            ("5h", &["five_hour", "5h", "5_hour"][..]),
            ("7d", &["seven_day", "week", "7d", "7_day"][..]),
            ("30d", &["month", "30d"][..]),
            ("1d", &["day", "daily", "24h"][..]),
            ("1h", &["hour"][..]),
        ] {
            if aliases.iter().any(|alias| name.contains(*alias)) {
                return Some(label.to_owned());
            }
        }
    }
    let name = names
        .into_iter()
        .find(|name| !name.is_empty())
        .unwrap_or("");
    if name.bytes().any(|byte| byte.is_ascii_alphanumeric())
        && name
            .bytes()
            .all(|byte| byte == b'_' || byte.is_ascii_alphanumeric())
    {
        return Some(name.chars().take(8).collect());
    }
    Some(String::new())
}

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
