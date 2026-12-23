//! Read-only quiet-state proof under existing Python-compatible locks.
use crate::callback_state::LocalState as State;
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    env,
    fs::{self, File},
    path::{Path, PathBuf},
};

pub(crate) struct Mailboxes {
    project: PathBuf,
    reference: PathBuf,
    locks: Vec<File>,
}

impl Mailboxes {
    // Empty queues do not rule out quota transitions. Python verifies ownership.
    pub(crate) fn no_leader_quota_change(cwd: &Path, runtime: &str) -> Option<()> {
        if runtime == "claude" && env::var_os("MORU_SESSION_ID").is_some_and(|v| !v.is_empty()) {
            for parent in cwd.ancestors() {
                match fs::symlink_metadata(parent.join(".moru/hq/owner.json")) {
                    Err(err) if err.kind() == std::io::ErrorKind::NotFound => {}
                    _ => return None,
                }
            }
        }
        Some(())
    }

    // The Python bridge reads HOME, independently of MORU_STATE_HOME.
    // A different registry or any configured group requires sibling lookup.
    pub(crate) fn no_workspace_groups() -> Option<()> {
        if env::var_os("MORU_PROJECTS_JSON").is_some_and(|v| !v.is_empty()) {
            return None;
        }
        let home = PathBuf::from(env::var_os("HOME")?);
        if !home.is_absolute() {
            return None;
        }
        let registry = home.join(".moru/projects.json");
        State::safe_path(&home, &registry)?;
        match fs::symlink_metadata(&registry) {
            Err(err) if err.kind() == std::io::ErrorKind::NotFound => return Some(()),
            Ok(meta) if meta.is_file() => {}
            _ => return None,
        }
        let data: Value = serde_json::from_str(&State::read(&registry, 256 * 1024)?).ok()?;
        match data.get("workspace_groups") {
            None | Some(Value::Null) => Some(()),
            Some(Value::Object(groups)) if groups.is_empty() => Some(()),
            Some(Value::Array(groups)) if groups.is_empty() => Some(()),
            _ => None,
        }
    }

    pub(crate) fn quiet(project: &Path, runtime: &str) -> Option<Self> {
        let state = env::var("MORU_STATE_HOME")
            .ok()
            .filter(|v| !v.trim().is_empty())
            .map(|v| PathBuf::from(crate::statusline::Renderer::strip(&v)))
            .unwrap_or(PathBuf::from(env::var_os("HOME")?).join(".moru"));
        if !state.is_absolute() {
            return None;
        }
        let state = state
            .parent()?
            .canonicalize()
            .ok()?
            .join(state.file_name()?);
        let id = moru_checkout_identity::CheckoutIdentity::repository_key(project.to_str()?)?;
        let mut proof = Self {
            project: project.to_owned(),
            reference: state.join("agent-mailbox").join(id),
            locks: Vec::new(),
        };
        State::safe_path(&state, &proof.reference)?;
        let local = project.join(".moru/agent-mailbox");
        State::safe_path(project, &local)?;
        for root in [&local, &proof.reference] {
            if State::absent_dir(root)? {
                continue;
            }
            proof.locks.push(State::lock(&root.join(".mailbox.lock"))?);
            for category in ["inbox", "leases"] {
                let path = root.join(category).join(runtime);
                State::safe_path(root, &path)?;
                State::empty(&path)?;
            }
        }
        Some(proof)
    }

    pub(crate) fn prompt_ready(mut self, core: &Path, runtime: &str, session: &str) -> Option<()> {
        self.check_tasks(false)?;
        self.guidance_ready(core, runtime, session)
    }

    pub(crate) fn stop_tasks_idle(&mut self) -> Option<()> {
        self.check_tasks(true)
    }

