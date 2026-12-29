//! Quiet callbacks and warm prompt recording. Delivery and authority remain Python-owned.
use crate::{callback_replay::CallbackReplay, discovery_fs::DiscoveryFs, mailbox_state::Mailboxes};
use serde_json::Value;
use std::{
    ffi::OsString,
    io::{self, Read},
    path::Path,
};

pub(crate) struct MailboxProcess;
const CALLBACK_LIMIT: usize = 64 * 1024;
const PROMPT_LIMIT: usize = 256 * 1024;
#[path = "prompt_submit.rs"]
mod prompt;

// claude_pretool_auto_start.record_request counts Unicode code points after
// strip. Only these two literal, case-sensitive prefixes are runtime notices.
fn preserves_request(prompt: &str) -> bool {
    prompt.chars().count() > 8000
        || prompt.starts_with("<task-notification>")
        || prompt.starts_with("<system-reminder>")
}

impl MailboxProcess {
    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        let (action, runtime) = match args[0].to_str() {
            Some("claude-prompt-hook") if args.len() == 1 => ("submit", "claude"),
            Some("mailbox-hook") => {
                Self::callback(&args[1..]).unwrap_or_else(|| crate::exec_python(launcher, args))
            }
            _ => crate::exec_python(launcher, args),
        };
        let mut input = io::stdin().lock();
        let mut raw = Vec::new();
        let limit = match (action, runtime) {
            ("submit", "claude") | ("deliver", "codex") => PROMPT_LIMIT,
            _ => CALLBACK_LIMIT,
        };
        let mut prefix = input.by_ref().take((limit + 1) as u64);
        if prefix.read_to_end(&mut raw).is_ok() && raw.len() <= limit {
            if let Some(status) = Self::quiet(launcher, action, runtime, &raw) {
                return status;
            }
        }
        CallbackReplay::python_reader(launcher, args, raw.as_slice().chain(input))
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

    fn quiet(launcher: &OsString, action: &str, runtime: &str, raw: &[u8]) -> Option<i32> {
        let payload: Value = serde_json::from_slice(raw).ok()?;
        let submit = action == "submit"
            || (action == "deliver"
                && runtime == "codex"
                && payload.get("hook_event_name").is_some());
        // The larger envelope is only for prompts that cannot replace a request.
        if raw.len() > CALLBACK_LIMIT {
            let text = crate::statusline::Renderer::strip(payload.get("prompt")?.as_str()?);
            if !submit || !preserves_request(text) {
                return None;
            }
        }
        if action == "deliver" && !submit {
            // New requests can update the session record or emit leader guidance
            // even when the queues and continuity receipt look unchanged.
            let blank = |key: &str| match payload.get(key) {
                None | Some(Value::Null) => true,
                Some(Value::String(text)) => crate::statusline::Renderer::strip(text).is_empty(),
                _ => false,
            };
            let fields = ["cwd", "session_id", "prompt", "user_prompt", "userPrompt"];
            let mut keys = payload.as_object()?.keys();
            if keys.any(|k| !fields.contains(&k.as_str()))
                || !blank("prompt")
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
        // Decline possible Claude leaders before advisory and source reads.
        // The post-verification check below still applies to every callback.
        if submit && runtime == "claude" {
            Mailboxes::no_leader_quota_change(&cwd, runtime)?;
        }
        let submission = if submit {
            Some(prompt::Submission::candidate(
                project, runtime, session, &payload,
            )?)
        } else {
            None
        };
        // Every silent delivery needs an existing guidance receipt in
        // this store. A first delivery must go to Python. Never use presence
        // as proof: the actual receipt is checked under lock below.
        if action != "ack" && !prompt::Submission::guidance_store_exists()? {
            return None;
        }
        let root = if submit {
            crate::pretool_guard::CallbackGuard::prompt_root(launcher, runtime)?
        } else {
            crate::pretool_guard::CallbackGuard::root(launcher, "git")?
        };
        // The same HQ owner can also trigger leader guidance on Codex.
        Mailboxes::no_leader_quota_change(&cwd, if submit { "claude" } else { runtime })?;
        let _peers = if submit {
            Mailboxes::prompt_peers(project, runtime)?
        } else {
            if action == "deliver" {
                Mailboxes::outside_workspace_groups(project)?;
            }
            Vec::new()
        };
        let mut mailboxes = Mailboxes::quiet(project, runtime)?;
        if let Some(submission) = submission {
            let guidance = mailboxes.submit_guidance(&root, runtime, session)?;
            return submission.finish(&root, guidance);
        }
        if action != "ack" {
            mailboxes.prompt_ready(&root, runtime, session)?;
        }
        Some(0)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn early_replay_for_leader_and_confirmation_prompts() {
        for runtime in ["claude", "codex"] {
            for text in ["[moru:lead sample] follow up", "응", "y"] {
                let data = serde_json::json!({
                    "hook_event_name": "UserPromptSubmit", "cwd": "/project",
                    "session_id": "session", "prompt": text,
                });
                assert!(prompt::Submission::candidate(
                    Path::new("/project"),
                    runtime,
                    "session",
                    &data
                )
                .is_none());
            }
        }
    }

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
