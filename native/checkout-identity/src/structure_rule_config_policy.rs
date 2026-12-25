//! owner: StructureRuleConfigPolicy; allowed imports: serde_json and crate::python_text::PythonText;
//! forbidden imports: filesystem, process, environment, clocks, git commands or state writers;
//! callers/tests: structure_check_policy.rs, scripts/agent_structure_rule_config.py, structure_check_policy_tests.rs, test_agent_structure_check_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_structure_limits_config tests.test_agent_structure_rule_config tests.test_agent_structure_check_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};
use std::collections::HashSet;

const STRUCTURE_CODE_EXTENSIONS: &[&str] = &[
    ".c", ".cc", ".cpp", ".cs", ".css", ".cjs", ".dart", ".go", ".h", ".hpp", ".java", ".js",
    ".jsx", ".kt", ".kts", ".m", ".mjs", ".mm", ".php", ".py", ".rb", ".rs", ".sass", ".scss",
    ".svelte", ".swift", ".ts", ".tsx", ".vue",
];
const BROAD_CODE_ROOT_NAMES: &[&str] = &[
    "src", "lib", "app", "apps", "packages", "pkg", "scripts", "source", "sources",
];

pub(super) struct StructureRuleConfigPolicy;

impl StructureRuleConfigPolicy {
    pub(super) fn validate_limits(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let label = obj.get("path_label")?.as_str()?;
        let include_blender = match obj.get("include_blender_flag") {
            None | Some(Value::Null) => false,
            Some(Value::Bool(b)) => *b,
            _ => return None,
        };
        let (mut limits, mut failures) = (Map::new(), Vec::new());
        match obj.get("raw_limits").unwrap_or(&Value::Null) {
            Value::Null => {}
            Value::Object(map) => {
                for (key, value) in map {
                    validate_limit_entry(label, key, value, &mut limits, &mut failures)?;
                }
            }
            _ => failures.push(format!(
                "structure rules: {label} field `limits` must be a JSON object"
            )),
        }
        let (exclude_blender_scripts, blender_failure) =
            match (include_blender, obj.get("raw_exclude_blender_scripts")) {
                (false, _) | (true, None | Some(Value::Null)) => (false, None),
                (true, Some(Value::Bool(b))) => (*b, None),
                (true, _) => (
                    false,
                    Some(format!(
                    "structure rules: {label} field `exclude_blender_scripts` must be a boolean"
                )),
                ),
            };
        Some(json!({
            "limits": Value::Object(limits), "failures": failures,
            "exclude_blender_scripts": exclude_blender_scripts, "blender_failure": blender_failure,
        }))
    }

    pub(super) fn evaluate_glob(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("mode")?.as_str()? {
            mode @ ("exclude" | "creative") => Some(json!({
                "reason": forbidden_pattern(obj.get("pattern")?.as_str()?, mode == "exclude")
            })),
            "string_list" => {
                let (items, failure) = parse_string_list(
                    obj.get("value").unwrap_or(&Value::Null),
                    obj.get("path_label")?.as_str()?,
                    obj.get("field")?.as_str()?,
                );
                Some(json!({"items": items, "failure": failure}))
            }
            "batch" => {
                let label = obj.get("path_label")?.as_str()?;
                let mut failures = Vec::new();
                let exclude_paths = collect_patterns(
                    obj.get("raw_exclude_paths").unwrap_or(&Value::Null),
                    label,
                    "exclude_paths",
                    true,
                    &mut failures,
                );
                let creative_paths = collect_patterns(
                    obj.get("raw_creative_paths").unwrap_or(&Value::Null),
                    label,
                    "creative_paths",
                    false,
                    &mut failures,
                );
                Some(json!({
                    "exclude_paths": exclude_paths,
                    "creative_paths": creative_paths,
                    "failures": failures,
                }))
            }
            _ => None,
        }
    }
}

fn validate_limit_entry(
    label: &str,
    key: &str,
    value: &Value,
    limits: &mut Map<String, Value>,
    failures: &mut Vec<String>,
) -> Option<()> {
    let Some((canonical, cap)) = canonical_limit_key(key) else {
        failures.push(format!(
            "structure rules: {label} unknown limits key `{key}`"
        ));
        return Some(());
    };
    let pos_msg =
        || format!("structure rules: {label} field `limits.{key}` must be a positive integer");
    let Value::Number(num) = value else {
        failures.push(pos_msg());
        return Some(());
    };
    if let Some(val) = num
        .as_i64()
        .map(i128::from)
        .or_else(|| num.as_u64().map(i128::from))
    {
        if val <= 0 {
            failures.push(pos_msg());
        } else if val > i128::from(cap) {
            failures.push(format!(
                "structure rules: {label} field `limits.{key}` ({val}) exceeds maximum allowed cap ({cap})"
            ));
        } else {
            limits
                .entry(canonical.to_string())
                .or_insert_with(|| json!(val as i64));
        }
    } else if num.as_f64().is_some_and(|val| val.abs() < 9e15) {
        failures.push(pos_msg());
    } else {
        return None;
    }
    Some(())
}

