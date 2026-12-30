//! owner: pretool HQ leader identity; allowed imports: callback_state, PythonText, serde, std;
//! forbidden imports: mutators and command execution; callers/tests: Bash, edit, AGY callbacks;
//! verification: Python parity, interpreter trap and locked owner changes.
use crate::{callback_state::LocalState, python_text::PythonText};
use std::{
    env,
    path::{Path, PathBuf},
};

#[derive(PartialEq)]
pub(crate) struct LeaderCheck {
    record: Option<(PathBuf, String)>,
    leads: bool,
}

impl LeaderCheck {
    /// Proves this session is not the running leader. A leader and every
    /// uncertain record are None.
    pub(crate) fn outside(cwd: &Path) -> Option<Self> {
        Self::read(cwd).filter(|check| !check.leads)
    }

    pub(crate) fn leads(&self) -> bool {
        self.leads
    }

    /// Outside the nearest leadership, or exactly its running leader under
    /// `moru_project_leader.leader_project`. None is uncertain.
    pub(crate) fn read(cwd: &Path) -> Option<Self> {
        let none = Self {
            record: None,
            leads: false,
        };
        let Some(session) = env::var_os("MORU_SESSION_ID") else {
            return Some(none);
        };
        // Python walks expanduser() lexically after Codex workdir selection.
        // Leave relative, tilde, symlink and parent traversal paths to it.
        if !cwd.is_absolute() || cwd.canonicalize().ok()?.as_os_str() != cwd.as_os_str() {
            return None;
        }
        let session = session.to_str()?.trim_matches(PythonText::whitespace);
        for parent in cwd.ancestors().take(12) {
            let state = parent.join(".moru");
            let hq = state.join("hq");
            if LocalState::absent_dir(&state)? || LocalState::absent_dir(&hq)? {
                continue;
            }
            let path = hq.join("owner.json");
            match path.symlink_metadata() {
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => continue,
                Ok(meta) if meta.is_file() && meta.len() <= 16 * 1024 => {}
                _ => return None,
            }
            let text = LocalState::read(&path, 16 * 1024)?;
            let owner: serde_json::Value = serde_json::from_str(&text).ok()?;
            let stored = owner.get("sessionId")?.as_str()?;
            let id = stored.trim_matches(PythonText::whitespace);
            if owner.get("schema")?.as_u64()? != 1
                || owner.get("kind")? != "leader"
                || owner.get("state")? != "running"
                || id.is_empty()
            {
                return None;
            }
            // Python strips the environment value but not the stored one.
            let leads = id == session;
            if leads && !(stored == session && safe_session(session)) {
                return None;
            }
            return Some(Self {
                record: Some((path, text)),
                leads,
            });
        }
        Some(none)
    }

    pub(crate) fn confirm(&self, cwd: &Path) -> Option<()> {
        (Self::read(cwd)? == *self).then_some(())
    }
}

// moru_project_leader._SAFE_SESSION.
fn safe_session(id: &str) -> bool {
    id.len() <= 128
        && id.starts_with(|c: char| c.is_ascii_alphanumeric())
        && id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"._:-".contains(&b))
}
