//! owner: agent-entry target-scope selection, entry manifest projection, and runtime launch assembly.
//! allowed imports: crate::discovery_candidates, crate::next_verification, crate::python_text, crate::statusline, serde_json, std::path.
//! forbidden imports: filesystem, registry reads, clocks, environment, shells, process execution, state writes.
//! callers/tests: completion_process (--completion-probe), scripts/agent_project_discovery.py, scripts/agent_workspace_scope.py, agent_entry_assembly_tests.rs.
//! verification: rustfmt --check, agent_entry_assembly_tests.rs (build-deferred), and tests/test_agent_entry_native.py.

use crate::{
    discovery_candidates::Candidates, next_verification::VerificationSelectors,
    python_text::PythonText, statusline::Renderer,
};
use serde_json::{json, Map, Value};
use std::path::Path;

const MAX_GROUPS: usize = 128;

pub(super) struct AgentEntryAssembly;

impl AgentEntryAssembly {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "agent-entry-target-scope" => target_scope(payload),
            "agent-entry-runtime-launch" => runtime_launch_probe(payload),
            "agent-entry-manifest-assemble" => assemble_manifest(payload),
            _ => None,
        }
    }
}

fn target_scope(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let groups = obj.get("groups")?.as_array()?;
    if obj.len() != 3 || groups.len() > MAX_GROUPS {
        return None;
    }
    let request_lc = obj.get("request_lc")?.as_str()?;
    let selected_path = optional_str(obj.get("selected_path")?)?;
    let selector = Renderer::strip(request_lc);
    let mut matched = (None, "");
    for (index, group_val) in groups.iter().enumerate() {
        if let Some(reason) = match_group(group_val, request_lc, selector, selected_path)? {
            matched = (Some(index), reason);
            break;
        }
    }
    Some(json!({
        "group_index": matched.0,
        "matched_by": matched.1,
        "available_modes": [
            "single_repo", "primary_led_secondary_read", "primary_led_secondary_write", "multi_session",
        ],
        "scope_checkpoint": {
            "required_before_secondary_write": true,
            "required_when": [
                "a secondary repo becomes the source of truth for the requested behavior",
                "the agent needs to write outside the selected primary repo",
                "verification must cross repo boundaries",
                "a single session would need additional workspace roots",
            ],
            "fields": [
                "starting_primary", "new_source_of_truth", "secondary_repo",
                "mode", "write_scope", "verification", "session_model",
            ],
        },
    }))
}

fn match_group(
    group_val: &Value,
    request_lc: &str,
    selector: &str,
    selected_path: Option<&str>,
) -> Option<Option<&'static str>> {
    let group = group_val.as_object()?;
    if group.len() != 2 {
        return None;
    }
    for alias in string_slice(group.get("group_aliases")?)? {
        if Candidates::matches(alias, request_lc, true)? {
            return Some(Some("group_alias"));
        }
    }
    let members = group.get("members")?.as_array()?;
    let mut resolved_paths = Vec::with_capacity(members.len());
    let mut member_hit = false;
    for member_val in members {
        let member = member_val.as_object()?;
        if member.len() != 2 {
            return None;
        }
        let aliases = string_slice(member.get("aliases")?)?;
        let resolved = optional_str(member.get("resolved_path")?)?;
        if !member_hit {
            for alias in aliases {
                let allow_generic = PythonText::lowercase(Renderer::strip(alias)) == selector;
                if Candidates::matches(alias, request_lc, allow_generic)? {
                    member_hit = true;
                    break;
                }
            }
        }
        resolved_paths.push(resolved);
    }
    if member_hit {
        return Some(Some("member_alias"));
    }
    if selected_path.is_some_and(|sel| resolved_paths.contains(&Some(sel))) {
        return Some(Some("selected_member"));
    }
    Some(None)
}

fn runtime_launch_probe(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    if obj.len() != 3 {
        return None;
    }
    let project = obj.get("project_path")?.as_str()?;
    let root = obj.get("moru_root")?.as_str()?;
    let runtime = obj.get("runtime")?.as_str()?;
    if project.is_empty() || root.is_empty() || runtime.is_empty() {
        return None;
    }
    Some(json!({"runtime_launch": build_runtime_launch(project, root, runtime)}))
}

