//! owner: gate session admission; allowed imports: runtime identity, local binding reads;
//! forbidden imports: handoff, writes; callers/tests: gate_process, test_native_gate_lifecycle;
//! verification: Python identity precedence and pre-publication refusal snapshots.
use super::binding::Binding;
use crate::runtime_identity::RuntimeIdentity;
use serde_json::{json, Value};
use std::{env, fs, path::Path, time::SystemTime};

pub(super) struct Session;
impl Session {
    pub(super) fn current() -> Option<(&'static str, String)> {
        for (key, _) in env::vars_os() {
            let key = key.to_str()?;
            if !key.starts_with("MORU_") && !key.starts_with("GIT_") {
                continue;
            }
            match key {
                // Root, backend and runtime selection, followed by settled HQ binding below.
                "MORU_HOME"
                | "MORU_LAUNCHER_BACKEND"
                | "MORU_AI_TOOL"
                | "MORU_SUB_RUN_EVIDENCE"
                | "MORU_SUB_RUN_SESSION_ID"
                | "MORU_CORE_RUN_ID" => (),
                // Gate snapshots use noninteractive Git reads. Neither Python
                // nor Rust launches an editor or asks Git to resolve one.
                "GIT_EDITOR" => (),
                // moru-cli's harness selects Core before launching the tool.
                // launcher_python._find_root and CallbackGuard use MORU_HOME
                // and the root pointer, never this upstream selection hint.
                "MORU_CORE_ROOT" => (),
                // launcher_main::finish mirrors launcher_python._run_in_process:
                // soften nonzero exits only for the exact string "1".
                "MORU_HOOK_SOFT_FAIL" => (),
                // HQDispatcherSupervisor identifies the parent app. Python
                // gate ownership uses the claim, not the dispatcher PID.
                "MORU_HQ_OWNER_APP_PID" => (),
                // Control supplies follow-up context. Both gate owners read
                // the current locked ledger, never the previous summary.
                "MORU_HQ_PREVIOUS_LEDGER_STATE" => (),
                // Noninteractive Git plumbing, CLI startup, terminal and HQ routing metadata.
                "GIT_PAGER"
                | "MORU_CLI_LAUNCHED"
                | "MORU_CLI_SESSION_ID"
                | "MORU_AGY_HARNESS_PROMPT"
                | "MORU_HARNESS_MODE"
                | "MORU_PROJECT_ROOT"
                | "MORU_SESSION_ID"
                | "MORU_PROJECT_ID"
                | "MORU_TASK_ID"
                | "MORU_RUN_ID"
                | "MORU_HISTFILE"
                | "MORU_USER_ZDOTDIR"
                | "MORU_STARTUP_COMMAND"
                | "MORU_ADE_BIN"
                | "MORU_ADE_CATALOG_PATH"
                | "MORU_HQ_PROJECT_ID"
                | "MORU_HQ_TASK_ID"
                | "MORU_HQ_RUN_ID"
                | "MORU_HQ_ATTEMPT_RUN_ID"
                | "MORU_HQ_SUB_REQUEST_ID"
                | "MORU_HQ_REQUESTING_PROJECT"
                | "MORU_HQ_TARGET_REPO"
                | "MORU_HQ_APPROVED_EFFECT" => (),
                _ => return None,
            }
        }
        if let Some(identity) = RuntimeIdentity::explicit_bound() {
            return Self::supported(identity);
        }
        // An unreadable ancestor chain cannot prove that the env ID wins.
        if RuntimeIdentity::hook_process("muse")?.is_some() {
            return None;
        }
        if let Some(process) = RuntimeIdentity::hook_process("antigravity")? {
            if env::var_os("MUSE_SESSION_ID").is_some() {
                return None;
            }
            if env::var_os("ANTIGRAVITY_CONVERSATION_ID").is_none() {
                return Some(("antigravity", Self::active(&process)?));
            }
        }
        Self::supported(RuntimeIdentity::current()??)
    }

    fn supported(identity: (&'static str, String)) -> Option<(&'static str, String)> {
        matches!(identity.0, "claude" | "codex" | "antigravity").then_some(identity)
    }

    // agent_runtime_identity.agy_process_session. Leave PID-only identities to Python.
    fn active(process: &str) -> Option<String> {
        let home = env::var_os("HOME")?;
        let dir = Path::new(&home)
            .join(".moru/agy-hook/process")
            .join(process);
        let now = SystemTime::now();
        let mut active = None;
        for entry in fs::read_dir(dir).ok()? {
            let entry = entry.ok()?;
            let meta = entry.metadata().ok()?;
            if meta.is_symlink() {
                continue;
            }
            let age = now
                .duration_since(meta.modified().ok()?)
                .unwrap_or_default();
            if (3599..=3601).contains(&age.as_secs()) {
                return None;
            }
            if age.as_secs() < 3600 && active.replace(entry.file_name()).is_some() {
                return None;
            }
        }
        active?.into_string().ok()
    }

    pub(super) fn settled(path: &Path, p: &Value, runtime: &str, id: &str) -> Option<()> {
        let folder = path.parent()?;
        let read = |name| -> Option<Value> {
            serde_json::from_str(&Binding::read(&folder.join(name))?).ok()
        };
        let Some(evidence) = env::var_os("MORU_SUB_RUN_EVIDENCE") else {
            return (env::var_os("MORU_SUB_RUN_SESSION_ID").is_none()
                && env::var_os("MORU_CORE_RUN_ID").is_none()
                && p.get("sub_run_rebind").is_none()
                && !folder.join("sub-run-binding.json").try_exists().ok()?)
            .then_some(());
        };
        let placeholder = env::var("MORU_SUB_RUN_SESSION_ID").ok()?;
        let marker = read("sub-run-binding.json")?;
        if evidence != path.as_os_str()
            || placeholder.is_empty()
            || env::var("MORU_CORE_RUN_ID").ok()? != folder.file_name()?.to_str()?
            || marker["schema"] != 1
            || marker["runtime"] != runtime
            || marker["workDir"] != p["project"]
            || marker["placeholderSessionId"] != placeholder
            || read("sub-run-owner.claim")?["sessionId"] != id
        {
            return None;
        }
        if marker["rebind"].as_bool()? {
            (p["sub_run_rebind"] == json!({"from":placeholder,"to":id})
                && read("sub-run-rebind.claim")?["sessionId"] == id)
                .then_some(())
        } else {
            (placeholder == id && p.get("sub_run_rebind").is_none()).then_some(())
        }
    }
}
