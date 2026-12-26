//! Read-only quiet-state proof under existing Python-compatible locks.
use crate::{
    callback_state::LocalState as State, discovery_fs::DiscoveryFs,
    mailbox_status_state::MailboxStatusState, statusline::Renderer,
};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    env,
    ffi::CString,
    fs::{self, File},
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
};

pub(crate) struct Mailboxes {
    project: PathBuf,
    reference: PathBuf,
    locks: Vec<File>,
}

enum Scan {
    Delivery,
    Results,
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
    // Only rule out membership. Selecting or visiting siblings remains Python-owned.
    pub(crate) fn outside_workspace_groups(project: &Path) -> Option<()> {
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
        let mut remaining = 64;
        match data.as_object()?.get("workspace_groups") {
            None => return Some(()),
            Some(Value::Object(groups)) if groups.len() <= 32 => {
                for (id, spec) in groups {
                    Self::unrelated_group(project, id, spec, &mut remaining)?;
                }
            }
            Some(Value::Array(groups)) if groups.len() <= 32 => {
                for spec in groups {
                    let id = spec.get("id").or_else(|| spec.get("name"))?.as_str()?;
                    Self::unrelated_group(project, id, spec, &mut remaining)?;
                }
            }
            _ => return None,
        }
        Some(())
    }

    fn unrelated_group(
        project: &Path,
        id: &str,
        spec: &Value,
        remaining: &mut usize,
    ) -> Option<()> {
        if Renderer::strip(id).is_empty() {
            return None;
        }
        for (key, value) in spec.as_object()? {
            match key.as_str() {
                "members" => {}
                "id" | "name" | "lead_role" if !Renderer::strip(value.as_str()?).is_empty() => {}
                _ => return None,
            }
        }
        let members = spec.get("members")?.as_array()?;
        if members.is_empty() {
            return None;
        }
        *remaining = remaining.checked_sub(members.len())?;
        for member in members {
            // Named project aliases, mixed layouts and nonliteral paths require
            // the full resolution rules in agent_shared_memory_bridge.py.
            let fields = member.as_object()?;
            let raw = match (fields.get("root"), fields.get("path")) {
                (Some(value), None) | (None, Some(value)) => value.as_str()?,
                _ => return None,
            };
            if fields.len() > 1
                && (fields.len() != 2 || Renderer::strip(fields.get("role")?.as_str()?).is_empty())
            {
                return None;
            }
            let path = Path::new(raw);
            if !path.is_absolute()
                || raw.starts_with("//")
                || raw != Renderer::strip(raw)
                || raw.len() > 4096
                || raw.chars().any(char::is_control)
                || path.components().count() > 64
            {
                return None;
            }
            let resolved = DiscoveryFs::resolve(path)?;
            if resolved != path || resolved == project || !resolved.is_dir() {
                return None;
            }
        }
        Some(())
    }

