//! owner: FigmaHandoffPolicy; allowed imports: serde_json, std::path, figma_api_guard_policy;
//! forbidden imports: filesystem reads/writes, network, subprocesses, environment, or clocks;
//! callers/tests: scripts/figma-handoff/figma_cli_arguments.py, figma_api.py, figma_bundle_output.py, figma_handoff_policy_tests.rs, test_figma_handoff_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_figma_cli tests.test_figma_api tests.test_figma_secrets_boundary tests.test_figma_handoff_policy_native.

use serde_json::{json, Map, Value};
use std::path::Path;

#[path = "figma_api_guard_policy.rs"]
mod api_guard;

pub(super) struct FigmaHandoffPolicy;

impl FigmaHandoffPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "figma-cli-validate-args" => validate_cli_args(payload),
            "figma-api-url-guard" => api_guard::FigmaApiGuardPolicy::url_guard(payload),
            "figma-api-download-guard" => api_guard::FigmaApiGuardPolicy::download_guard(payload),
            "figma-bundle-output-policy" => bundle_output_policy(payload),
            _ => None,
        }
    }
}

fn validate_cli_args(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let scale = obj.get("scale")?.as_f64()?;
    let timeout = obj.get("timeout")?.as_i64()?;
    let depth = obj.get("max_flow_depth")?.as_i64()?;
    let max_assets = match obj.get("max_assets") {
        None | Some(Value::Null) => None,
        Some(v) => Some(v.as_i64()?),
    };
    let fmt = obj.get("format")?.as_str()?;
    let token_env = obj.get("token_env")?.as_str()?;
    let dry_run = obj.get("dry_run")?.as_bool()?;
    let has_token = obj.get("has_token")?.as_bool()?;
    let mode = if dry_run { "dry_run" } else { "extract" };
    let fail = |msg: String| {
        Some(json!({"valid": false, "error": msg, "exit_code": 2, "execution_mode": mode}))
    };

    if !scale.is_finite() || !(0.01..=4.0).contains(&scale) {
        return fail("--scale must be between 0.01 and 4.0.".into());
    }
    if timeout <= 0 {
        return fail("--timeout must be greater than zero.".into());
    }
    if depth < 0 {
        return fail("--max-flow-depth must not be negative.".into());
    }
    if matches!(max_assets, Some(n) if n < 0) {
        return fail("--max-assets must not be negative.".into());
    }
    if !matches!(fmt, "png" | "jpg" | "svg" | "pdf") {
        return fail("Unsupported rendered asset format.".into());
    }
    if token_env.is_empty()
        || token_env
            .chars()
            .any(|c| c == '=' || c.is_whitespace() || c.is_control())
    {
        return fail("--token-env must name an environment variable.".into());
    }
    if !dry_run && !has_token {
        return fail(format!("Set {token_env} before running this command."));
    }
    Some(json!({"valid": true, "error": Value::Null, "exit_code": 0, "execution_mode": mode}))
}

fn bundle_output_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "portable_paths" => {
            let root = Path::new(obj.get("bundle_root")?.as_str()?);
            let entries = obj.get("entries")?.as_array()?;
            let mut paths = Map::new();
            for item in entries {
                let [id, raw] = item.as_array()?.as_slice() else {
                    return None;
                };
                let (node_id, raw_path) = (id.as_str()?, raw.as_str()?);
                let Ok(rel) = Path::new(raw_path).strip_prefix(root) else {
                    return Some(json!({
                        "valid": false,
                        "paths": {},
                        "error": format!("Generated file escaped the bundle root for node {node_id}."),
                    }));
                };
                let parts = rel
                    .components()
                    .map(|c| c.as_os_str().to_str())
                    .collect::<Option<Vec<_>>>()?;
                paths.insert(
                    node_id.into(),
                    json!(if parts.is_empty() {
                        ".".to_owned()
                    } else {
                        parts.join("/")
                    }),
                );
            }
            Some(json!({"valid": true, "paths": Value::Object(paths), "error": Value::Null}))
        }
        "report_lines" => {
            let root = obj.get("root")?.as_str()?;
            let image_count = obj.get("image_count")?.as_u64()?;
            let asset_count = obj.get("asset_count")?.as_u64()?;
            let warning_count = obj.get("warning_count")?.as_u64()?;
            let problem_count = obj.get("problem_count")?.as_u64()?;
            let mut stderr = Vec::new();
            if problem_count > 0 {
                stderr.push(format!(
                    "WARNING: design-summary.json failed {problem_count} schema check(s)."
                ));
            }
            let summary_dir = Path::new(root).join("summary");
            let mut stdout = vec![
                format!("Created Figma handoff bundle: {root}"),
                format!("- {}", summary_dir.join("design-handoff.md").display()),
                format!("- {}", summary_dir.join("design-summary.json").display()),
            ];
            if image_count > 0 {
                stdout.push(format!(
                    "- {} ({image_count} rendered frame files)",
                    Path::new(root).join("frames").display()
                ));
            }
            if asset_count > 0 {
                stdout.push(format!(
                    "- {} ({asset_count} rendered asset files)",
                    Path::new(root).join("assets").display()
                ));
            }
            if warning_count > 0 {
                stdout.push(format!("Warnings: {warning_count}. See design-handoff.md."));
            }
            Some(json!({"stderr_lines": stderr, "stdout_lines": stdout}))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "figma_handoff_policy_tests.rs"]
mod tests;
