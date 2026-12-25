//! owner: panic-free completion-probe rendering for project-discover text and sorted ASCII-escaped JSON output.
//! allowed imports: serde_json only.
//! forbidden imports: filesystem, process execution, environment, and caches.
//! callers/tests: discovery_policy_probe, project-discover, agent_project_types, and discovery parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Value};

const MAX_CANDIDATES: usize = 512;

pub(super) struct DiscoveryOutputFormat;

impl DiscoveryOutputFormat {
    pub(super) fn format(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 2 {
            return None;
        }
        let (result, fmt) = (obj.get("result")?, obj.get("format")?.as_str()?);
        let res_obj = result.as_object()?;
        if res_obj.len() != 3 {
            return None;
        }
        let status = res_obj.get("status")?.as_str()?;
        let exit_code: i64 = match status {
            "selected" => 0,
            "ambiguous" => 2,
            "not_found" => 3,
            _ => return None,
        };
        let selected = res_obj.get("selected_project")?;
        if !selected.is_null() {
            Self::validate_candidate(selected)?;
        }
        let candidates = res_obj.get("candidates")?.as_array()?;
        if candidates.len() > MAX_CANDIDATES {
            return None;
        }
        for item in candidates {
            Self::validate_candidate(item)?;
        }
        let output = match fmt {
            "json" => Self::ascii_json_no_newline(result.clone())?,
            "text" => Self::render_text(status, selected, candidates)?,
            _ => return None,
        };
        Some(json!({"output": output, "exit_code": exit_code}))
    }

    pub(super) fn validate_candidate(value: &Value) -> Option<()> {
        let obj = value.as_object()?;
        if obj.len() != 7 {
            return None;
        }
        obj.get("path")?.as_str()?;
        obj.get("confidence")?.as_i64()?;
        for key in [
            "reasons",
            "instruction_files",
            "markers",
            "sources",
            "aliases",
        ] {
            Self::str_slice(obj.get(key)?.as_array()?)?;
        }
        Some(())
    }

    fn render_text(status: &str, selected: &Value, candidates: &[Value]) -> Option<String> {
        if status == "selected" && selected.is_object() {
            let mut lines = vec![
                "status: selected".into(),
                format!("project: {}", selected["path"].as_str()?),
            ];
            let files = Self::str_slice(selected["instruction_files"].as_array()?)?;
            if !files.is_empty() {
                lines.push("instruction_files:".into());
                lines.extend(files.into_iter().map(|f| format!("- {}", f)));
            }
            return Some(lines.join("\n"));
        }
        let mut lines = vec![format!("status: {}", status)];
        if !candidates.is_empty() {
            lines.push("candidates:".into());
            for c in candidates {
                lines.push(format!(
                    "- {} ({})",
                    c["path"].as_str()?,
                    c["confidence"].as_i64()?
                ));
                for (key, label) in [
                    ("reasons", "reason"),
                    ("instruction_files", "instruction_files"),
                ] {
                    let items = Self::str_slice(c[key].as_array()?)?;
                    if !items.is_empty() {
                        lines.push(format!("  {}: {}", label, items.join(", ")));
                    }
                }
            }
        }
        Some(lines.join("\n"))
    }

    fn str_slice(items: &[Value]) -> Option<Vec<&str>> {
        items.iter().map(Value::as_str).collect()
    }

    fn ordered(value: Value) -> Value {
        match value {
            Value::Object(map) => {
                let mut pairs: Vec<_> = map.into_iter().collect();
                pairs.sort_by(|a, b| a.0.cmp(&b.0));
                Value::Object(
                    pairs
                        .into_iter()
                        .map(|(k, v)| (k, Self::ordered(v)))
                        .collect(),
                )
            }
            Value::Array(items) => Value::Array(items.into_iter().map(Self::ordered).collect()),
            other => other,
        }
    }

    fn ascii_json_no_newline(value: Value) -> Option<String> {
        let mut out = String::new();
        for ch in serde_json::to_string_pretty(&Self::ordered(value))
            .ok()?
            .chars()
        {
            if ch.is_ascii() {
                out.push(ch);
            } else {
                for word in ch.encode_utf16(&mut [0; 2]) {
                    out.push_str(&format!("\\u{:04x}", word));
                }
            }
        }
        Some(out)
    }
}