fn assemble_manifest(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let discovery = obj.get("discovery")?.as_object()?;
    let routed = obj.get("routed")?.as_object()?;
    if obj.len() != 10 || discovery.len() != 3 || routed.len() != 2 {
        return None;
    }
    let status = discovery.get("status")?.as_str()?;
    let selected_val = discovery.get("selected_project")?;
    let candidates = discovery.get("candidates")?.as_array()?;
    let selected_path = match (status, selected_val) {
        ("selected", Value::Object(sel)) => {
            let path = sel.get("path")?.as_str()?;
            (!path.is_empty()).then_some(path)?
        }
        ("ambiguous" | "not_found", Value::Null) => "",
        _ => return None,
    };
    let runtime = obj.get("runtime")?.as_str()?;
    let cwd = obj.get("cwd")?.as_str()?;
    let command = obj.get("command")?.as_str()?;
    let moru_root = obj.get("moru_root")?.as_str()?;
    let launcher_path = obj.get("launcher_path")?.as_str()?;
    if runtime.is_empty() || moru_root.is_empty() || launcher_path.is_empty() {
        return None;
    }
    let required_docs = string_slice(routed.get("required_docs")?)?;
    let missing = string_slice(routed.get("missing")?)?;
    let workspace_scope = optional_object(obj.get("workspace_scope")?)?;
    let root = Path::new(moru_root);
    let moru = match optional_object(obj.get("precomputed_moru")?)? {
        Some(existing) => Value::Object(existing.clone()),
        None => json!({
            "root": moru_root,
            "agent_instructions": root.join("AGENTS.md").to_str()?,
            "index": root.join("index.md").to_str()?,
            "workflow": root.join("scripts/workflow.py").to_str()?,
            "preflight": root.join("scripts/agent-preflight.py").to_str()?,
            "finish_check": root.join("scripts/agent-finish-check.py").to_str()?,
        }),
    };
    let precomputed_launch = optional_object(obj.get("precomputed_launch")?)?;
    if selected_path.is_empty() && precomputed_launch.is_some() {
        return None;
    }
    let mut manifest = json!({
        "status": status, "selected_project": selected_val, "candidates": candidates,
        "runtime": runtime, "cwd": cwd, "moru": moru, "next_steps": [],
        "guidance": {
            "advisory": true, "required_docs": required_docs,
            "missing": missing, "authority": "navigation_only",
        },
    });
    let map = manifest.as_object_mut()?;
    let exit_code = if !selected_path.is_empty() {
        if let Some(scope) = workspace_scope.filter(|m| !m.is_empty()) {
            map.insert("workspace_scope".to_owned(), Value::Object(scope.clone()));
        }
        let launch = precomputed_launch.map_or_else(
            || build_runtime_launch(selected_path, moru_root, runtime),
            |existing| Value::Object(existing.clone()),
        );
        map.insert("runtime_launch".to_owned(), launch);
        map.insert("next_steps".to_owned(), json!([
            "Open the selected project's runtime instruction files before project work.",
            "Treat the selected project as primary; stop for a workspace scope checkpoint before writing to a secondary repo.",
            "When starting a new runtime session, use the launch guidance so the selected project is the primary workspace.",
            "Run Moru Core workflow routing with the current request before editing.",
            "Run preflight before edits and finish check before final report, commit, release, or handoff.",
        ]));
        map.insert(
            "workflow_command".to_owned(),
            json!(format!(
                "python3 {} route {command} --request \"<USER_REQUEST>\"",
                root.join("scripts/workflow.py").to_str()?
            )),
        );
        0
    } else if status == "ambiguous" {
        if let Some(scope) = workspace_scope.filter(|m| !m.is_empty()) {
            map.insert("workspace_scope".to_owned(), Value::Object(scope.clone()));
        }
        map.insert("next_steps".to_owned(), json!([
            "Ask the user to choose one candidate before reading project docs or editing.",
            "If this is a workspace group request, choose the primary repo or declare a multi-session plan before edits.",
            "Optionally add a stable alias to ~/.moru/projects.json.",
        ]));
        2
    } else {
        map.insert("next_steps".to_owned(), json!([
            "A request that creates a new project in the current or a named empty directory needs no discovered target; read the guidance above before implementing.",
            format!(
                "Then start tracked work: {launcher_path} start --project <ABS_DIR> --rules {moru_root} \
--command build --request \"<REQUEST>\" --intent <SAFE_SLUG> --target-summary \"<SUMMARY>\" \
(build creates or changes code; feature, bugfix, refactor, review, docs and test also exist)."
            ),
            "Otherwise ask the user for the target project path before project work.",
            "Optionally register known projects in ~/.moru/projects.json.",
        ]));
        3
    };
    Some(json!({"manifest": manifest, "exit_code": exit_code}))
}

fn build_runtime_launch(project: &str, root: &str, runtime: &str) -> Value {
    let mut notes = vec![
        "Repo instruction files choose behavior; runtime launch options choose filesystem scope.",
        "Prefer the selected project as the primary workspace instead of a broad parent folder.",
        "Do not use unrestricted filesystem modes as the default fix for missing workspace roots.",
    ];
    let mut result = json!({
        "primary_workspace": project, "moru_root": root,
        "policy": "Start the runtime with the selected target project as the primary workspace. Add Moru Core as an extra workspace only when the task may read, run, or edit shared Moru Core files.",
    });
    if runtime == "codex" {
        let project_q = VerificationSelectors::sh_quote(project);
        let mut commands = vec![json!({
            "label": "target project only",
            "command": format!("cd {project_q} && moru codex"),
        })];
        if project != root {
            commands.push(json!({
                "label": "target project plus Moru Core",
                "command": format!("cd {project_q} && moru codex -- --add-dir {}", VerificationSelectors::sh_quote(root)),
            }));
        }
        result["commands"] = Value::Array(commands);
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

fn string_slice(value: &Value) -> Option<Vec<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn optional_str(value: &Value) -> Option<Option<&str>> {
    match value {
        Value::Null => Some(None),
        Value::String(text) => Some(Some(text.as_str())),
        _ => None,
    }
}

fn optional_object(value: &Value) -> Option<Option<&Map<String, Value>>> {
    match value {
        Value::Null => Some(None),
        Value::Object(map) => Some(Some(map)),
        _ => None,
    }
}

#[cfg(test)]
#[path = "agent_entry_assembly_tests.rs"]
mod tests;
