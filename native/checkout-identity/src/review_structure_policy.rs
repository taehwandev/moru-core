//! owner: structure review repo-limit policy resolution and relaxed-config warnings.
//! allowed imports: serde_json.
//! forbidden imports: git execution, filesystem reads, lifecycle state, and approval logic.
//! callers/tests: agent_review_structure_policy, test_agent_structure_limits_config.
//! verification: effective limits honor explicit overrides over repo config and emit fallback/relaxed warnings.

use serde_json::{json, Value};

const DEFAULT_RULE_PATH: &str = ".agents/structure-rules.json";
const DEFAULT_CHANGED_PATHS_LIMIT: i64 = 25;

pub(super) fn resolve_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let cfg = obj.get("cfg")?.as_object()?;
    let limits = cfg.get("limits")?.as_object()?;
    let max_file = obj.get("max_file_lines")?.as_i64()?;
    let max_block = obj.get("max_block_lines")?.as_i64()?;
    let max_added = obj.get("max_added_lines")?.as_i64()?;
    let def_file = obj.get("default_file_lines")?.as_i64()?;
    let def_block = obj.get("default_block_lines")?.as_i64()?;
    let def_added = obj.get("default_added_lines")?.as_i64()?;
    let def_public = obj.get("default_public_owners")?.as_i64()?;
    let def_visible = obj.get("default_visible_owners")?.as_i64()?;
    let def_pressure = obj.get("default_new_file_pressure")?.as_i64()?;

    let eff_file = match limits.get("max_source_file_lines").and_then(Value::as_i64) {
        Some(val) if max_file == def_file => val,
        _ => max_file,
    };
    let eff_block = match limits.get("max_function_lines").and_then(Value::as_i64) {
        Some(val) if max_block == def_block => val,
        _ => max_block,
    };
    let eff_added = match limits.get("max_added_lines").and_then(Value::as_i64) {
        Some(val) if max_added == def_added => val,
        _ => max_added,
    };
    let public_limit = limits
        .get("max_public_owners")
        .and_then(Value::as_i64)
        .unwrap_or(def_public);
    let visible_limit = limits
        .get("max_visible_owners")
        .and_then(Value::as_i64)
        .unwrap_or(def_visible);
    let pressure_limit = limits
        .get("new_source_file_pressure_limit")
        .and_then(Value::as_i64)
        .unwrap_or(def_pressure);

    let exclude_paths = string_list(cfg.get("exclude_paths")?)?;
    let creative_paths = string_list(cfg.get("creative_paths")?)?;
    let exclude_blender = cfg.get("exclude_blender_scripts").is_some_and(py_truthy);
    let config_fallback = cfg.get("config_base_fallback").is_some_and(py_truthy);
    let config_present = cfg.get("config_present").is_some_and(py_truthy);
    let config_base_ref = cfg
        .get("config_base_ref")
        .and_then(Value::as_str)
        .unwrap_or("HEAD");
    let config_base_label = cfg
        .get("config_base_label")
        .and_then(Value::as_str)
        .unwrap_or("HEAD");

    let mut relaxed = Vec::new();
    for (label, current, default) in [
        ("limits.max_source_file_lines", eff_file, def_file),
        ("limits.max_function_lines", eff_block, def_block),
        ("limits.max_added_lines", eff_added, def_added),
        ("limits.max_public_owners", public_limit, def_public),
        ("limits.max_visible_owners", visible_limit, def_visible),
        (
            "limits.new_source_file_pressure_limit",
            pressure_limit,
            def_pressure,
        ),
    ] {
        if current != default {
            relaxed.push(format!("{label}={current} (default {default})"));
        }
    }
    if let Some(changed_limit) = limits.get("max_changed_paths").and_then(Value::as_i64) {
        if changed_limit != DEFAULT_CHANGED_PATHS_LIMIT {
            relaxed.push(format!(
                "limits.max_changed_paths={changed_limit} (default {DEFAULT_CHANGED_PATHS_LIMIT})"
            ));
        }
    }
    if !exclude_paths.is_empty() {
        relaxed.push(format!("exclude_paths={}", exclude_paths.join(",")));
    }
    if !creative_paths.is_empty() {
        relaxed.push(format!("creative_paths={}", creative_paths.join(",")));
    }
    if exclude_blender {
        relaxed.push(String::from("exclude_blender_scripts=true"));
    }

    let mut warnings = Vec::new();
    if config_fallback && config_present {
        warnings.push(format!(
            "structure rules: no protected/default branch merge-base found; loaded \
             {DEFAULT_RULE_PATH} from HEAD fallback"
        ));
    }
    if !relaxed.is_empty() {
        warnings.push(format!(
            "structure rules: effective config differs from Moru defaults ({}); \
             structure-review-evidence is required",
            relaxed.join("; ")
        ));
    }

    Some(json!({
        "max_file_lines": eff_file,
        "max_block_lines": eff_block,
        "max_added_lines": eff_added,
        "public_owner_limit": public_limit,
        "visible_owner_limit": visible_limit,
        "new_file_pressure_limit": pressure_limit,
        "exclude_paths": exclude_paths,
        "creative_paths": creative_paths,
        "exclude_blender_scripts": exclude_blender,
        "repo_configured_limits": Value::Object(limits.clone()),
        "relaxed_keys": relaxed,
        "config_base_ref": config_base_ref,
        "config_base_label": config_base_label,
        "config_base_fallback": config_fallback,
        "warnings": warnings,
    }))
}

fn string_list(value: &Value) -> Option<Vec<String>> {
    value
        .as_array()?
        .iter()
        .map(|item| item.as_str().map(str::to_owned))
        .collect()
}

fn py_truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|v| v != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resolve_policy_reports_relaxed_limits_and_fallback_warning() {
        let payload = json!({
            "cfg": {
                "limits": {"max_source_file_lines": 600, "max_changed_paths": 45},
                "exclude_paths": ["assets/raw/**"],
                "creative_paths": ["scenes/**"],
                "exclude_blender_scripts": true,
                "config_base_ref": "HEAD",
                "config_base_label": "HEAD",
                "config_base_fallback": true,
                "config_present": true
            },
            "max_file_lines": 500, "max_block_lines": 120, "max_added_lines": 300,
            "default_file_lines": 500, "default_block_lines": 120, "default_added_lines": 300,
            "default_public_owners": 1, "default_visible_owners": 4, "default_new_file_pressure": 20
        });
        let policy = resolve_policy(&payload).expect("policy");
        assert_eq!(policy["max_file_lines"], 600);
        assert_eq!(policy["warnings"].as_array().unwrap().len(), 2);
        assert!(policy["relaxed_keys"]
            .as_array()
            .unwrap()
            .iter()
            .any(|v| v == "exclude_blender_scripts=true"));
    }
}
