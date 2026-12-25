//! owner: FigmaLiveSmokePolicy; allowed imports: serde_json, std::path::Path, crate::python_json::Number, crate::text::Text;
//! forbidden imports: filesystem reads/writes, network, subprocesses, environment, or clocks;
//! callers/tests: scripts/figma-handoff/live_smoke.py, figma_live_smoke_policy_tests.rs, test_figma_live_smoke_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_figma_live_smoke tests.test_figma_live_smoke_policy_native tests.test_figma_standalone tests.test_figma_secrets_boundary.

use crate::{python_json::Number, text::Text};
use serde_json::{json, Value};
use std::path::Path;

const MISSING_SVG: &str = "no vector SVG assets exported (asset split broken?)";
const MISSING_LAYOUT: &str = "layout coverage is empty for a non-empty handoff";
const MISSING_URL: &str = "--url or FIGMA_SMOKE_URL is required when a token is available";
const INVALID_INSPECT_ARGS: &str = "invalid internal bundle inspection arguments";

pub(super) struct FigmaLiveSmokePolicy;

impl FigmaLiveSmokePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "figma-smoke-cli-plan" => cli_plan(payload),
            "figma-smoke-coverage-policy" => coverage_policy(payload),
            "figma-smoke-report-policy" => report_policy(payload),
            _ => None,
        }
    }
}

fn optional_str<'a>(obj: &'a serde_json::Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(v) => Some(Some(v.as_str()?)),
    }
}

fn char_tail(text: &str, limit: usize) -> &str {
    let start = text
        .char_indices()
        .rev()
        .nth(limit.saturating_sub(1))
        .map_or(0, |(i, _)| i);
    &text[start..]
}

fn cli_plan(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let url = optional_str(obj, "url")?;
    let env_url = optional_str(obj, "env_url")?;
    let scale = obj.get("scale")?.as_f64().filter(|v| v.is_finite())?;
    let token_env = obj.get("token_env")?.as_str()?;
    let quick = obj.get("quick")?.as_bool()?;
    let has_token = obj.get("has_token")?.as_bool()?;
    let python_executable = optional_str(obj, "python_executable")?;
    let tool_path = optional_str(obj, "tool_path")?;
    let tmp_dir = optional_str(obj, "tmp_dir")?;

    if !has_token {
        return Some(json!({
            "action": "skip",
            "exit_code": 0,
            "stdout_line": format!("SKIP: {token_env} is not set — live smoke needs network + token."),
            "error": Value::Null,
            "command": [],
        }));
    }

    let effective_url = url
        .filter(|s| !s.is_empty())
        .or_else(|| env_url.filter(|s| !s.is_empty()));
    let Some(effective_url) = effective_url else {
        return Some(json!({
            "action": "error",
            "exit_code": 2,
            "stdout_line": Value::Null,
            "error": MISSING_URL,
            "command": [],
        }));
    };

    let py = python_executable.filter(|s| !s.is_empty())?;
    let tool = tool_path.filter(|s| !s.is_empty())?;
    let out = tmp_dir.filter(|s| !s.is_empty())?;
    let scale_str = Number::float(scale);
    let mut command = vec![
        py.to_owned(),
        tool.to_owned(),
        "--url".into(),
        effective_url.to_owned(),
        "--name".into(),
        "smoke".into(),
        "--out".into(),
        out.to_owned(),
        "--scale".into(),
        scale_str,
        "--token-env".into(),
        token_env.to_owned(),
    ];
    if !quick {
        command.push("--export-assets".into());
    }
    Some(json!({
        "action": "run",
        "exit_code": 0,
        "stdout_line": Value::Null,
        "error": Value::Null,
        "command": command,
    }))
}

