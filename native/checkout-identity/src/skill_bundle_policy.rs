//! owner: SkillBundlePolicy; allowed imports: serde_json, crate::python_text::PythonText, and child skill_bundle_plan_guard;
//! forbidden imports: filesystem, process, environment, or clocks;
//! callers/tests: scripts/migrate_skill_bundles.py, skill_bundle_policy_tests.rs, test_migrate_skill_bundles_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_migrate_skill_bundles tests.test_migrate_skill_bundles_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Value};

#[path = "skill_bundle_plan_guard.rs"]
mod plan_guard;

const CLI_FLAGS: &[&str] = &["--help", "--keep-stubs", "--dry-run"];

enum FlagMatch {
    Unique(&'static str),
    Ambiguous,
    None,
}

pub(super) struct SkillBundlePolicy;

impl SkillBundlePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "skill-bundle-cli-parse" => parse_cli(payload),
            "skill-bundle-validate-plan" => validate_plan(payload),
            "skill-bundle-report-policy" => evaluate_report(payload),
            _ => None,
        }
    }
}

fn cli_reply(
    status: &str,
    keep_stubs: bool,
    dry_run: bool,
    exit_code: i64,
    kind: Option<&str>,
    detail: Option<&str>,
) -> Value {
    let mode = if status != "ok" {
        Value::Null
    } else if dry_run {
        json!("dry_run")
    } else if keep_stubs {
        json!("keep_stubs")
    } else {
        json!("remove_sources")
    };
    json!({
        "status": status, "keep_stubs": keep_stubs, "dry_run": dry_run, "mode": mode,
        "exit_code": exit_code, "error_kind": kind, "error_detail": detail,
    })
}

fn match_flag(name: &str) -> FlagMatch {
    if name.len() < 3 || !name.starts_with("--") {
        return FlagMatch::None;
    }
    if let Some(&exact) = CLI_FLAGS.iter().find(|&&f| f == name) {
        return FlagMatch::Unique(exact);
    }
    let mut matched = None;
    for &flag in CLI_FLAGS {
        if flag.starts_with(name) {
            if matched.is_some() {
                return FlagMatch::Ambiguous;
            }
            matched = Some(flag);
        }
    }
    matched.map_or(FlagMatch::None, FlagMatch::Unique)
}

fn parse_cli(payload: &Value) -> Option<Value> {
    let argv = payload
        .as_object()?
        .get("argv")?
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<Vec<&str>>>()?;
    let (mut keep_stubs, mut dry_run, mut after_dd) = (false, false, false);
    let mut extras = Vec::new();
    for tok in argv {
        if after_dd {
            extras.push(tok);
            continue;
        }
        if tok == "--" {
            after_dd = true;
            continue;
        }
        if tok == "-h" {
            return Some(cli_reply("help", false, false, 0, None, None));
        }
        if tok.starts_with("-h") {
            return None;
        }
        let (name, inline) = tok
            .split_once('=')
            .map_or((tok, None), |(k, v)| (k, Some(v)));
        match match_flag(name) {
            FlagMatch::Ambiguous => {
                return Some(cli_reply(
                    "error",
                    false,
                    false,
                    2,
                    Some("ambiguous_option"),
                    Some(name),
                ));
            }
            FlagMatch::None => extras.push(tok),
            FlagMatch::Unique("--help") => {
                return Some(if inline.is_some() {
                    cli_reply(
                        "error",
                        false,
                        false,
                        2,
                        Some("ignored_argument"),
                        Some("-h/--help"),
                    )
                } else {
                    cli_reply("help", false, false, 0, None, None)
                });
            }
            FlagMatch::Unique(flag @ ("--keep-stubs" | "--dry-run")) => {
                if inline.is_some() {
                    return Some(cli_reply(
                        "error",
                        false,
                        false,
                        2,
                        Some("ignored_argument"),
                        Some(flag),
                    ));
                }
                if flag == "--keep-stubs" {
                    keep_stubs = true;
                } else {
                    dry_run = true;
                }
            }
            FlagMatch::Unique(_) => {}
        }
    }
    if !extras.is_empty() {
        return Some(cli_reply(
            "error",
            false,
            false,
            2,
            Some("unrecognized_arguments"),
            Some(&extras.join(" ")),
        ));
    }
    Some(cli_reply("ok", keep_stubs, dry_run, 0, None, None))
}

