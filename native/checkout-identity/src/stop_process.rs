//! Silent Stop or exact replay. Python owns every reminder and delivery.
use crate::{
    callback_replay::CallbackReplay, discovery_fs::DiscoveryFs, mailbox_state::Mailboxes,
    pretool_guard::CallbackGuard, stop_state::StopState,
};
use serde_json::Value;
use std::{
    env,
    ffi::OsString,
    io::{self, Read},
    path::{Path, PathBuf},
};

pub(crate) struct StopProcess;

impl StopProcess {
    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        if args.len() != 1 {
            crate::exec_python(launcher, args);
        }
        let mut raw = Vec::new();
        if io::stdin().read_to_end(&mut raw).is_ok() && Self::quiet(launcher, args, &raw).is_some()
        {
            0
        } else {
            CallbackReplay::python(launcher, args, &raw)
        }
    }

    fn quiet(launcher: &OsString, args: &[OsString], raw: &[u8]) -> Option<()> {
        if raw.len() > 65536 {
            return None;
        }
        let payload: Value = serde_json::from_slice(raw).ok()?;
        // A rejected turn can reopen leases in a sibling even without a leader
        // or an enabled Stop gate. Python owns the quota and retry transition.
        if payload.get("hook_event_name").is_some_and(|v| v != "Stop")
            || payload.get("stop_reason").is_some_and(|v| {
                !v.is_null() && !matches!(v.as_str(), Some("" | "end_turn" | "completed"))
            })
            || payload
                .get("stop_hook_active")
                .is_some_and(|v| !v.is_boolean())
            || [
                "approval_pending",
                "waiting_for_approval",
                "interrupted",
                "user_interrupted",
            ]
            .iter()
            .any(|key| payload.get(*key).is_some_and(|v| v != false))
            || env::var_os("MORU_SUB_RUN_EVIDENCE").is_some()
        {
            return None;
        }
        let session = payload.get("session_id")?.as_str()?;
        if session.is_empty()
            || session.len() > 128
            || !session
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
        {
            return None;
        }
        let cwd = Path::new(payload.get("cwd")?.as_str()?);
        if !cwd.is_absolute() {
            return None;
        }
        // The reference mailbox hashes Python's resolved spelling. Darwin
        // realpath can fold case to a different, apparently empty mailbox.
        let cwd = DiscoveryFs::resolve(cwd)?;
        if !cwd.is_dir() {
            return None;
        }
        let project = cwd.ancestors().find(|p| p.join(".git").exists())?;
        let (runtime, gate) = if args[0] == "claude-stop-gate" {
            // Python adapters may route this gate to another runtime's mailbox.
            if let Some(value) = env::var_os("MORU_STOP_RUNTIME") {
                let name = crate::statusline::Renderer::strip(value.to_str()?);
                if !name.is_empty() && !name.eq_ignore_ascii_case("claude") {
                    return None;
                }
            }
            ("claude", "MORU_CLAUDE_STOP_GATE")
        } else {
            ("codex", "MORU_CODEX_STOP_GATE")
        };
        // A possible leader always needs Python. Check again after the
        // registry and source scans before admitting a quiet Stop.
        Mailboxes::no_leader_quota_change(&cwd, runtime)?;
        let disabled = env::var(gate).is_ok_and(|s| crate::statusline::Renderer::strip(&s) == "0");
        if !disabled {
            // Reject only. Each root is checked again under both locks before admission.
            StopState::checkout_candidate(project)?;
        }
        let observed = StopState::candidate(
            project,
            (!disabled).then_some((runtime, session)),
            !disabled,
        )?;
        let core = CallbackGuard::root(launcher, "git")?;
        let state = env::var("MORU_STATE_HOME")
            .ok()
            .filter(|s| !s.trim().is_empty())
            .map(|s| PathBuf::from(crate::statusline::Renderer::strip(&s)))
            .unwrap_or(PathBuf::from(env::var_os("HOME")?).join(".moru"));
        StopState::no_pending_approval(&state, session)?;
        Mailboxes::no_leader_quota_change(&cwd, runtime)?;
        let mut mailbox = Mailboxes::quiet(project, runtime)?;
        if disabled {
            return Some(());
        }
        // Targeted Stop claims from the same siblings as prompt delivery.
        // Keep their locks through the final history check and any interruption.
        let _peers = if env::var_os("MORU_SESSION_ID").is_some_and(|id| !id.is_empty()) {
            Mailboxes::prompt_peers(project, runtime)?
        } else {
            Vec::new()
        };
        mailbox.stop_tasks_idle(runtime, session)?;
        let repeated_claude_stop = runtime == "claude"
            && payload.get("hook_event_name").and_then(Value::as_str) == Some("Stop")
            && payload.get("stop_hook_active").and_then(Value::as_bool) == Some(true);
        observed.quiet(
            project,
            &state,
            &core,
            runtime,
            session,
            repeated_claude_stop,
        )
    }
}
