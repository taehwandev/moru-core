//! owner: setup-agent-hooks result lines; allowed imports: serde_json and std.
//! forbidden imports: files, processes, environment and configuration writers.
//! callers/tests: completion_process, setup_config_files, test_setup_hooks_policy_native.
//! verification: rustfmt and focused setup report contract tests.

use serde_json::{json, Value};

fn marker(status: &str) -> &'static str {
    match status {
        s if s.starts_with("ok") => "OK",
        "installed" => "INSTALLED",
        "removed" => "REMOVED",
        "would_remove" => "WOULD REMOVE",
        "would_update" => "WOULD UPDATE",
        _ => "MISSING",
    }
}

pub(super) fn render(payload: &Value) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    if payload.as_object()?.len() != 2 || rows.len() > 2048 {
        return None;
    }
    let prefix = if payload.get("dry_run")?.as_bool()? {
        "[dry-run] "
    } else {
        ""
    };
    let mut lines = Vec::with_capacity(rows.len());
    for row in rows {
        if row.as_object()?.len() != 4 {
            return None;
        }
        let tool = row.get("tool")?.as_str()?;
        let hook = row.get("hook")?.as_str()?;
        let status = row.get("status")?.as_str()?;
        let path = row.get("path")?.as_str()?;
        lines.push(format!(
            "{prefix}{} {tool} / {hook}: {status} ({path})",
            marker(status)
        ));
    }
    Some(json!({"lines": lines}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn renders_in_order_or_declines_the_whole_batch() {
        let mut input = json!({"dry_run":true,"rows":[
            {"tool":"a","hook":"x","status":"ok unchanged","path":"한"},
            {"tool":"b","hook":"y","status":"conflict","path":"p"}
        ]});
        assert_eq!(
            render(&input),
            Some(json!({"lines":[
                "[dry-run] OK a / x: ok unchanged (한)",
                "[dry-run] MISSING b / y: conflict (p)"
            ]}))
        );
        input["rows"][1]["status"] = json!(false);
        assert_eq!(render(&input), None);
    }
}
