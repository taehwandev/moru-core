//! owner: Grok cached window selection; allowed imports: serde_json, PythonFloat and PythonText; forbidden imports: providers, files and refresh; callers/tests: GrokStatusline and offline decision probe; verification: expiry, first label and display limits
use crate::{python_float::PythonFloat, python_text::PythonText};
use serde_json::Value;

pub(crate) fn plan_windows(data: &Value) -> Option<Vec<(String, f64)>> {
    let mut windows = Vec::new();
    collect(data, "", 0, &mut windows)?;
    Some(windows)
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
            if windows.len() == 3 {
                break;
            }
        }
    } else if let Some(entries) = value.as_array() {
        for child in entries {
            collect(child, key, depth + 1, windows)?;
            if windows.len() == 3 {
                break;
            }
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
            // The reference strips the input before removing percent signs.
            // Whitespace exposed by that removal follows float() semantics.
            let text = text
                .trim_matches(PythonText::whitespace)
                .trim_end_matches('%');
            let number = if text.is_ascii() && !text.contains('_') {
                text.trim_matches([' ', '\t', '\r', '\n', '\x0b', '\x0c'])
                    .parse::<f64>()
                    .ok()?
            } else {
                PythonFloat::parse(text)?
            };
            return number.is_finite().then_some(Some(number));
        }
    }
    Some(None)
}

#[test]
fn cached_numeric_strings_keep_percentage_precedence_and_decline_ambiguous_data() {
    let data = serde_json::json!([
        {"window_minutes":"３_００","used_percent":"\u{1c}４_０ %%","percent":80},
        {"name":"week","remainingPercent":"١٠%"},
        {"name":"daily","used_fraction":"０.２５"}
    ]);
    assert_eq!(
        plan_windows(&data).unwrap(),
        vec![
            ("5h".to_owned(), 40.0),
            ("7d".to_owned(), 90.0),
            ("1d".to_owned(), 25.0)
        ]
    );
    for bad in ["_5", "1__0", "NaN", "5\u{1c}%"] {
        assert!(plan_windows(&serde_json::json!({"week":{"percent":bad}})).is_none());
    }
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
        // Only ASCII aliases are searched. Defer non-ASCII case changes
        // (including the Kelvin sign) to the interpreter's Unicode profile.
        if name
            .chars()
            .any(|ch| !ch.is_ascii() && !ch.to_lowercase().eq([ch]))
        {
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
    if name.chars().any(|ch| ch != '_') && name.chars().all(PythonText::word) {
        return Some(name.chars().take(8).collect());
    }
    Some(String::new())
}
