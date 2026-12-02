//! owner: Core / Optional / Advanced workflow profile selection, repo marker
//! detection, 3-tier Core route collapsing, and deterministic STATUS/NEXT verdicts;
//! allowed imports: Rust stdlib only;
//! forbidden imports: subprocess execution, network access, or project file mutation;
//! callers/tests: core_profile_cli, pretool_guard_layers, agy_doc_redelivery,
//! workflow_core_profile_tests;
//! verification: cargo test workflow_core_profile.

use std::env;
use std::fs::File;
use std::io::Read;
use std::path::{Path, PathBuf};

const WORKFLOW_PROFILE_ENV: &str = "MORU_WORKFLOW_PROFILE";
const COMPACT_HOOKS_ENV: &str = "MORU_COMPACT_HOOKS";
const MANAGED_ROUTING_BEGIN: &str = "<!-- BEGIN MANAGED MORU CORE ROUTING -->";
const MANAGED_ROUTING_END: &str = "<!-- END MANAGED MORU CORE ROUTING -->";
const MAX_PARENT_HOPS: usize = 6;
const MAX_AGENTS_READ_BYTES: usize = 65_536;

const LOOKUP_COMMANDS: &[&str] = &["analysis", "triage", "review", "docs-review", "ambiguity"];
const PUBLISH_COMMANDS: &[&str] = &["commit", "git_commit", "release", "ship"];
const SOURCE_DOCS_CORE_COMMANDS: &[&str] = &["cleanup", "ambiguity", "writing", "editorial"];
const NON_TEST_CHANGE_COMMANDS: &[&str] = &[
    "docs",
    "prd",
    "spec",
    "plan",
    "planning",
    "product",
    "retrospective",
];
const CORE_KEEP_PREFIXES: &[&str] = &[
    "route:",
    "vibeguard overall:",
    "vibeguard audit",
    "run id:",
    "evidence:",
    "review scope:",
    "structure review passed",
    "workflow validation passed",
    "failure detail:",
    "review prerequisite:",
    "invocation detail:",
    "fail:",
    "warning:",
    "for the user:",
];

pub struct WorkflowCoreProfile;