fn coverage_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let screens = obj.get("screens")?.as_u64()?;
    let layout_total = obj.get("layout_total")?.as_u64()?;
    let quick = obj.get("quick")?.as_bool()?;
    let image_fill_total = obj.get("image_fill_total")?.as_u64()?;
    let image_fill_with_path = obj.get("image_fill_with_path")?.as_u64()?;
    if image_fill_with_path > image_fill_total {
        return None;
    }
    let min_pct = match obj.get("min_pct") {
        None | Some(Value::Null) => 100,
        Some(v) => v.as_u64().filter(|&n| n <= 100)?,
    };
    let svg_count = match obj.get("svg_count") {
        None | Some(Value::Null) => None,
        Some(v) => Some(v.as_u64()?),
    };

    let mut asset_failures = Vec::new();
    if let Some(svg) = svg_count {
        if !quick && svg == 0 {
            asset_failures.push(MISSING_SVG.to_owned());
        }
    }

    let mut layout_failures = Vec::new();
    if screens > 0 && layout_total == 0 {
        layout_failures.push(MISSING_LAYOUT.to_owned());
    }

    let image_fill_pct = if image_fill_total > 0 {
        Some(((image_fill_with_path as u128 * 100) / (image_fill_total as u128)) as u64)
    } else {
        None
    };

    let mut image_fill_failures = Vec::new();
    if !quick {
        if let Some(pct) = image_fill_pct {
            if pct < min_pct {
                image_fill_failures.push(format!(
                    "image-fill recovery {image_fill_with_path}/{image_fill_total} ({pct}%) < {min_pct}%"
                ));
            }
        }
    }

    let mut coverage_failures = layout_failures.clone();
    coverage_failures.extend(image_fill_failures.iter().cloned());

    let mut all_failures = asset_failures.clone();
    all_failures.extend(coverage_failures.iter().cloned());

    Some(json!({
        "ready": all_failures.is_empty(),
        "image_fill_pct": image_fill_pct,
        "asset_failures": asset_failures,
        "layout_failures": layout_failures,
        "image_fill_failures": image_fill_failures,
        "coverage_failures": coverage_failures,
        "all_failures": all_failures,
    }))
}

fn report_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "extractor_tail" => {
            let stdout = obj.get("stdout")?.as_str()?;
            let stderr = obj.get("stderr")?.as_str()?;
            let returncode = obj.get("returncode")?.as_i64()?;
            let failed = returncode != 0;
            let stdout_tail = char_tail(Text::py_strip(stdout), 600);
            let stderr_tail = failed.then(|| char_tail(Text::py_strip(stderr), 800));
            let status_line = failed.then_some("FAIL: tool exited non-zero");
            Some(json!({
                "failed": failed,
                "exit_code": if failed { 1 } else { 0 },
                "stdout_tail": stdout_tail,
                "stderr_tail": stderr_tail,
                "status_line": status_line,
            }))
        }
        "summary_line" => {
            let frame_count = obj.get("frame_count")?.as_u64()?;
            let sample = obj.get("sample")?.as_str()?;
            let svg_count = obj.get("svg_count")?.as_u64()?;
            let png_count = obj.get("png_count")?.as_u64()?;
            Some(json!({
                "line": format!(
                    "frames={frame_count} (for example: {sample}) assets: svg={svg_count} png={png_count}"
                ),
            }))
        }
        "finish_report" => {
            let items = obj.get("failures")?.as_array()?;
            let mut failures = Vec::with_capacity(items.len());
            for item in items {
                failures.push(item.as_str()?);
            }
            if failures.is_empty() {
                return Some(json!({
                    "status": "pass",
                    "exit_code": 0,
                    "failure_count": 0,
                    "lines": ["LIVE SMOKE PASS ✅"],
                }));
            }
            let mut lines = Vec::with_capacity(failures.len() + 1);
            lines.push("LIVE SMOKE FAILURES:".to_owned());
            for failure in &failures {
                lines.push(format!(" - {failure}"));
            }
            Some(json!({
                "status": "fail",
                "exit_code": 1,
                "failure_count": failures.len(),
                "lines": lines,
            }))
        }
        "inspect_existing_args" => {
            let raw_args = obj.get("args")?.as_array()?;
            let mut args = Vec::with_capacity(raw_args.len());
            for item in raw_args {
                args.push(item.as_str()?);
            }
            let valid_shape = args.len() == 3
                && matches!(args[1], "0" | "1")
                && !args[0].contains('\0')
                && Path::new(args[0]).is_absolute();
            if !valid_shape {
                return Some(json!({
                    "valid": false,
                    "exit_code": 2,
                    "error": INVALID_INSPECT_ARGS,
                    "bundle_path": Value::Null,
                    "quick": Value::Null,
                    "scale": Value::Null,
                }));
            }
            let scale = args[2]
                .trim()
                .parse::<f64>()
                .ok()
                .filter(|v| v.is_finite())?;
            Some(json!({
                "valid": true,
                "exit_code": 0,
                "error": Value::Null,
                "bundle_path": args[0],
                "quick": args[1] == "1",
                "scale": scale,
            }))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "figma_live_smoke_policy_tests.rs"]
mod tests;
