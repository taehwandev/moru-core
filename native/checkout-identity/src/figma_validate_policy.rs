//! owner: FigmaValidatePolicy; allowed imports: serde_json;
//! forbidden imports: filesystem reads/writes, network, subprocesses, environment, or clocks;
//! callers/tests: scripts/figma-handoff/figma_validate.py, figma_validation_report.py, figma_validate_policy_tests.rs, test_figma_validate_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_figma_validate tests.test_figma_validate_policy_native tests.test_figma_fidelity_harness tests.test_figma_secrets_boundary.

use serde_json::{json, Value};

const USAGE_LINE: &str = "usage: python3 figma_validate.py <design-summary.json>\n";

pub(super) struct FigmaValidatePolicy;

impl FigmaValidatePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "figma-validate-cli-policy" => cli_policy(payload),
            "figma-validate-classify-problems" => classify_problems(payload),
            "figma-validate-coverage-metrics" => coverage_metrics(payload),
            _ => None,
        }
    }
}

fn cli_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "parse_args" => {
            let items = obj.get("argv")?.as_array()?;
            let mut argv = Vec::with_capacity(items.len());
            for item in items {
                argv.push(item.as_str()?);
            }
            if argv.len() != 2 {
                return Some(json!({
                    "valid": false,
                    "exit_code": 2,
                    "stderr": USAGE_LINE,
                    "summary_path": Value::Null,
                }));
            }
            Some(json!({
                "valid": true,
                "exit_code": 0,
                "stderr": "",
                "summary_path": argv[1],
            }))
        }
        "read_error" => {
            let error = obj.get("error")?.as_str()?;
            Some(json!({
                "exit_code": 2,
                "stderr": format!("ERROR: cannot read summary: {error}\n"),
            }))
        }
        "cli_receipt_guard" => {
            let receipt = obj.get("receipt")?;
            let valid_code = receipt.as_object().filter(|m| m.len() == 3).and_then(|m| {
                let code = m.get("code")?.as_i64().filter(|&c| (0..=2).contains(&c))?;
                let _ = m.get("stdout")?.as_str()?;
                let _ = m.get("stderr")?.as_str()?;
                Some(code)
            });
            Some(json!({
                "valid": valid_code.is_some(),
                "exit_code": valid_code,
            }))
        }
        "loaded_receipt_guard" => {
            let receipt = obj.get("receipt")?;
            let valid_code = receipt.as_object().filter(|m| m.len() == 2).and_then(|m| {
                let code = m.get("code")?.as_i64().filter(|&c| (0..=1).contains(&c))?;
                let _ = m.get("report")?.as_str()?;
                Some(code)
            });
            Some(json!({
                "valid": valid_code.is_some(),
                "exit_code": valid_code,
            }))
        }
        "report_envelope_guard" => {
            let candidate = obj
                .get("rows")
                .and_then(Value::as_array)
                .filter(|rows| rows.len() == 1)
                .and_then(|rows| rows[0].as_str());
            let valid = matches!(
                candidate,
                Some(report)
                    if report.starts_with("# Figma Handoff Validation Report\n\n## ")
                        && report.contains("\n\n## Fidelity Coverage\n")
                        && report.ends_with('\n')
            );
            Some(json!({"valid": valid}))
        }
        _ => None,
    }
}

fn problem_bucket(problem: &str) -> &'static str {
    if problem.starts_with("implementationInventory")
        || problem.contains(" includes excluded ")
        || problem.contains(".effectiveVisible")
        || problem.contains(".visibilityReasons")
        || problem.contains(".visible ")
        || problem.contains(".instanceNodeIds")
    {
        return "visibility";
    }
    if problem == "summary is not an object"
        || problem.starts_with("schemaVersion ")
        || problem.starts_with("missing top-level key: ")
        || ((problem.ends_with(" is not a list") || problem.ends_with(" is not an object"))
            && !problem.contains('[')
            && !problem.contains('.'))
    {
        return "root";
    }
    if problem.starts_with("meta.") || problem.starts_with("designTokens.") {
        return "metadata";
    }
    if problem.starts_with("layoutNodes[")
        || problem.starts_with("screens[")
        || problem.starts_with("colors[")
        || problem.starts_with("gradients[")
        || problem.starts_with("textStyles[")
    {
        return "layout";
    }
    if problem.starts_with("components[")
        || problem.starts_with("componentBlueprints[")
        || problem.starts_with("assetCandidates[")
        || problem.starts_with("assetInventory[")
    {
        return "components_assets";
    }
    "other"
}

fn classify_problems(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let items = obj.get("problems")?.as_array()?;
    let mut problems = Vec::with_capacity(items.len());
    for item in items {
        problems.push(item.as_str()?);
    }

    let (mut root, mut metadata, mut visibility, mut layout, mut components_assets, mut other) =
        (0u64, 0u64, 0u64, 0u64, 0u64, 0u64);
    let mut bullet_lines = Vec::with_capacity(problems.len());
    for &problem in &problems {
        match problem_bucket(problem) {
            "root" => root += 1,
            "metadata" => metadata += 1,
            "visibility" => visibility += 1,
            "layout" => layout += 1,
            "components_assets" => components_assets += 1,
            _ => other += 1,
        }
        bullet_lines.push(format!("- {problem}"));
    }

    let count = problems.len();
    let valid = count == 0;
    let section_header = if valid {
        "## ✅ No Schema Violations".to_owned()
    } else {
        format!("## ❌ Schema Violations ({count})")
    };

    Some(json!({
        "valid": valid,
        "exit_code": if valid { 0 } else { 1 },
        "problem_count": count,
        "has_visibility_violation": visibility > 0,
        "counts": {
            "root": root,
            "metadata": metadata,
            "visibility": visibility,
            "layout": layout,
            "components_assets": components_assets,
            "other": other,
        },
        "section_header": section_header,
        "bullet_lines": bullet_lines,
    }))
}

fn coverage_metrics(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let screens = obj.get("screens")?.as_u64()?;
    let layout_total = obj.get("layout_total")?.as_u64()?;
    let image_fill_with_path = obj.get("image_fill_with_path")?.as_u64()?;
    let image_fill_total = obj.get("image_fill_total")?.as_u64()?;
    let assets_with_path = obj.get("assets_with_path")?.as_u64()?;
    let assets_total = obj.get("assets_total")?.as_u64()?;
    let variables_available = obj.get("variables_metadata_available")?.as_bool()?;
    let warnings_other = obj.get("warnings_other")?.as_i64()?;

    let image_percent = if image_fill_total > 0 {
        ((image_fill_with_path as u128 * 100) / (image_fill_total as u128)) as u64
    } else {
        100
    };
    let asset_percent = if assets_total > 0 {
        ((assets_with_path as u128 * 100) / (assets_total as u128)) as u64
    } else {
        0
    };

    Some(json!({
        "image_percent": image_percent,
        "asset_percent": asset_percent,
        "variables_status": if variables_available { "available" } else { "unavailable" },
        "has_overlapping_warnings": warnings_other < 0,
        "has_empty_layout_for_screens": screens > 0 && layout_total == 0,
    }))
}

#[cfg(test)]
#[path = "figma_validate_policy_tests.rs"]
mod tests;
