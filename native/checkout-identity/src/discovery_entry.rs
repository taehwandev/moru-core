//! Owner: read-only startup metadata for the existing discovery response.
//! Allowed: JSON, paths and shared shell quoting. Forbidden: execution, writes,
//! scope decisions and advisory routing. Called by the private discovery probe.
use crate::next_verification::VerificationSelectors;
use serde_json::{json, Value};
use std::path::Path;

pub(super) fn project(result: &Value, root: &Path, runtime: &str) -> Option<Value> {
    let rules = json!({
        "root": root.to_str()?,
        "agent_instructions": root.join("AGENTS.md").to_str()?,
        "index": root.join("index.md").to_str()?,
        "workflow": root.join("scripts/workflow.py").to_str()?,
        "preflight": root.join("scripts/agent-preflight.py").to_str()?,
        "finish_check": root.join("scripts/agent-finish-check.py").to_str()?,
    });
    let launch = match result.get("selected_project")? {
        Value::Null => Value::Null,
        project => launch(project.get("path")?.as_str()?, root.to_str()?, runtime),
    };
    Some(json!({"moru": rules, "runtime_launch": launch}))
}

fn launch(project: &str, root: &str, runtime: &str) -> Value {
    let mut notes = vec![
        "Repo instruction files choose behavior; runtime launch options choose filesystem scope.",
        "Prefer the selected project as the primary workspace instead of a broad parent folder.",
        "Do not use unrestricted filesystem modes as the default fix for missing workspace roots.",
    ];
    let mut result = json!({
        "primary_workspace": project,
        "moru_root": root,
        "policy": "Start the runtime with the selected target project as the primary workspace. Add Moru Core as an extra workspace only when the task may read, run, or edit shared Moru Core files.",
    });
    if runtime == "codex" {
        let project_arg = VerificationSelectors::sh_quote(project);
        let mut commands = vec![json!({
            "label": "target project only",
            "command": format!("cd {project_arg} && moru codex"),
        })];
        if project != root {
            commands.push(json!({
                "label": "target project plus Moru Core",
                "command": format!(
                    "cd {project_arg} && moru codex -- --add-dir {}",
                    VerificationSelectors::sh_quote(root)
                ),
            }));
        }
        result["commands"] = json!(commands);
        notes.extend([
            "For Codex, pass --add-dir after `--` only for additional directories that must be in the session workspace.",
            "If using moru codex --harness -- exec outside a git repo, add --skip-git-repo-check only after confirming that directory is an intentional workspace router.",
        ]);
        if project == root {
            notes.push("The selected project is Moru Core itself, so an extra --add-dir for the same root is unnecessary.");
        }
    } else {
        notes.push("For non-Codex runtimes, use the runtime's equivalent workspace or project-root launch option when available.");
    }
    result["notes"] = json!(notes);
    result
}

#[cfg(test)]
mod tests {
    use super::launch;

    #[test]
    fn codex_launch_uses_moru_codex_inside_target_repo() {
        let guidance = launch("/tmp/my app", "/opt/moru-core", "codex");
        let commands = guidance["commands"].as_array().unwrap();
        assert_eq!(commands.len(), 2);
        assert_eq!(commands[0]["command"], "cd '/tmp/my app' && moru codex");
        assert_eq!(
            commands[1]["command"],
            "cd '/tmp/my app' && moru codex -- --add-dir /opt/moru-core"
        );
    }
}
