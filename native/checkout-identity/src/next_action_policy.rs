//! owner: agent_next_action porcelain path parsing, next-step classification, no-active-run advice assembly, and markdown rendering.
//! allowed imports: serde_json and std::collections::BTreeSet.
//! forbidden imports: filesystem, git execution, environment reads, credentials, clocks, and writes.
//! callers/tests: completion_process, agent_next_action, next_action_policy_tests, and test_agent_next_action_policy_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Value};
use std::collections::BTreeSet;

const MAX_PORCELAIN_BYTES: usize = 524_288;
const MAX_ITEMS: usize = 4_096;

pub(super) struct NextActionPolicy;

impl NextActionPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "next-action-porcelain-paths" => Self::porcelain_paths(payload),
            "next-action-no-active" => Self::no_active(payload),
            "next-action-step-decision" => Self::step_decision(payload),
            "next-action-render-markdown" => Self::render_markdown(payload),
            _ => None,
        }
    }

    fn porcelain_paths(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 1)?;
        let output = obj.get("output")?.as_str()?;
        if output.len() > MAX_PORCELAIN_BYTES {
            return None;
        }
        let mut paths = BTreeSet::new();
        for raw_line in output.lines() {
            if raw_line.chars().count() < 4 || !raw_line.is_char_boundary(3) {
                continue;
            }
            let mut candidate = raw_line[3..].trim();
            if let Some((_, dest)) = candidate.split_once(" -> ") {
                candidate = dest.trim();
            }
            let candidate = candidate.trim_matches('"');
            if !candidate.is_empty() && !candidate.starts_with(".moru/") {
                paths.insert(candidate.to_owned());
            }
        }
        Some(json!({"paths": paths.into_iter().collect::<Vec<_>>()}))
    }

    fn no_active(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 3)?;
        let launcher = obj.get("launcher")?.as_str()?;
        let project = obj.get("project")?.as_str()?;
        let rules_root = obj.get("rules_root")?.as_str()?;
        let cmd = format!(
            "{} start --project {} --rules {} --command <route> --request \"<USER_REQUEST>\" --intent <safe_slug> --target-summary \"<bounded target>\"",
            shlex_quote(launcher),
            shlex_quote(project),
            shlex_quote(rules_root),
        );
        Some(json!({
            "status": "no_active_run",
            "project": project,
            "next_step": "start",
            "copyable_command": cmd,
        }))
    }

    fn step_decision(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 6)?;
        let remaining = str_vec(obj.get("remaining")?)?;
        let verify_cmd = opt_str(obj.get("verify_cmd")?)?;
        let launcher = obj.get("launcher")?.as_str()?;
        let project = obj.get("project")?.as_str()?;
        let evidence = obj.get("evidence")?.as_str()?;
        let review_flags = str_vec(obj.get("review_flags")?)?;
        let finish_cmd = || {
            format!(
                "{} finish --project {} --evidence {}",
                shlex_quote(launcher),
                shlex_quote(project),
                shlex_quote(evidence),
            )
        };

        if remaining.is_empty() {
            return Some(json!({
                "next_step": "finish",
                "target_gates": [],
                "copyable_command": finish_cmd(),
            }));
        }
        if let Some(idx) = remaining.iter().position(|&g| g == "review hook") {
            let pre_review: Vec<&str> = remaining[..idx]
                .iter()
                .copied()
                .filter(|&g| !matches!(g, "review hook" | "commit readiness"))
                .collect();
            let other_pre: Vec<&str> = pre_review
                .iter()
                .copied()
                .filter(|&g| !(verify_cmd.is_some() && g == "tests"))
                .collect();
            if let Some(cmd) = verify_cmd {
                if pre_review.contains(&"tests") && other_pre.is_empty() {
                    return Some(json!({
                        "next_step": "verify",
                        "target_gates": [],
                        "copyable_command": cmd,
                    }));
                }
            }
            if !other_pre.is_empty() {
                return Some(json!({
                    "next_step": "record_pre_review_gates",
                    "target_gates": other_pre,
                    "copyable_command": Value::Null,
                }));
            }
            let flag_str = review_flags
                .iter()
                .map(|f| format!("{f} \"<observed evidence>\""))
                .collect::<Vec<_>>()
                .join(" ");
            let cmd = format!(
                "{} review --project {} --evidence {} --review-outcome <pass|findings> {}",
                shlex_quote(launcher),
                shlex_quote(project),
                shlex_quote(evidence),
                flag_str,
            );
            return Some(json!({
                "next_step": "review",
                "target_gates": [],
                "copyable_command": cmd,
            }));
        }

        let manual: Vec<&str> = remaining
            .iter()
            .copied()
            .filter(|&g| !matches!(g, "review hook" | "commit readiness"))
            .collect();
        if let Some(cmd) = verify_cmd {
            if manual.contains(&"tests") {
                return Some(json!({
                    "next_step": "verify",
                    "target_gates": [],
                    "copyable_command": cmd,
                }));
            }
        }
        if !manual.is_empty() {
            return Some(json!({
                "next_step": "record_closeout_gates",
                "target_gates": manual,
                "copyable_command": Value::Null,
            }));
        }
        Some(json!({
            "next_step": "finish",
            "target_gates": [],
            "copyable_command": finish_cmd(),
        }))
    }

    fn render_markdown(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 13)?;
        let status = obj.get("status")?.as_str()?;
        let project = obj.get("project")?.as_str()?;
        let run_id = obj.get("run_id")?.as_str()?;
        let command = obj.get("command")?.as_str()?;
        let evidence = obj.get("evidence")?.as_str()?;
        let remaining_gates = str_vec(obj.get("remaining_gates")?)?;
        let next_step = obj.get("next_step")?.as_str()?;
        let copyable = obj.get("copyable_command")?.as_str()?;
        let extra_templates = str_vec(obj.get("extra_template_lines")?)?;
        let suggested = str_vec(obj.get("suggested_commands")?)?;
        let selectors = str_vec(obj.get("remaining_test_selectors")?)?;
        let omissions = obj.get("omissions")?.as_array()?;
        let coverage_note = obj.get("coverage_note")?.as_str()?;
        if omissions.len() > MAX_ITEMS {
            return None;
        }

        let mut lines = if status != "active_run" {
            vec![
                format!("SUCCESS next ({status})"),
                format!("- project: {project}"),
                format!("- next step: {next_step}"),
                format!("- copyable command: {copyable}"),
            ]
        } else {
            let gates_repr = format!(
                "[{}]",
                remaining_gates
                    .iter()
                    .map(|g| format!("'{}'", g.replace('\\', "\\\\").replace('\'', "\\'")))
                    .collect::<Vec<_>>()
                    .join(", ")
            );
            let mut out = vec![
                "SUCCESS next".to_owned(),
                format!("- run id: {run_id} (route: {command})"),
                format!("- evidence: {evidence}"),
                format!("- remaining gates: {gates_repr}"),
                format!("- next step: {next_step}"),
                format!("- copyable command: {copyable}"),
            ];
            for line in extra_templates {
                out.push(format!("- {line}"));
            }
            out
        };
        if !suggested.is_empty() {
            lines.push("- suggested fast verification for changed files:".to_owned());
            for cmd in suggested {
                lines.push(format!("  * {cmd}"));
            }
        }
        if !selectors.is_empty() {
            lines.push(format!(
                "- remaining test selectors beyond 64-selector batch ({}): {}",
                selectors.len(),
                selectors.join(", "),
            ));
        }
        if !omissions.is_empty() {
            lines.push("- verification omissions:".to_owned());
            for item in omissions {
                let row = item.as_object().filter(|o| o.len() == 3)?;
                let kind = row.get("kind")?.as_str()?;
                let target = row.get("target")?.as_str()?;
                let reason = row.get("reason")?.as_str()?;
                lines.push(format!("  * [{kind}] {target}: {reason}"));
            }
        }
        if !coverage_note.is_empty() {
            lines.push(format!("- verification scope note: {coverage_note}"));
        }
        Some(json!({"text": lines.join("\n")}))
    }
}

fn str_vec(value: &Value) -> Option<Vec<&str>> {
    let items = value.as_array()?;
    if items.len() > MAX_ITEMS {
        return None;
    }
    items.iter().map(Value::as_str).collect()
}

fn opt_str(value: &Value) -> Option<Option<&str>> {
    if value.is_null() {
        Some(None)
    } else {
        Some(Some(value.as_str()?))
    }
}

fn shlex_quote(token: &str) -> String {
    if token.is_empty() {
        return "''".to_owned();
    }
    let safe = token.bytes().all(|b| {
        b.is_ascii_alphanumeric()
            || matches!(
                b,
                b'_' | b'@' | b'%' | b'+' | b'=' | b':' | b',' | b'.' | b'/' | b'-'
            )
    });
    if safe {
        token.to_owned()
    } else {
        format!("'{}'", token.replace('\'', "'\"'\"'"))
    }
}

#[cfg(test)]
#[path = "next_action_policy_tests.rs"]
mod tests;
