//! Quiet callbacks only. Delivery, acknowledgements and authority remain Python-owned.
use crate::{callback_replay::CallbackReplay, discovery_fs::DiscoveryFs, mailbox_state::Mailboxes};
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
        let (action, runtime) = match args {
            [action, flag, value] | [flag, value, action] if flag == "--runtime" => {
                (action, value.to_str()?)
            }
            [first, second] => match first.to_str()?.strip_prefix("--runtime=") {
                Some(runtime) => (second, runtime),
                None => (first, second.to_str()?.strip_prefix("--runtime=")?),
            },
            _ => return None,
        };
        let action = action.to_str()?;
        match (action, runtime) {
            ("deliver" | "ack", "claude" | "codex") | ("ack", "antigravity" | "grok") => {
                Some((action, runtime))
            }
            _ => None,
        }
    }

    fn quiet(launcher: &OsString, action: &str, runtime: &str, raw: &[u8]) -> Option<()> {
        if raw.len() > 65536 {
            return None;
        }
        let payload: Value = serde_json::from_slice(raw).ok()?;
        if action == "deliver" {
            // New requests can update the session record or emit leader guidance
            // even when the queues and continuity receipt look unchanged.
            let blank = |key: &str| match payload.get(key) {
                None | Some(Value::Null) => true,
                Some(Value::String(text)) => crate::statusline::Renderer::strip(text).is_empty(),
                _ => false,
            };
            if !blank("prompt")
                || (runtime == "codex" && (!blank("user_prompt") || !blank("userPrompt")))
            {
                return None;
            }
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
        if !cwd.is_absolute() || !cwd.is_dir() {
            return None;
        }
        // Python hashes the resolved spelling for reference messages and
        // guidance receipts. Darwin realpath can change that spelling.
        let cwd = DiscoveryFs::resolve(cwd)?;
        if !cwd.is_dir() {
            return None;
        }
        let mut project = cwd.as_path();
        while !project.join(".git").try_exists().ok()? {
            project = project.parent()?;
        }
        let root = crate::pretool_guard::CallbackGuard::root(launcher, "git")?;
        Mailboxes::no_leader_quota_change(&cwd, runtime)?;
        if action == "deliver" {
            Mailboxes::outside_workspace_groups(project)?;
        }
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
    fn callbacks_accept_only_an_exact_runtime_and_one_action() {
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
            "deliver --runtime codex",
            "--runtime codex deliver",
            "deliver --runtime=codex",
            "--runtime=codex deliver",
        ] {
            let words: Vec<_> = args.split_whitespace().map(OsString::from).collect();
            assert_eq!(MailboxProcess::callback(&words), Some(("deliver", "codex")));
        }
        for args in [
            "ack --runtime=agy",
            "ack --runtime=GROK",
            "ack --runtime=",
            "ack --runtime=codex --runtime=grok",
            "deliver --runtime grok",
            "pause-tasks --runtime codex",
            "--runtime=antigravity deliver",
            "--runtime=codex deliver --runtime=claude",
            "deliver --runtime=codex ack",
            "deliver --runtime=",
            "ack --runtime",
        ] {
            let words: Vec<_> = args.split_whitespace().map(OsString::from).collect();
            assert_eq!(MailboxProcess::callback(&words), None, "{args}");
        }
    }
}
