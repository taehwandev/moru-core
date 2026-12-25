//! owner: GrokStatuslineSetupPolicy; allowed imports: serde_json, std::collections::HashMap, crate::python_text::PythonText, crate::statusline::Renderer;
//! forbidden imports: filesystem reads/writes, network, subprocesses, environment, or clocks;
//! callers/tests: scripts/support/grok_setup.py, grok_statusline_setup_policy_tests.rs, test_grok_statusline_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_grok_setup tests.test_grok_statusline_policy_native.

use crate::python_text::PythonText;
use crate::statusline::Renderer;
use serde_json::{json, Value};
use std::collections::HashMap;

pub(super) struct GrokStatuslineSetupPolicy;

impl GrokStatuslineSetupPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "grok-statusline-setup-plan" => setup_plan(payload),
            _ => None,
        }
    }
}

fn parse_header(line: &str) -> Option<String> {
    let trimmed = Renderer::strip(line);
    let rest = trimmed.strip_prefix('[')?;
    let (inner, after) = rest.split_once(']')?;
    let after = Renderer::strip(after);
    if !after.is_empty() && !after.starts_with('#') {
        return None;
    }
    let inner = Renderer::strip(inner);
    if inner.is_empty()
        || !inner
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.' | b'-' | b' '))
    {
        return None;
    }
    let normalized = inner
        .split('.')
        .map(|part| part.trim_matches(' '))
        .collect::<Vec<_>>()
        .join(".");
    Some(normalized)
}

fn find_table(lines: &[&str], name: &str) -> Option<(usize, usize)> {
    for (index, line) in lines.iter().enumerate() {
        if parse_header(line).as_deref() == Some(name) {
            let mut end = index + 1;
            while end < lines.len() && !Renderer::strip(lines[end]).starts_with('[') {
                end += 1;
            }
            return Some((index, end));
        }
    }
    None
}

fn parse_table_keys<'a>(
    lines: &[&'a str],
    start: usize,
    end: usize,
) -> HashMap<&'a str, (usize, &'a str)> {
    let mut keys = HashMap::new();
    for (offset, line) in lines[start + 1..end].iter().enumerate() {
        let Some((lhs, rhs)) = line.split_once('=') else {
            continue;
        };
        let key = Renderer::strip(lhs);
        if key.is_empty()
            || !key
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
        {
            continue;
        }
        keys.insert(key, (start + 1 + offset, Renderer::strip(rhs)));
    }
    keys
}

fn setup_plan(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let original = obj.get("original")?.as_str()?;
    let table = obj.get("table")?.as_str()?;
    if table.is_empty() {
        return None;
    }
    let dry_run = obj.get("dry_run")?.as_bool()?;
    let has_conflict = obj.get("has_conflict")?.as_bool()?;
    let raw_entries = obj.get("entries")?.as_array()?;
    let mut entries = Vec::with_capacity(raw_entries.len());
    let mut seen = HashMap::with_capacity(raw_entries.len());
    for pair in raw_entries {
        let arr = pair.as_array()?;
        if arr.len() != 2 {
            return None;
        }
        let key = arr[0].as_str()?;
        let val = arr[1].as_str()?;
        if seen.insert(key, ()).is_some() {
            return None;
        }
        entries.push((key, val));
    }

    if has_conflict {
        return Some(json!({
            "status": "conflict",
            "should_write": false,
            "updated_text": Value::Null,
        }));
    }

    let lines = PythonText::splitlines(original);
    let Some((start, end)) = find_table(&lines, table) else {
        if dry_run {
            return Some(json!({
                "status": "missing",
                "should_write": false,
                "updated_text": Value::Null,
            }));
        }
        let separator = if original.is_empty() || original.ends_with("\n\n") {
            ""
        } else if original.ends_with('\n') {
            "\n"
        } else {
            "\n\n"
        };
        let body = entries
            .iter()
            .map(|(k, v)| format!("{k} = {v}"))
            .collect::<Vec<_>>()
            .join("\n");
        let updated = format!("{original}{separator}[{table}]\n{body}\n");
        return Some(json!({
            "status": "installed",
            "should_write": true,
            "updated_text": updated,
        }));
    };

    let keys = parse_table_keys(&lines, start, end);
    if entries
        .iter()
        .all(|&(k, v)| keys.get(k).map(|(_, existing)| *existing) == Some(v))
    {
        return Some(json!({
            "status": "ok",
            "should_write": false,
            "updated_text": Value::Null,
        }));
    }
    if dry_run {
        return Some(json!({
            "status": "would_update",
            "should_write": false,
            "updated_text": Value::Null,
        }));
    }

    let mut out: Vec<String> = lines.iter().map(|s| (*s).to_owned()).collect();
    let mut insert_at = end;
    while insert_at > start + 1 && Renderer::strip(&out[insert_at - 1]).is_empty() {
        insert_at -= 1;
    }
    let mut added = Vec::new();
    for (k, v) in entries {
        if let Some((idx, _)) = keys.get(k) {
            out[*idx] = format!("{k} = {v}");
        } else {
            added.push(format!("{k} = {v}"));
        }
    }
    out.splice(insert_at..insert_at, added);
    let mut updated = out.join("\n");
    updated.push('\n');
    Some(json!({
        "status": "installed",
        "should_write": true,
        "updated_text": updated,
    }))
}

#[cfg(test)]
#[path = "grok_statusline_setup_policy_tests.rs"]
mod tests;