    fn check_tasks(&mut self, allow_history: bool) -> Option<()> {
        let tasks = self.project.join(".moru/agent-mailbox/task-continuation");
        State::safe_path(&self.project, &tasks)?;
        if !State::absent_dir(&tasks)? {
            self.locks.push(State::lock(&tasks.join(".tasks.lock"))?);
            let mut count = 0;
            for entry in fs::read_dir(&tasks).ok()? {
                let entry = entry.ok()?;
                if entry.file_name() == ".tasks.lock" {
                    continue;
                }
                count += 1;
                if !allow_history || count > 64 || !entry.file_type().ok()?.is_file() {
                    return None;
                }
                Self::inactive_record(&entry.path())?;
            }
        }
        Some(())
    }

    // Only Stop can ignore history. Prompt delivery still pauses tasks and resets budgets.
    fn inactive_record(path: &Path) -> Option<()> {
        let name = path.file_name()?.to_str()?.strip_suffix(".json")?;
        if name.len() != 32 || !name.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')) {
            return None;
        }
        let record: Value = serde_json::from_str(&State::read(path, 64 * 1024)?).ok()?;
        let identity = record.get("identity")?;
        let packet = record.get("packet")?;
        let runtime = identity.get("runtime")?.as_str()?;
        (matches!(
            record.get("status")?.as_str()?,
            "paused" | "continued" | "completed"
        ) && matches!(runtime, "claude" | "codex")
            && !identity.get("session_id")?.as_str()?.is_empty()
            && record.get("binding")?.is_object()
            && packet.get("message_id")?.as_str()? == name
            && packet.get("recipient")?.as_str()? == runtime
            && packet.get("kind")?.as_str()? == "task")
            .then_some(())
    }

    fn guidance_ready(&self, core: &Path, runtime: &str, session: &str) -> Option<()> {
        let source = State::read(
            &core.join("common/skills/agent-operating-skill/SKILL.md"),
            32768,
        )?;
        // Python reads the skill as text before section matching and hashing.
        let source = if source.contains('\r') {
            crate::text::Text::universal_newlines(&source)
        } else {
            source
        };
        let text = source
            .split_once("## Live Session Continuity\n")?
            .1
            .split("\n## ")
            .next()?;
        let text = crate::statusline::Renderer::strip(text);
        if text.is_empty() || text.chars().count() > 4000 {
            return None;
        }
        let identity = format!(
            "{:x}",
            Sha256::digest(format!("{runtime}:{session}").as_bytes())
        );
        let path = self
            .reference
            .join("guidance")
            .join(format!("{identity}.json"));
        State::safe_path(&self.reference, &path)?;
        let seen: Value = serde_json::from_str(&State::read(&path, 4096)?).ok()?;
        let digest = format!("{:x}", Sha256::digest(text.as_bytes()));
        (seen.is_object() && seen.get("sha256")?.as_str()? == digest).then_some(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn guidance_receipt_uses_normalized_body() {
        let root = env::temp_dir().join(format!("moru-guidance-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let dir = root.join("common/skills/agent-operating-skill");
        fs::create_dir_all(&dir).unwrap();
        let guidance = root.join("guidance");
        fs::create_dir(&guidance).unwrap();
        let identity = format!("{:x}", Sha256::digest(b"claude:s1"));
        let digest = format!("{:x}", Sha256::digest("첫 줄\n둘째 줄".as_bytes()));
        fs::write(
            guidance.join(format!("{identity}.json")),
            serde_json::json!({"sha256":digest}).to_string(),
        )
        .unwrap();
        let state = Mailboxes {
            project: root.clone(),
            reference: root.clone(),
            locks: Vec::new(),
        };
        let path = dir.join("SKILL.md");
        for ending in ["\n", "\r\n", "\r"] {
            fs::write(
                &path,
                "## Live Session Continuity\n\n첫 줄\n둘째 줄\n\n## Other\n".replace('\n', ending),
            )
            .unwrap();
            assert_eq!(state.guidance_ready(&root, "claude", "s1"), Some(()));
            assert_eq!(state.guidance_ready(&root, "claude", "s2"), None);
        }
        fs::write(&path, "## Live Session Continuity\r\n첫 줄\r변경").unwrap();
        assert_eq!(state.guidance_ready(&root, "claude", "s1"), None);
        fs::remove_dir_all(root).unwrap();
    }
}