fn is_valid_source_path(name: &str) -> bool {
    if !name.ends_with(".md") || name.bytes().any(|b| b == 0 || b.is_ascii_control()) {
        return false;
    }
    let parts: Vec<&str> = name.split('/').collect();
    if parts
        .iter()
        .any(|p| matches!(*p, "" | "." | ".." | "skills"))
    {
        return false;
    }
    let file = match parts.as_slice() {
        ["workflows", "README.md"] | [.., "SKILL.md"] => return false,
        ["common" | "workflows" | "product-patterns" | "docs", f] | ["platforms", _, f] => *f,
        _ => return false,
    };
    file.strip_suffix(".md")
        .is_some_and(|stem| !stem.is_empty())
}

fn keyflow_id(source_relative: &str, suffix: &str) -> String {
    let lowered = PythonText::lowercase(source_relative);
    let mut out = String::new();
    let mut in_sep = false;
    for ch in lowered.chars() {
        if ch.is_ascii_lowercase() || ch.is_ascii_digit() {
            if in_sep && !out.is_empty() {
                out.push('_');
            }
            out.push(ch);
            in_sep = false;
        } else {
            in_sep = true;
        }
    }
    format!("sys_{out}_{suffix}")
}

fn validate_plan(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "source_paths" => {
            let paths = obj.get("sources")?.as_array()?;
            let mut rejected = Vec::new();
            for item in paths {
                let Some(name) = item.as_str() else {
                    rejected.push("<non-string>".to_string());
                    continue;
                };
                if !is_valid_source_path(name) {
                    rejected.push(name.to_string());
                }
            }
            Some(json!({"valid": rejected.is_empty(), "rejected": rejected}))
        }
        "plan" => plan_guard::SkillBundlePlanGuard::validate(obj),
        "frontmatter_check" => {
            let rel = obj.get("relative_path")?.as_str()?;
            let is_stub = obj.get("is_stub")?.as_bool()?;
            let text = obj.get("text")?.as_str()?;
            let expected_key = keyflow_id(rel, if is_stub { "compat" } else { "skill" });
            let lines = PythonText::splitlines(text);
            let mut issues = Vec::new();
            let mut found_key = None;
            let mut has_stub_marker = false;
            if lines.first().copied() != Some("---") {
                issues.push("missing_frontmatter_open".to_string());
            } else if let Some(end) = lines[1..].iter().position(|&l| l == "---") {
                for &line in &lines[1..=end] {
                    if let Some(v) = line.strip_prefix("keyflow_id:") {
                        found_key = Some(v.trim_matches(PythonText::whitespace).to_string());
                    }
                    if line.trim_matches(PythonText::whitespace) == "moru_skill_bundle_stub: true" {
                        has_stub_marker = true;
                    }
                }
                if found_key.as_deref() != Some(expected_key.as_str()) {
                    issues.push("keyflow_id_mismatch".to_string());
                }
                if is_stub && !has_stub_marker {
                    issues.push("missing_stub_marker".to_string());
                }
                if !is_stub && has_stub_marker {
                    issues.push("unexpected_stub_marker".to_string());
                }
            } else {
                issues.push("missing_frontmatter_close".to_string());
            }
            Some(json!({
                "valid": issues.is_empty(),
                "expected_keyflow_id": expected_key,
                "found_keyflow_id": found_key,
                "has_stub_marker": has_stub_marker,
                "issues": issues,
            }))
        }
        _ => None,
    }
}

fn evaluate_report(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "write_order" => {
            let source = obj.get("source")?.as_str()?;
            let skill = obj.get("skill")?.as_str()?;
            let reference = obj.get("reference")?.as_str()?;
            let has_ref = obj.get("has_reference_text")?.as_bool()?;
            let keep_stub = obj.get("keep_stub")?.as_bool()?;
            let mut ops = Vec::with_capacity(3);
            if has_ref {
                ops.push(json!({"action": "write", "path": reference}));
            }
            ops.push(json!({"action": "write", "path": skill}));
            ops.push(json!({"action": if keep_stub { "write" } else { "unlink" }, "path": source}));
            Some(json!({"operations": ops}))
        }
        "summary" => {
            let migrated = obj.get("migrated")?.as_i64().filter(|&n| n >= 0)?;
            let keep_stubs = obj.get("keep_stubs")?.as_bool()?;
            let mode_text = if keep_stubs {
                "kept temporary stubs"
            } else {
                "removed flat sources"
            };
            Some(json!({
                "migrated": migrated,
                "keep_stubs": keep_stubs,
                "mode_text": mode_text,
                "summary_line": format!("migrated {migrated} flat guidance docs into skill bundles; {mode_text}"),
            }))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "skill_bundle_policy_tests.rs"]
mod tests;
