//! owner: boundary note field matching, requirement formatting, template assembly, and package grouping.
//! allowed imports: serde_json, std::collections::BTreeMap.
//! forbidden imports: filesystem, git/process execution, network, and review state mutation.
//! callers/tests: scripts/agent_review_boundary.py and tests/test_agent_review_boundary.py.
//! verification: alias normalization, 5-item cap formatting, template generation, and inline tests.

use serde_json::{json, Map, Value};
use std::collections::BTreeMap;

const MAX_ITEMS: usize = 2048;
const MAX_EVIDENCE_BYTES: usize = 64 * 1024;
const BOUNDARY_NOTE_TEMPLATE: &str = "owner: <owning module>; allowed imports: <modules>; forbidden imports: <modules>; callers/tests: <callers and tests>; verification: <check run>";

const BOUNDARY_FIELDS: [(&str, &[&str]); 5] = [
    ("owner", &["owner"]),
    ("allowed imports", &["allowed imports", "allowed import", "allowed_imports"]),
    ("forbidden imports", &["forbidden imports", "forbidden import", "forbidden_imports"]),
    ("callers", &["callers", "caller", "tests", "consumers"]),
    ("verification", &["verification", "verify", "check", "command"]),
];

pub(super) fn evaluate(payload: &Value) -> Option<Value> {
    let map = payload.as_object()?;
    let mode = map.get("mode")?.as_str()?;
    match mode {
        "missing-fields" => missing_fields(map),
        "format-requirements" => format_requirements(map),
        "evidence-template" => evidence_template(map),
        "group-added" => group_added(map),
        _ => None,
    }
}

fn missing_fields(map: &Map<String, Value>) -> Option<Value> {
    if map.len() != 2 {
        return None;
    }
    let evidence = map.get("evidence")?.as_str()?;
    if evidence.len() > MAX_EVIDENCE_BYTES {
        return None;
    }
    let lowered = evidence.to_lowercase().replace('_', " ").replace('-', " ");
    let normalized = lowered.split_whitespace().collect::<Vec<_>>().join(" ");
    let mut missing = Vec::new();
    for (label, aliases) in BOUNDARY_FIELDS {
        if !aliases.iter().any(|alias| normalized.contains(alias)) {
            missing.push(label);
        }
    }
    Some(json!({"missing": missing}))
}

fn format_requirements(map: &Map<String, Value>) -> Option<Value> {
    if map.len() != 2 {
        return None;
    }
    let requirements = map.get("requirements")?.as_array()?;
    if requirements.len() > MAX_ITEMS {
        return None;
    }
    let mut visible = Vec::new();
    for item in requirements.iter().take(5) {
        let obj = item.as_object()?;
        let pkg = obj.get("package")?.as_str()?;
        let reason = obj.get("reason")?.as_str()?;
        visible.push(format!("{pkg} ({reason})"));
    }
    let mut out = visible.join("; ");
    if requirements.len() > 5 {
        out.push_str(&format!("; ... (+{} more)", requirements.len() - 5));
    }
    Some(json!({"formatted": out}))
}

fn evidence_template(map: &Map<String, Value>) -> Option<Value> {
    if map.len() != 4 {
        return None;
    }
    let checked = map.get("checked_paths")?.as_array()?;
    let warnings = map.get("warnings")?.as_array()?;
    let has_boundary = map.get("has_boundary_requirements")?.as_bool()?;
    if checked.len() > MAX_ITEMS || warnings.len() > MAX_ITEMS {
        return None;
    }
    let warn_strs: Vec<&str> = warnings.iter().map(Value::as_str).collect::<Option<_>>()?;
    let mut named: Vec<&str> = Vec::new();
    for item in checked {
        let p = item.as_str()?;
        if warn_strs.iter().any(|w| w.contains(p)) {
            named.push(p);
        }
    }
    if named.is_empty() {
        named.push("<file>");
    }
    let mut parts: Vec<String> = named
        .into_iter()
        .map(|p| format!("{p}: expands public owner surface? <yes/no>; why the code stays here: <reason>"))
        .collect();
    if has_boundary {
        parts.push(BOUNDARY_NOTE_TEMPLATE.to_string());
    }
    let template = format!(
        "fill-in template: --structure-review-evidence \"{}\"",
        parts.join(" | ")
    );
    Some(json!({"template": template}))
}

fn group_added(map: &Map<String, Value>) -> Option<Value> {
    if map.len() != 2 {
        return None;
    }
    let rows = map.get("added_paths")?.as_array()?;
    if rows.len() > MAX_ITEMS {
        return None;
    }
    let mut groups: BTreeMap<&str, Vec<&str>> = BTreeMap::new();
    for row in rows {
        let pair = row.as_array()?;
        if pair.len() != 2 {
            return None;
        }
        let parent = pair[0].as_str()?;
        let path = pair[1].as_str()?;
        groups.entry(parent).or_default().push(path);
    }
    let out: Vec<Value> = groups
        .into_iter()
        .map(|(parent, added)| json!({"parent": parent, "added": added}))
        .collect();
    Some(json!({"groups": out}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn checks_missing_fields_and_builds_template() {
        let res = evaluate(&json!({"mode": "missing-fields", "evidence": "owner: x; verify: y"})).unwrap();
        assert_eq!(res, json!({"missing": ["allowed imports", "forbidden imports", "callers"]}));
        let tpl = evaluate(&json!({
            "mode": "evidence-template",
            "checked_paths": ["a.py", "b.py"],
            "warnings": ["a.py is over 500 lines"],
            "has_boundary_requirements": true,
        }))
        .unwrap();
        let text = tpl["template"].as_str().unwrap();
        assert!(text.contains("a.py: expands public owner surface?"));
        assert!(!text.contains("b.py"));
        assert!(text.contains("allowed imports: <modules>"));
    }
}
