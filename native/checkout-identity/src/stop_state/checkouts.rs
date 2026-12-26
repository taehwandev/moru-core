//! owner: registered checkout discovery for Stop; allowed imports: std and callback state;
//! forbidden imports: subprocesses, writes and policy transitions;
//! callers/tests: StopState and test_native_stop; verification: linked checkout parity and malformed backlinks.
use super::{missing, State};
use std::{
    fs,
    path::{Path, PathBuf},
};

pub(super) struct Checkouts;

impl Checkouts {
    // Match agent_repository_checkouts._fast_worktree_roots only on the
    // conventional absolute, reciprocal Git layout. Never truncate the peer list.
    pub(super) fn entries(common: &Path) -> Option<Vec<PathBuf>> {
        let mut entries = Vec::new();
        let directory = common.join("worktrees");
        if State::absent_dir(common)? || State::absent_dir(&directory)? {
            return Some(entries);
        }
        for entry in fs::read_dir(directory).ok()? {
            let entry = entry.ok()?;
            if entries.len() >= 64 || !entry.file_type().ok()?.is_dir() {
                return None;
            }
            entries.push(entry.path());
        }
        Some(entries)
    }

    pub(super) fn registered(root: &Path) -> Option<Vec<PathBuf>> {
        let marker = root.join(".git");
        let common = if fs::symlink_metadata(&marker).ok()?.is_dir() {
            marker.clone()
        } else {
            let admin = pointer(&marker, "gitdir: ")?;
            let directory = admin.parent()?;
            if directory.file_name()? != "worktrees" {
                return None;
            }
            directory.parent()?.to_owned()
        };
        if common.file_name()? != ".git"
            || !fs::symlink_metadata(common.join("HEAD")).ok()?.is_file()
        {
            return None;
        }
        let mut roots = vec![common.parent()?.to_owned()];
        for entry in Self::entries(&common)? {
            let git = pointer(&entry.join("gitdir"), "")?;
            if git.file_name()? != ".git"
                || pointer(&git, "gitdir: ")? != entry
                || State::read(&entry.join("commondir"), 64)?.trim_end_matches('\n') != "../.."
            {
                return None;
            }
            roots.push(git.parent()?.to_owned());
        }
        if !roots.iter().any(|path| path == root) {
            return None;
        }
        let mut peers = Vec::new();
        for path in roots {
            if path != root {
                let registry = path.join(".moru/run-registry.json");
                State::safe_path(&path, &registry)?;
                if !missing(&registry)? {
                    peers.push(path);
                }
            }
        }
        peers.sort();
        Some(peers)
    }
}

fn pointer(file: &Path, prefix: &str) -> Option<PathBuf> {
    let text = State::read(file, 4096)?;
    let raw = text
        .strip_suffix('\n')
        .unwrap_or(&text)
        .strip_prefix(prefix)?;
    let path = Path::new(raw);
    if !path.is_absolute()
        || raw.trim() != raw
        || raw.chars().any(char::is_control)
        || path.canonicalize().ok()?.as_os_str() != path.as_os_str()
    {
        return None;
    }
    Some(path.to_owned())
}
