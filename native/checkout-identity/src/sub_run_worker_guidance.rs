//! owner: sub-run worker guidance selection; allowed imports: serde_json;
//! forbidden imports: filesystem, network, environment, subprocesses;
//! callers/tests: agent_sub_run_preflight.py, test_agent_sub_run_preflight.py;
//! verification: rustfmt and sub-run preflight tests.
use serde_json::{json, Value};

pub(super) fn select(payload: &Value) -> Option<Value> {
    let effect = payload.get("effect")?.as_str()?;
    let cleanup = payload.get("cleanup")?.as_bool()?;
    let separate = payload.get("separate")?.as_bool()?;
    let discard = if payload.get("bound_worktrees")?.as_bool()? {
        "worktrees"
    } else if payload.get("discard")?.as_bool()? {
        "paths"
    } else if cleanup && effect == "destructive" {
        "cleanup"
    } else {
        "none"
    };
    Some(json!({
        "closeout": if effect == "read" { "read" } else { "standard" },
        "commit": if !cleanup && matches!(effect, "git_write" | "external_write") { "stage" } else { "none" },
        "delivery": match effect {
            "git_write" if separate => "local",
            "external_write" => "publish",
            _ => "none",
        },
        "discard": discard,
    }))
}
