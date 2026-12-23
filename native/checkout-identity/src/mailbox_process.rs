//! Quiet callbacks only. Delivery, acknowledgements and authority remain Python-owned.
use crate::{callback_replay::CallbackReplay, mailbox_state::Mailboxes};
use serde_json::Value;
use std::{
    ffi::OsString,
    io::{self, Read},
    path::Path,
};

pub(crate) struct MailboxProcess;

impl MailboxProcess {
    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        let Some((action, runtime)) = Self::callback(&args[1..]) else {
            crate::exec_python(launcher, args);
        };
        let mut raw = Vec::new();
        if io::stdin().read_to_end(&mut raw).is_ok()
            && Self::quiet(launcher, action, runtime, &raw).is_some()
        {
            0
        } else {
            CallbackReplay::python(launcher, args, &raw)
        }
    }

    fn callback(args: &[OsString]) -> Option<(&str, &str)> {
        // Only ack has no prompt guidance or task reset. Preserve the narrower
        // delivery grammar and replay the original argv for any real work.
        let runtime = match args {
            [action, flag, value] if action == "deliver" && flag == "--runtime" => {
                let runtime = value.to_str()?;
                return matches!(runtime, "claude" | "codex").then_some(("deliver", runtime));
            }
            [action, flag, value] if action == "ack" && flag == "--runtime" => value.to_str()?,
            [flag, value, action] if action == "ack" && flag == "--runtime" => value.to_str()?,
            [action, flag] if action == "ack" => flag.to_str()?.strip_prefix("--runtime=")?,
            [flag, action] if action == "ack" => flag.to_str()?.strip_prefix("--runtime=")?,
            _ => return None,
        };
        matches!(runtime, "claude" | "codex" | "antigravity" | "grok").then_some(("ack", runtime))
    }

    fn quiet(launcher: &OsString, action: &str, runtime: &str, raw: &[u8]) -> Option<()> {
        if raw.len() > 65536 {
            return None;
        }
        let payload: Value = serde_json::from_slice(raw).ok()?;
        if action == "deliver" {
            // New requests can update the session record or emit leader guidance
            // even when the queues and continuity receipt look unchanged.
            if payload.get("prompt").is_some()
                || (runtime == "codex"
                    && (payload.get("user_prompt").is_some()
                        || payload.get("userPrompt").is_some()))
            {
                return None;
            }
            Mailboxes::no_workspace_groups()?;
        }
        let session = crate::statusline::Renderer::strip(payload.get("session_id")?.as_str()?);
        if session.is_empty()
            || session.len() > 128
            || !session.is_ascii()
            || session.bytes().any(|b| b < 32 || b == 127)
        {
            return None;
        }
        let cwd = Path::new(payload.get("cwd")?.as_str()?);
        if !cwd.is_absolute() {
            return None;
        }
        let cwd = cwd.canonicalize().ok()?;
        if !cwd.is_dir() {
            return None;
        }
        let project = cwd.ancestors().find(|p| p.join(".git").exists())?;
        let root = crate::pretool_guard::CallbackGuard::root(launcher, "git")?;
        Mailboxes::no_leader_quota_change(&cwd, runtime)?;
        let mailboxes = Mailboxes::quiet(project, runtime)?;
        if action == "deliver" {
            mailboxes.prompt_ready(&root, runtime, session)?;
        }
        Some(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ack_accepts_only_an_exact_runtime_and_one_action() {
        for args in [
            "ack --runtime grok",
            "--runtime grok ack",
            "ack --runtime=grok",
            "--runtime=grok ack",
        ] {
            let words: Vec<_> = args.split_whitespace().map(OsString::from).collect();
            assert_eq!(MailboxProcess::callback(&words), Some(("ack", "grok")));
        }
        for args in [
            "ack --runtime=agy",
            "ack --runtime=GROK",
            "ack --runtime=",
            "ack --runtime=codex --runtime=grok",
            "deliver --runtime grok",
            "pause-tasks --runtime codex",
            "--runtime codex deliver",
            "ack --runtime",
        ] {
            let words: Vec<_> = args.split_whitespace().map(OsString::from).collect();
            assert_eq!(MailboxProcess::callback(&words), None, "{args}");
        }
    }
}
