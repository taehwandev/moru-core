use crate::python_float::PythonFloat as QuotaNumber;
use crate::python_json::{Object as Map, PythonJson, Value};

use super::gauge::Gauge;
use super::py::Py;

const USED_KEYS: [&str; 4] = ["used_percentage", "used_percent", "percent", "utilization"];
const LABELS: [&str; 2] = ["5h", "7d"];

pub(crate) struct Quota;

impl Quota {
    /// None means an unsupported shape was met and Python must decide.
    pub(crate) fn render(root: &Map, color: bool) -> Option<String> {
        let mut slots: [Option<f64>; 2] = [None, None];
        let mut observe = |key: &str, entry: &Map| -> Option<()> {
            if let Some(used) = Self::used(entry)? {
                if let Some(slot) = Self::slot(key, entry)? {
                    slots[slot] = Some(used);
                }
            }
            Some(())
        };
        match root.get("rate_limits") {
            Some(Value::Object(limits)) => {
                for (key, value) in limits.iter() {
                    if let Value::Object(entry) = value {
                        observe(key, entry)?;
                    }
                }
            }
            Some(Value::Array(items)) => {
                for item in items {
                    if let Value::Object(entry) = item {
                        match Py::pick(entry, &["kind", "window"]) {
                            None => observe("", entry)?,
                            Some(Value::String(name)) => observe(name, entry)?,
                            Some(value) => observe(&PythonJson::string(value), entry)?,
                        }
                    }
                }
            }
            _ => {}
        }

        // Only the last usable observation for each window is displayed.
        if slots.iter().flatten().any(|used| !used.is_finite()) {
            return None;
        }
        let mut line = String::new();
        for (used, label) in slots.into_iter().zip(LABELS) {
            if let Some(used) = used {
                Self::append(&mut line, label, used, color)?;
            }
        }
        Some(line)
    }

    pub(super) fn append(line: &mut String, label: &str, used: f64, color: bool) -> Option<()> {
        use std::fmt::Write;
        if !line.is_empty() {
            line.push_str(" · ");
        }
        let remaining = (100.0 - used).round_ties_even().clamp(0.0, 100.0) as u32;
        let mark = if remaining <= 15 { "!" } else { "" };
        if color {
            line.push_str(if remaining <= 15 {
                "\x1b[1m\x1b[31m"
            } else if remaining <= 40 {
                "\x1b[33m"
            } else {
                "\x1b[36m"
            });
        }
        write!(
            line,
            "{mark}{label} {} {remaining:>3}%",
            Gauge::render(remaining)
        )
        .ok()?;
        if color {
            line.push_str("\x1b[0m");
        }
        Some(())
    }

    fn slot(key: &str, entry: &Map) -> Option<Option<usize>> {
        let window = match entry.get("window_minutes") {
            Some(Value::Number(value)) => Some(value.as_float()?),
            Some(Value::String(value)) => QuotaNumber::parse(value),
            _ => None,
        }
        .filter(|minutes| *minutes > 0.0);
        if let Some(minutes) = window {
            if !minutes.is_finite() {
                return None;
            }
            let rounded = minutes.round_ties_even();
            return Some(if rounded == 300.0 {
                Some(0)
            } else if rounded == 10080.0 {
                Some(1)
            } else {
                None
            });
        }
        let key = key.to_lowercase();
        Some(
            if key.contains("five_hour")
                || key.contains("5_hour")
                || key == "session"
                || key == "primary"
            {
                Some(0)
            } else if key.contains("seven_day")
                || key.contains("7_day")
                || key.contains("week")
                || key == "secondary"
            {
                Some(1)
            } else {
                None
            },
        )
    }

    /// Outer None: unsupported, use Python. Inner None: no convertible value.
    fn used(entry: &Map) -> Option<Option<f64>> {
        for name in USED_KEYS {
            match entry.get(name) {
                Some(Value::Number(number)) => return number.as_float().map(Some),
                Some(Value::String(text)) => {
                    if let Some(value) = QuotaNumber::parse(text) {
                        return Some(Some(value));
                    }
                }
                _ => {}
            }
        }
        Some(None)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn later_valid_entries_replace_only_their_selected_window() {
        let root = Value::from(serde_json::json!({"rate_limits":[
            {"kind":"primary","percent":"NaN"},
            {"kind":"secondary","percent":40},
            {"kind":false,"window":"primary","percent":20},
            {"kind":"primary","window_minutes":60,"percent":90},
            {"kind":"primary","percent":true},
            null
        ]}));
        assert_eq!(
            Quota::render(root.as_object().unwrap(), false).as_deref(),
            Some("5h ██████▍░  80% · 7d ████▊░░░  60%")
        );
    }

    #[test]
    fn quota_defers_only_live_nonfinite_rounding() {
        let render = |limits: serde_json::Value| {
            let mut root = crate::python_json::Object::new();
            root.insert(
                "rate_limits".into(),
                crate::python_json::Value::from(limits),
            );
            Quota::render(&root, false)
        };
        assert!(render(serde_json::json!({"primary":{"used_percentage":"nan"}})).is_none());
        assert!(
            render(serde_json::json!({"unknown":{"used_percentage":"nan"}}))
                .unwrap()
                .is_empty()
        );
        assert!(render(
            serde_json::json!({"primary":{"used_percentage":"1","window_minutes":"Infinity"}})
        )
        .is_none());
        assert!(render(
            serde_json::json!({"primary":{"used_percentage":"1","window_minutes":"-Infinity"}})
        )
        .unwrap()
        .contains("99%"));
        assert!(
            render(serde_json::json!({"primary":{"used_percentage":"bad_","percent":"١٢"}}))
                .unwrap()
                .contains("88%")
        );
        assert!(render(
            serde_json::json!([{"kind":"primary","percent":"nan"},{"kind":"primary","percent":"1"}])
        )
        .unwrap()
        .contains("99%"));
    }
}
