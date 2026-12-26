//! owner: Claude standalone quota output; allowed imports: statusline, statusline_output, serde_json;
//! forbidden imports: environment, subprocesses, filesystem;
//! callers/tests: claude_statusline.py, test_claude_statusline_policy_native.py;
//! verification: rustfmt and focused Claude statusline tests.
use super::statusline_output::StatuslineOutput;
use crate::statusline::Renderer;
use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    let windows = fields.get("windows")?.as_array()?;
    if fields.len() != 5 || !(1..=2).contains(&windows.len()) {
        return None;
    }
    let mut limits = Vec::with_capacity(windows.len());
    let mut previous = 0;
    for window in windows {
        let pair = window.as_array()?;
        let minutes = pair.first()?.as_u64()?;
        if pair.len() != 2 || !matches!(minutes, 300 | 10080) || minutes <= previous {
            return None;
        }
        previous = minutes;
        limits.push(json!({"window_minutes": minutes, "used_percentage": pair[1].as_f64()?}));
    }
    let display = json!({
        "model": fields.get("model")?.as_str()?,
        "cwd": fields.get("directory")?.as_str()?,
        "rate_limits": limits,
    });
    let line = Renderer::render(
        &display.to_string(),
        fields.get("home")?.as_str()?,
        fields.get("color")?.as_bool()?,
    )?;
    let mut result = StatuslineOutput::admission(&line);
    result["line"] = Value::String(line);
    Some(result)
}