fn canonical_limit_key(key: &str) -> Option<(&'static str, i64)> {
    match key {
        "max_source_file_lines" | "max_file_lines" => Some(("max_source_file_lines", 1000)),
        "max_added_lines" => Some(("max_added_lines", 600)),
        "max_function_lines" | "max_block_lines" => Some(("max_function_lines", 240)),
        "max_changed_paths" => Some(("max_changed_paths", 50)),
        "max_public_owners" => Some(("max_public_owners", 2)),
        "max_visible_owners" => Some(("max_visible_owners", 8)),
        "new_source_file_pressure_limit" => Some(("new_source_file_pressure_limit", 40)),
        _ => None,
    }
}

fn glob_parts(normalized: &str) -> Vec<&str> {
    let mut slice = normalized;
    while let Some(rest) = slice.strip_prefix("./") {
        slice = rest;
    }
    slice
        .trim_start_matches('/')
        .split('/')
        .filter(|p| !p.is_empty() && *p != ".")
        .collect()
}

fn is_wildcard(part: &str) -> bool {
    let wild = |s: &str| !s.is_empty() && s.bytes().all(|b| b == b'*' || b == b'?');
    match part.split_once('.') {
        Some((left, right)) => wild(left) && wild(right),
        None => wild(part),
    }
}

fn wildcard_ext_suffix(lower_tail: &str) -> Option<&str> {
    let wild_len = lower_tail
        .bytes()
        .take_while(|&b| b == b'*' || b == b'?')
        .count();
    let rest = (wild_len > 0).then(|| &lower_tail[wild_len..])?;
    let ok = rest.len() >= 2
        && rest.starts_with('.')
        && rest[1..]
            .bytes()
            .all(|b| matches!(b, b'a'..=b'z' | b'0'..=b'9' | b'_' | b'+' | b'.' | b'-'));
    ok.then_some(rest)
}

fn code_wide_glob_reason(parts: &[&str]) -> Option<String> {
    if parts.is_empty() {
        return Some("empty or catch-all pattern".to_string());
    }
    let broad = |s: &str| BROAD_CODE_ROOT_NAMES.contains(&PythonText::lowercase(s).as_str());
    let last_lower = PythonText::lowercase(parts[parts.len() - 1]);
    if let Some(ext) =
        wildcard_ext_suffix(&last_lower).filter(|e| STRUCTURE_CODE_EXTENSIONS.contains(e))
    {
        let prefix = &parts[..parts.len() - 1];
        if prefix.iter().all(|p| is_wildcard(p)) {
            return Some(format!("repo-wide code extension match `{ext}`"));
        }
        if !prefix.is_empty() && broad(prefix[0]) && prefix[1..].iter().all(|p| is_wildcard(p)) {
            return Some(format!("broad code root `{}` match", prefix[0]));
        }
    }
    if broad(parts[0]) && parts.len() >= 2 && parts[1..].iter().all(|p| is_wildcard(p)) {
        return Some(format!("broad code root `{}` catch-all", parts[0]));
    }
    None
}

fn forbidden_pattern(pattern: &str, exclude: bool) -> Option<String> {
    let normalized = pattern
        .trim_matches(PythonText::whitespace)
        .replace('\\', "/");
    let parts = glob_parts(&normalized);
    if parts.is_empty() || parts.iter().all(|p| is_wildcard(p)) {
        return Some(if exclude {
            format!("catch-all pattern `{pattern}` cannot exclude repository files")
        } else {
            format!("catch-all pattern `{pattern}` cannot mark repository files as creative")
        });
    }
    if exclude {
        let lowered = PythonText::lowercase(&normalized);
        if let Some(&ext) = STRUCTURE_CODE_EXTENSIONS
            .iter()
            .find(|&&ext| lowered.ends_with(ext))
        {
            return Some(format!(
                "pattern `{pattern}` cannot exclude code extension `{ext}`"
            ));
        }
    }
    code_wide_glob_reason(&parts).map(|r| {
        if exclude {
            format!("pattern `{pattern}` cannot exclude {r}")
        } else {
            format!("code-wide pattern `{pattern}` cannot mark {r} as creative")
        }
    })
}

fn parse_string_list(value: &Value, label: &str, field: &str) -> (Vec<String>, Option<String>) {
    if value.is_null() {
        return (Vec::new(), None);
    }
    let cleaned = value.as_array().and_then(|items| {
        items
            .iter()
            .map(|item| {
                item.as_str()
                    .map(|s| s.trim_matches(PythonText::whitespace))
                    .filter(|s| !s.is_empty())
                    .map(str::to_string)
            })
            .collect::<Option<Vec<String>>>()
    });
    match cleaned {
        Some(items) => (items, None),
        None => (
            Vec::new(),
            Some(format!(
                "structure rules: {label} field `{field}` must be a list of strings"
            )),
        ),
    }
}

fn collect_patterns(
    raw: &Value,
    label: &str,
    field: &str,
    exclude: bool,
    failures: &mut Vec<String>,
) -> Vec<String> {
    let (items, failure) = parse_string_list(raw, label, field);
    if let Some(msg) = failure {
        failures.push(msg);
        return Vec::new();
    }
    let (mut accepted, mut seen) = (Vec::new(), HashSet::new());
    for pattern in items {
        if let Some(problem) = forbidden_pattern(&pattern, exclude) {
            failures.push(format!("structure rules: {label} {field} {problem}"));
        } else if seen.insert(pattern.clone()) {
            accepted.push(pattern);
        }
    }
    accepted
}