impl WorkflowCoreProfile {
    pub fn extract_managed_profile_marker(text: &str) -> Option<&'static str> {
        let start = text.find(MANAGED_ROUTING_BEGIN)?;
        let rest = &text[start + MANAGED_ROUTING_BEGIN.len()..];
        let end = rest.find(MANAGED_ROUTING_END)?;
        let mut cursor = &rest[..end];
        while let Some(open) = cursor.find("<!--") {
            let after = &cursor[open + 4..];
            let Some(close) = after.find("-->") else {
                break;
            };
            if let Some((key, val)) = after[..close].trim().split_once(':') {
                if key.trim().eq_ignore_ascii_case("moru-profile") {
                    if let Some(profile) = normalize_profile(val) {
                        return Some(profile);
                    }
                }
            }
            cursor = &after[close + 3..];
        }
        None
    }

    pub fn detect_project_workflow_profile(project: Option<&Path>) -> Option<&'static str> {
        let start: PathBuf = match project {
            Some(p) => p.canonicalize().ok().unwrap_or_else(|| p.to_path_buf()),
            None => env::current_dir().ok()?,
        };
        let mut current = if start.is_file() {
            start.parent()?.to_path_buf()
        } else {
            start
        };
        if !current.is_dir() {
            return None;
        }
        for _ in 0..MAX_PARENT_HOPS {
            let agents_file = current.join("AGENTS.md");
            if agents_file.is_file() {
                if let Ok(mut file) = File::open(&agents_file) {
                    let mut buf = Vec::new();
                    let _ = file
                        .by_ref()
                        .take(MAX_AGENTS_READ_BYTES as u64)
                        .read_to_end(&mut buf);
                    let text = String::from_utf8_lossy(&buf);
                    if let Some(found) = Self::extract_managed_profile_marker(&text) {
                        return Some(found);
                    }
                }
            }
            if current.join(".git").exists() {
                break;
            }
            let Some(parent) = current.parent() else {
                break;
            };
            if parent == current {
                break;
            }
            current = parent.to_path_buf();
        }
        None
    }

    pub fn active_workflow_profile(env_val: Option<&str>, project: Option<&Path>) -> &'static str {
        if let Some(raw) = env_val {
            if let Some(profile) = normalize_profile(raw) {
                return profile;
            }
        } else if let Ok(raw) = env::var(WORKFLOW_PROFILE_ENV) {
            if let Some(profile) = normalize_profile(&raw) {
                return profile;
            }
        }
        Self::detect_project_workflow_profile(project).unwrap_or("standard")
    }

    pub fn is_core_profile(env_val: Option<&str>, project: Option<&Path>) -> bool {
        Self::active_workflow_profile(env_val, project) == "core"
    }

    pub fn is_compact_output(
        profile_env: Option<&str>,
        compact_env: Option<&str>,
        project: Option<&Path>,
    ) -> bool {
        if Self::is_core_profile(profile_env, project) {
            return true;
        }
        let raw = match compact_env {
            Some(v) => v.to_owned(),
            None => env::var(COMPACT_HOOKS_ENV).unwrap_or_default(),
        };
        matches!(raw.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes")
    }

    pub fn core_tier_for_command(command: &str) -> &'static str {
        let name = command.trim().to_ascii_lowercase();
        if LOOKUP_COMMANDS.contains(&name.as_str()) {
            "lookup"
        } else if PUBLISH_COMMANDS.contains(&name.as_str()) {
            "publish"
        } else {
            "change"
        }
    }

    pub fn core_automatic_gates(command: &str) -> Vec<&'static str> {
        let name = command.trim().to_ascii_lowercase();
        if SOURCE_DOCS_CORE_COMMANDS.contains(&name.as_str()) {
            return vec!["source docs"];
        }
        if NON_TEST_CHANGE_COMMANDS.contains(&name.as_str()) {
            return Vec::new();
        }
        if Self::core_tier_for_command(&name) == "change" {
            vec!["tests"]
        } else {
            Vec::new()
        }
    }

    pub fn format_compact_verdict(status: &str, next_action: &str, detail: &str) -> String {
        let normalized = match status.trim().to_ascii_uppercase().as_str() {
            "PASS" => "PASS",
            "WARN" => "WARN",
            _ => "BLOCK",
        };
        let action = if next_action.trim().is_empty() {
            "DONE"
        } else {
            next_action.trim()
        };
        let mut lines = vec![format!("STATUS: {normalized}"), format!("NEXT: {action}")];
        if !detail.trim().is_empty() {
            lines.push(format!("DETAIL: {}", detail.trim()));
        }
        lines.join("\n")
    }

    pub fn compact_hook_lines(name: &str, success: bool, details: &[String]) -> Vec<String> {
        let mut kept = Vec::new();
        for item in details {
            let text = item.trim();
            if text.is_empty() {
                continue;
            }
            let low = text.to_ascii_lowercase();
            let keep = CORE_KEEP_PREFIXES.iter().any(|p| low.starts_with(p))
                || (!success && kept.len() < 3);
            if keep {
                kept.push(text.to_owned());
            }
            if kept.len() >= 6 {
                break;
            }
        }
        let verdict = Self::format_compact_verdict(
            if success { "PASS" } else { "BLOCK" },
            &next_action_for_hook(name, success, details),
            "",
        );
        kept.extend(verdict.lines().map(str::to_owned));
        kept
    }

    pub fn compact_pretool_reason(decision: &str, reason: &str, code: &str) -> String {
        let first_line = reason
            .trim()
            .lines()
            .take(2)
            .collect::<Vec<_>>()
            .join(" ")
            .trim()
            .to_owned();
        if decision == "ask" {
            return Self::format_compact_verdict(
                "WARN",
                "Ask the user for explicit approval before running this action.",
                &first_line,
            );
        }
        let low = first_line.to_ascii_lowercase();
        let next_cmd = if code == "workflow_entry_missing" {
            "Run moru-hook start for this project before editing files."
        } else if low.contains("worktree") || low.contains("branch") {
            "Switch to an allowed task worktree or branch before retrying."
        } else {
            "Fix the blocked condition above before retrying this tool."
        };
        Self::format_compact_verdict("BLOCK", next_cmd, &first_line)
    }
}

fn normalize_profile(raw: &str) -> Option<&'static str> {
    match raw.trim().to_ascii_lowercase().as_str() {
        "core" => Some("core"),
        "standard" => Some("standard"),
        "advanced" => Some("advanced"),
        _ => None,
    }
}

fn next_action_for_hook(name: &str, success: bool, details: &[String]) -> String {
    let hook = name.trim().to_ascii_lowercase();
    if success {
        return match hook.as_str() {
            "start" => "Edit target files, run tests, then run moru-hook review.".to_owned(),
            "review" => "Run moru-hook finish.".to_owned(),
            "finish" => "DONE".to_owned(),
            _ => "Continue to the next step.".to_owned(),
        };
    }
    let joined = details.join(" ").to_ascii_lowercase();
    if joined.contains("tests") || joined.contains("observed test") {
        "Run the relevant test command on the current worktree, then rerun the hook.".to_owned()
    } else if joined.contains("vibeguard") {
        "Resolve the VibeGuard finding, then rerun the hook.".to_owned()
    } else if joined.contains("frontmatter") || joined.contains("workflow validation") {
        "Fix the reported markdown/workflow validation error, then rerun the hook.".to_owned()
    } else {
        format!("Fix the reported blocker above, then rerun moru-hook {hook}.")
    }
}

#[cfg(test)]
#[path = "workflow_core_profile_tests.rs"]
mod tests;
