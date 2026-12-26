//! owner: AGY standalone model and location output; allowed imports: statusline, statusline_output, serde_json;
//! forbidden imports: filesystem, subprocesses, environment;
//! callers/tests: agy_statusline.py, test_agy_statusline_policy_native.py;
//! verification: rustfmt and focused AGY statusline tests.
use super::statusline_output::StatuslineOutput;
use crate::statusline::Renderer;
use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 7 {
        return None;
    }
    let display = fields.get("display_name")?.as_str()?;
    let id = fields.get("id")?.as_str()?;
    let project = fields.get("project_dir")?.as_str()?;
    let current = fields.get("current_dir")?.as_str()?;
    let cwd = fields.get("cwd")?.as_str()?;
    let color = fields.get("color")?.as_bool()?;
    let home = fields.get("home")?.as_str()?;
    let text = json!({
        "model": {"display_name": display, "id": id},
        "workspace": {"project_dir": project, "current_dir": current},
        "cwd": cwd,
    });
    let line = Renderer::render(&text.to_string(), home, color)?;
    let mut result = StatuslineOutput::admission(&line);
    result["line"] = Value::String(line);
    Some(result)
}
