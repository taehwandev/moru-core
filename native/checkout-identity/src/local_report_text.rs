//! owner: Finalized agent entry report text; allowed imports: serde JSON and Python text parity;
//! forbidden imports: filesystem, subprocesses, binding and routing;
//! callers/tests: completion probe; verification: report text fixtures.
use crate::python_text::PythonText;
use serde_json::{json, Value};

pub(super) fn agent_entry(input: &Value) -> Option<Value> {
    let mut lines = vec![
        format!("status: {}", input["status"].as_str()?),
        format!("runtime: {}", input["runtime"].as_str()?),
    ];
    if let Some(selected) = object(input, "selected_project")? {
        lines.push(format!("project: {}", selected["path"].as_str()?));
        append_list(&mut lines, selected, "instruction_files", "")?;
    } else {
        let candidates = array(input, "candidates")?;
        if !candidates.is_empty() {
            lines.push("candidates:".to_owned());
            for candidate in candidates {
                let path = candidate["path"].as_str()?;
                let confidence = candidate["confidence"].as_i64()?;
                lines.push(format!("- {path} ({confidence})"));
            }
        }
    }
    if let Some(guidance) = object(input, "guidance")? {
        lines.push("guidance (navigation only; read before implementation):".to_owned());
        for doc in strings(guidance, "required_docs")? {
            lines.push(format!("- {doc}"));
        }
        let missing = strings(guidance, "missing")?;
        if !missing.is_empty() {
            let repr = missing
                .into_iter()
                .map(PythonText::repr)
                .collect::<Vec<_>>();
            lines.push(format!("missing guidance: [{}]", repr.join(", ")));
        }
    }
    append_list(&mut lines, input, "next_steps", "")?;
    append_fields(&mut lines, input, &["workflow_command"], "")?;
    if let Some(launch) = object(input, "runtime_launch")? {
        append_launch(&mut lines, launch)?;
    }
    if let Some(scope) = object(input, "workspace_scope")? {
        append_scope(&mut lines, scope)?;
    }
    Some(json!({"text": lines.join("\n")}))
}

fn append_launch(lines: &mut Vec<String>, launch: &Value) -> Option<()> {
    lines.push("runtime_launch:".to_owned());
    append_fields(lines, launch, &["primary_workspace"], "  ")?;
    let commands = array(launch, "commands")?;
    if !commands.is_empty() {
        lines.push("  commands:".to_owned());
        for command in commands {
            if !command.is_object() {
                return None;
            }
            if let Some(text) = nonempty(command, "command")? {
                let line = match nonempty(command, "label")? {
                    Some(label) => format!("  - {label}: {text}"),
                    None => format!("  - {text}"),
                };
                lines.push(line);
            }
        }
    }
    append_list(lines, launch, "notes", "  ")
}

fn append_scope(lines: &mut Vec<String>, scope: &Value) -> Option<()> {
    lines.push("workspace_scope:".to_owned());
    append_fields(
        lines,
        scope,
        &[
            "scope_mode",
            "workspace_group",
            "primary_repo",
            "primary_role",
        ],
        "  ",
    )?;
    append_list(lines, scope, "primary_candidates", "  ")?;
    if let Some(checkpoint) = object(scope, "scope_checkpoint")? {
        let fields = strings(checkpoint, "fields")?;
        if !fields.is_empty() {
            lines.push(format!("  checkpoint_fields: {}", fields.join(", ")));
        }
    }
    Some(())
}

fn append_list(lines: &mut Vec<String>, value: &Value, key: &str, indent: &str) -> Option<()> {
    let items = strings(value, key)?;
    if !items.is_empty() {
        lines.push(format!("{indent}{key}:"));
        lines.extend(items.into_iter().map(|item| format!("{indent}- {item}")));
    }
    Some(())
}

fn append_fields(
    lines: &mut Vec<String>,
    value: &Value,
    fields: &[&str],
    indent: &str,
) -> Option<()> {
    for key in fields {
        if let Some(text) = nonempty(value, key)? {
            lines.push(format!("{indent}{key}: {text}"));
        }
    }
    Some(())
}

fn nonempty<'a>(value: &'a Value, key: &str) -> Option<Option<&'a str>> {
    match value.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(value) => Some(Some(value.as_str()?).filter(|text| !text.is_empty())),
    }
}

fn object<'a>(value: &'a Value, key: &str) -> Option<Option<&'a Value>> {
    match value.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(value) if value.is_object() => Some(Some(value)),
        _ => None,
    }
}

fn array<'a>(value: &'a Value, key: &str) -> Option<&'a [Value]> {
    match value.get(key) {
        None => Some(&[]),
        Some(value) => Some(value.as_array()?),
    }
}

fn strings<'a>(value: &'a Value, key: &str) -> Option<Vec<&'a str>> {
    array(value, key)?.iter().map(Value::as_str).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn entry_uses_finalized_sections_and_python_missing_repr() {
        let input = json!({
            "status": "selected", "runtime": "codex",
            "selected_project": {"path": "/A", "instruction_files": ["/A/AGENTS.md"]},
            "guidance": {"required_docs": ["guide"], "missing": ["can't"]},
            "next_steps": ["read"], "workflow_command": "route",
            "runtime_launch": {
                "primary_workspace": "/A",
                "commands": [{"label": "open", "command": "codex"}, {"command": "other"}],
                "notes": ["note"]
            },
            "workspace_scope": {"scope_mode": "single_repo", "primary_candidates": ["/A"],
                                "scope_checkpoint": {"fields": ["x", "y"]}}
        });
        assert_eq!(
            agent_entry(&input).unwrap()["text"],
            concat!(
                "status: selected\nruntime: codex\nproject: /A\ninstruction_files:\n- /A/AGENTS.md\n",
                "guidance (navigation only; read before implementation):\n- guide\n",
                "missing guidance: [\"can't\"]\nnext_steps:\n- read\nworkflow_command: route\n",
                "runtime_launch:\n  primary_workspace: /A\n  commands:\n  - open: codex\n  - other\n",
                "  notes:\n  - note\nworkspace_scope:\n  scope_mode: single_repo\n",
                "  primary_candidates:\n  - /A\n  checkpoint_fields: x, y"
            )
        );
        let ambiguous = json!({"status": "ambiguous", "runtime": "generic",
                               "candidates": [{"path": "/B", "confidence": 20}]});
        assert_eq!(
            agent_entry(&ambiguous).unwrap()["text"],
            "status: ambiguous\nruntime: generic\ncandidates:\n- /B (20)"
        );
    }
}
