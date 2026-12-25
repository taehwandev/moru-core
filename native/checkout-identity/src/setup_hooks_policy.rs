//! owner: setup-agent-hooks CLI planning, permissions.allow merge, and managed-text merge dispatch.
//! allowed imports: serde_json, std::collections::HashSet, and private setup_text_merges submodule.
//! forbidden imports: filesystem, process execution, environment reads, and config writes.
//! callers/tests: completion_process, setup_agent_hooks_impl, setup_config_files, runtime_bridge_cleanup, and setup parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "setup_text_merges.rs"]
mod text_merges;

use serde_json::{json, Map, Value};
use std::collections::HashSet;
use text_merges::SetupTextMerges;

const MAX_ITEMS: usize = 2048;

pub(super) struct SetupHooksPolicy;

impl SetupHooksPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "setup-cli-plan" => Self::cli_plan(payload),
            "setup-permissions-allow-plan" => Self::permissions_allow_plan(payload),
            "setup-codex-rules-plan" => SetupTextMerges::codex_rules_plan(payload),
            "setup-bridge-cleanup-plan" => SetupTextMerges::bridge_cleanup_plan(payload),
            _ => None,
        }
    }

    fn cli_plan(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "validate_args" if obj.len() == 11 => Self::validate_args(obj),
            "check_incomplete" if obj.len() == 3 => Self::check_incomplete(obj),
            _ => None,
        }
    }

    fn validate_args(obj: &Map<String, Value>) -> Option<Value> {
        let (auto_rev, reset_def, cleanup) = (
            Self::b(obj, "codex_auto_review")?,
            Self::b(obj, "reset_codex_permission_default")?,
            Self::b(obj, "cleanup_runtime_bridges")?,
        );
        let (has_target, gh, check, has_prof, dry_flag) = (
            Self::b(obj, "has_target")?,
            Self::b(obj, "github_projects")?,
            Self::b(obj, "check")?,
            Self::b(obj, "has_profile")?,
            Self::b(obj, "dry_run")?,
        );
        let selected = Self::str_list(obj.get("selected_runtimes")?)?;
        let inst = obj.get("installed")?.as_object()?;
        if inst.len() != 5 {
            return None;
        }
        let (ic, ix, ia, ig, im) = (
            Self::b(inst, "claude")?,
            Self::b(inst, "codex")?,
            Self::b(inst, "agy")?,
            Self::b(inst, "grok")?,
            Self::b(inst, "muse")?,
        );
        let err = |msg: &str| {
            Some(
                json!({"ok": false, "error": msg, "mode": "", "dry_run": false, "runtimes": [], "launcher_configured": false, "configure_scheduler": false}),
            )
        };
        if auto_rev && (reset_def || (!selected.is_empty() && !selected.contains(&"codex"))) {
            return err("--codex-auto-review requires Codex setup and cannot be combined with permission-default reset");
        }
        if reset_def {
            if has_target || gh || !(selected.is_empty() || selected == ["codex"]) {
                return err(
                    "--reset-codex-permission-default cannot be combined with other setup targets",
                );
            }
            return Some(
                json!({"ok": true, "error": "", "mode": "reset_codex_default", "dry_run": dry_flag || check, "runtimes": [], "launcher_configured": false, "configure_scheduler": false}),
            );
        }
        if cleanup {
            if has_target || gh || !selected.is_empty() || check || has_prof {
                return err("--cleanup-runtime-bridges combines only with --dry-run");
            }
            return Some(
                json!({"ok": true, "error": "", "mode": "cleanup_runtime_bridges", "dry_run": dry_flag, "runtimes": [], "launcher_configured": false, "configure_scheduler": false}),
            );
        }
        let mut runtimes: Vec<&str> = Vec::new();
        for (name, has_rt, opt_in_only) in [
            ("claude", ic, false),
            ("codex", ix, false),
            ("agy", ia, false),
            ("grok", ig, false),
            ("muse", im, true),
        ] {
            let wanted = if opt_in_only {
                selected.contains(&name)
            } else {
                selected.is_empty() || selected.contains(&name)
            };
            if wanted && has_rt {
                runtimes.push(name);
            }
        }
        if auto_rev && !runtimes.contains(&"codex") {
            return err("--codex-auto-review requires an installed Codex runtime");
        }
        let launcher = !runtimes.is_empty();
        let scheduler = launcher && selected.is_empty();
        Some(
            json!({"ok": true, "error": "", "mode": "setup", "dry_run": dry_flag || check, "runtimes": runtimes, "launcher_configured": launcher, "configure_scheduler": scheduler}),
        )
    }

    fn check_incomplete(obj: &Map<String, Value>) -> Option<Value> {
        let check = Self::b(obj, "check")?;
        let rows = obj.get("results")?.as_array()?;
        if rows.len() > MAX_ITEMS {
            return None;
        }
        let (mut has_conflict, mut has_missing, mut has_reviewer) = (false, false, false);
        for row in rows {
            let m = row.as_object()?;
            let (tool, hook, status) = (
                m.get("tool")?.as_str()?,
                m.get("hook")?.as_str()?,
                m.get("status")?.as_str()?,
            );
            if status == "conflict" {
                has_conflict = true;
            }
            if status == "missing"
                || (status == "would_update"
                    && matches!(tool, "codex" | "claude")
                    && (hook.starts_with("agents.") || hook == "approvalsReviewer"))
            {
                has_missing = true;
                if hook == "approvalsReviewer" {
                    has_reviewer = true;
                }
            }
        }
        if has_conflict {
            return Some(
                json!({"should_fail": true, "exit_code": 1, "message": "\nSetup conflicts with user-owned files or symlinks. Preserve them and resolve the reported paths before retrying."}),
            );
        }
        if check && has_missing {
            let msg = if has_reviewer {
                "\nRun `python3 scripts/setup-agent-hooks.py --runtime codex --codex-auto-review` to apply the requested reviewer setting."
            } else {
                "\nRun `python3 scripts/setup-agent-hooks.py` to install or refresh missing or stale hooks, permissions, or agent roles."
            };
            return Some(json!({"should_fail": true, "exit_code": 1, "message": msg}));
        }
        Some(json!({"should_fail": false, "exit_code": 0, "message": ""}))
    }

    fn permissions_allow_plan(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 4 {
            return None;
        }
        let allow = Self::str_list(obj.get("allow")?)?;
        let entries = Self::str_list(obj.get("entries")?)?;
        let cleanup = Self::str_list(obj.get("cleanup_entries")?)?;
        let dry_run = Self::b(obj, "dry_run")?;

        let entry_set: HashSet<&str> = entries.iter().copied().collect();
        let cleanup_set: HashSet<&str> = cleanup.iter().copied().collect();
        let allow_set: HashSet<&str> = allow.iter().copied().collect();
        let stale_set: HashSet<&str> = allow
            .iter()
            .copied()
            .filter(|e| !entry_set.contains(e) && cleanup_set.contains(e))
            .collect();
        let missing: Vec<&str> = entries
            .iter()
            .copied()
            .filter(|e| !allow_set.contains(e))
            .collect();
        let duplicated = allow.len() != allow_set.len();
        if missing.is_empty() && stale_set.is_empty() && !duplicated {
            return Some(json!({"status": "ok", "updated_allow": null}));
        }
        if dry_run {
            let status = if !stale_set.is_empty() && missing.is_empty() {
                "would_remove"
            } else if !stale_set.is_empty() || duplicated {
                "would_update"
            } else {
                "missing"
            };
            return Some(json!({"status": status, "updated_allow": null}));
        }
        let mut seen: HashSet<&str> = HashSet::new();
        let mut updated: Vec<&str> = Vec::new();
        for entry in allow {
            if !stale_set.contains(entry) && seen.insert(entry) {
                updated.push(entry);
            }
        }
        updated.extend(missing);
        Some(json!({"status": "installed", "updated_allow": updated}))
    }

    fn str_list(value: &Value) -> Option<Vec<&str>> {
        let items = value.as_array()?;
        (items.len() <= MAX_ITEMS)
            .then(|| items.iter().map(Value::as_str).collect())
            .flatten()
    }

    fn b(map: &Map<String, Value>, key: &str) -> Option<bool> {
        map.get(key)?.as_bool()
    }
}

#[cfg(test)]
#[path = "setup_hooks_policy_tests.rs"]
mod tests;
