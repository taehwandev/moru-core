//! owner: pretool HQ leader exclusion; allowed imports: callback_state, PythonText, serde, std;
//! forbidden imports: mutators and command execution; callers/tests: Bash, edit, AGY callbacks;
//! verification: Python parity, interpreter trap and locked owner changes.
use crate::{callback_state::LocalState, python_text::PythonText};
use std::{
    env,
    path::{Path, PathBuf},
};

#[derive(PartialEq)]
pub(crate) struct LeaderCheck(Option<(PathBuf, String)>);

impl LeaderCheck {
    pub(crate) fn outside(cwd: &Path) -> Option<Self> {
        let Some(session) = env::var_os("MORU_SESSION_ID") else {
            return Some(Self(None));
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
            let id = owner
                .get("sessionId")?
                .as_str()?
                .trim_matches(PythonText::whitespace);
            if owner.get("schema")?.as_u64()? != 1
                || owner.get("kind")? != "leader"
                || owner.get("state")? != "running"
                || id.is_empty()
                || id == session
            {
                return None;
            }
            return Some(Self(Some((path, text))));
        }
        Some(Self(None))
    }

    pub(crate) fn confirm(&self, cwd: &Path) -> Option<()> {
        (Self::outside(cwd)? == *self).then_some(())
    }
}