    // Inbox and lease readers select JSON names only. Under their lock, skip
    // plain metadata files but never assume an unfamiliar entry is harmless.
    fn quiet_queue(directory: &Path, remaining: &mut usize) -> Option<()> {
        if State::absent_dir(directory)? {
            return Some(());
        }
        for entry in fs::read_dir(directory).ok()? {
            *remaining = remaining.checked_sub(1)?;
            let entry = entry.ok()?;
            let name = entry.file_name();
            let name = name.to_str()?;
            if !name
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'-' | b'_'))
                || name
                    .rsplit_once('.')
                    .is_some_and(|(_, ext)| ext.eq_ignore_ascii_case("json"))
            {
                return None;
            }
            // DirEntry::metadata does not follow symlinks.
            let meta = entry.metadata().ok()?;
            if !meta.is_file() || meta.nlink() != 1 {
                return None;
            }
        }
        Some(())
    }

    pub(crate) fn quiet(project: &Path, runtime: &str) -> Option<Self> {
        let id = crate::cards_identity::CardRepository::mailbox_key(project)?;
        Self::quiet_repository(project, runtime, &id, Scan::Delivery)
    }

    // Unified delivery has already recorded the prompt, paused old tasks
    // and checked leader quota. The Python caller supplies its repository
    // key so a minimal probe environment never needs to invoke Git.
    pub(crate) fn claude_idle(core: &Path, input: &Value) -> Option<Value> {
        let project = Path::new(input.get("project")?.as_str()?);
        let reference = Path::new(input.get("reference")?.as_str()?);
        let session = input.get("session")?.as_str()?;
        let siblings = input.get("siblings");
        let source = core.join("common/skills/agent-operating-skill/SKILL.md");
        if input.as_object()?.len() != 4 + usize::from(siblings.is_some())
            || input.get("source")?.as_str()? != source.to_str()?
            || session.is_empty()
            || session.len() > 128
            || !session.is_ascii()
            || session.chars().any(char::is_control)
        {
            return None;
        }
        // Keep every acquired lock through the last scan and receipt check.
        // The bridge binds the ordered sibling list before and after this call.
        let mut peers = Vec::<Self>::new();
        if let Some(value) = siblings {
            let entries = value.as_array()?;
            if !(3..=15).contains(&entries.len()) {
                return None;
            }
            for entry in entries {
                let [root, store] = entry.as_array()?.as_slice() else {
                    return None;
                };
                let root = Path::new(root.as_str()?);
                let store = Path::new(store.as_str()?);
                if root == project
                    || store == reference
                    || peers
                        .iter()
                        .any(|p| p.project == root || p.reference == store)
                {
                    return None;
                }
                peers.push(Self::claude_repository(root, store)?);
            }
        } else {
            Self::outside_workspace_groups(project)?;
        }
        let mut proof = Self::claude_repository(project, reference)?;
        for peer in &peers {
            peer.verify_mailbox_locks()?;
        }
        proof.prompt_ready(core, "claude", session)?;
        let mut result = input.clone();
        result["idle"] = Value::Bool(true);
        Some(result)
    }

    fn claude_repository(project: &Path, reference: &Path) -> Option<Self> {
        let id = reference.file_name()?.to_str()?;
        if !project.is_absolute()
            || DiscoveryFs::resolve(project)? != project
            || !project.join(".git").try_exists().ok()?
            || id.len() != 24
            || !id.bytes().all(|b| b.is_ascii_hexdigit())
        {
            return None;
        }
        let proof = Self::quiet_repository(project, "claude", id, Scan::Delivery)?;
        (proof.reference == reference).then_some(proof)
    }

    fn quiet_repository(project: &Path, runtime: &str, id: &str, scan: Scan) -> Option<Self> {
        let state = env::var("MORU_STATE_HOME")
            .ok()
            .filter(|v| !crate::statusline::Renderer::strip(v).is_empty())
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
        let mut proof = Self {
            project: project.to_owned(),
            reference: state.join("agent-mailbox").join(id),
            locks: Vec::new(),
        };
        State::safe_path(&state, &proof.reference)?;
        let local = project.join(".moru/agent-mailbox");
        State::safe_path(project, &local)?;
        let mut remaining = 128;
        let categories: &[&str] = match scan {
            Scan::Delivery => &["inbox", "leases"],
            Scan::Results => &["inbox"],
        };
        for root in [&local, &proof.reference] {
            if State::absent_dir(root)? {
                continue;
            }
            // state_lock resolves the logical path before adding the suffix.
            State::safe_path(root, &root.join(".mailbox"))?;
            proof.locks.push(State::lock(&root.join(".mailbox.lock"))?);
            // Run-bound packets have their own inboxes, but share the local
            // mailbox lock and leases. Even expired or malformed packets need
            // Python cleanup, so a zero pending count would not prove idleness.
            if root == &local {
                for run in MailboxStatusState::run_directories(project)? {
                    let inbox = run.join("inbox").join(runtime);
                    State::safe_path(&run, &inbox)?;
                    Self::quiet_queue(&inbox, &mut remaining)?;
                }
            }
            for &category in categories {
                let path = root.join(category).join(runtime);
                State::safe_path(root, &path)?;
                Self::quiet_queue(&path, &mut remaining)?;
            }
        }
        Some(proof)
    }

    pub(crate) fn quiet_result_status(project: &Path, runtime: &str) -> Option<()> {
        // pending_hq_results reads leases only for matching packets. Empty
        // locked inboxes prove no leases are read, even if orphan leases exist.
        if env::var_os("MORU_UNDER_UNITTEST").is_some()
            && env::var("MORU_STATE_HOME")
                .map(|v| crate::statusline::Renderer::strip(&v).is_empty())
                .unwrap_or(true)
        {
            return None;
        }
        let id = crate::cards_identity::CardRepository::mailbox_key(project)?;
        Self::quiet_repository(project, runtime, &id, Scan::Results)?.verify_mailbox_locks()
    }

    fn verify_mailbox_locks(&self) -> Option<()> {
        let local = self.project.join(".moru/agent-mailbox");
        let mut locks = self.locks.iter();
        for root in [&local, &self.reference] {
            if State::absent_dir(root)? {
                continue;
            }
            // Python opens the lock with a+b. Do not turn an access failure
            // into a successful empty answer or create a missing lock here.
            let path = root.join(".mailbox.lock");
            let held = locks.next()?.metadata().ok()?;
            let current = fs::symlink_metadata(&path).ok()?;
            if held.dev() != current.dev() || held.ino() != current.ino() {
                return None;
            }
            let name = CString::new(path.as_os_str().as_encoded_bytes()).ok()?;
            // SAFETY: name is NUL-terminated and lives through this access check.
            if unsafe { libc::access(name.as_ptr(), libc::R_OK | libc::W_OK) } != 0 {
                return None;
            }
        }
        locks.next().is_none().then_some(())
    }

    // Keep mailbox and task locks in the caller until prompt recording ends.
    pub(crate) fn prompt_ready(&mut self, core: &Path, runtime: &str, session: &str) -> Option<()> {
        self.verify_mailbox_locks()?;
        self.check_tasks(None)?;
        self.guidance_ready(core, runtime, session)
    }

    pub(crate) fn stop_tasks_idle(&mut self, runtime: &str, session: &str) -> Option<()> {
        self.check_tasks(Some((runtime, session)))
    }

    fn check_tasks(&mut self, stop_owner: Option<(&str, &str)>) -> Option<()> {
        let tasks = self.project.join(".moru/agent-mailbox/task-continuation");
        State::safe_path(&self.project, &tasks)?;
        if !State::absent_dir(&tasks)? {
            self.locks.push(State::lock(&tasks.join(".tasks.lock"))?);
            let mut count = 0;
            let mut budget = None;
            let mut spent = Vec::new();
            for entry in fs::read_dir(&tasks).ok()? {
                let entry = entry.ok()?;
                if entry.file_name() == ".tasks.lock" {
                    continue;
                }
                count += 1;
                if count > 64 || !entry.file_type().ok()?.is_file() {
                    return None;
                }
                let path = entry.path();
                if path.extension()? == "budget" {
                    // A new prompt resets the turn budget in Python. Only Stop
                    // may treat a budget paired with an inactive record as idle.
                    let owner = stop_owner?;
                    if budget.is_some() {
                        return None;
                    }
                    budget = Some(Self::spent_budget(&path, owner)?);
                } else if Self::inactive_record(&path, stop_owner)? {
                    spent.push(entry.file_name());
                }
            }
            if let Some(message) = budget {
                let expected = format!("{message}.json");
                if !spent.iter().any(|name| name == expected.as_str()) {
                    return None;
                }
            }
        }
        Some(())
    }

    fn spent_budget(path: &Path, (runtime, session): (&str, &str)) -> Option<String> {
        // Stop accepts only ASCII identifiers. Preserve json.dumps(sort_keys=True) spacing.
        let identity = format!(r#"{{"runtime": "{runtime}", "session_id": "{session}"}}"#);
        let filename = format!("{:x}.budget", Sha256::digest(identity.as_bytes()));
        if path.file_name()?.to_str()? != filename {
            return None;
        }
        #[derive(serde::Deserialize)]
        #[serde(deny_unknown_fields)]
        struct Budget {
            message_id: String,
        }
        let raw = State::read(path, 1024)?;
        // A derived struct also accepts positional arrays; the writer emits only objects.
        if !raw.trim_start().starts_with('{') {
            return None;
        }
        let budget: Budget = serde_json::from_str(&raw).ok()?;
        // Match the exact validated lowercase message filename after scanning all entries.
        (budget.message_id.len() == 32).then_some(budget.message_id)
    }

    // None requires replay. Only a continued or completed record from this Stop may pair with a budget.
    fn inactive_record(path: &Path, stop_owner: Option<(&str, &str)>) -> Option<bool> {
        let name = path.file_name()?.to_str()?.strip_suffix(".json")?;
        if name.len() != 32 || !name.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')) {
            return None;
        }
        let record: Value = serde_json::from_str(&State::read(path, 64 * 1024)?).ok()?;
        let identity = record.get("identity")?;
        if stop_owner.is_none()
            && (record.as_object()?.len() != 4 || identity.as_object()?.len() != 2)
        {
            return None;
        }
        let packet = record.get("packet")?;
        let runtime = identity.get("runtime")?.as_str()?;
        let session = identity.get("session_id")?.as_str()?;
        let status = record.get("status")?.as_str()?;
        (matches!(status, "paused" | "continued" | "completed")
            && matches!(runtime, "claude" | "codex")
            && !session.is_empty()
            && record.get("binding")?.is_object()
            && packet.get("message_id")?.as_str()? == name
            && packet.get("recipient")?.as_str()? == runtime
            && packet.get("kind")?.as_str()? == "task")
            .then_some(
                status != "paused"
                    && stop_owner == Some((runtime, session))
                    && identity.as_object()?.len() == 2,
            )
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
