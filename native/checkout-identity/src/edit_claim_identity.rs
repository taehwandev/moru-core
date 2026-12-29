//! owner: edit callback process and checkout identity; allowed imports: local state, Darwin PID, std, serde_json;
//! forbidden imports: subprocesses, writes and adoption; callers/tests: adopted patches and active edit closes;
//! verification: native edit parity, branch, owner and birth-token changes.
use super::{absent, State};
use crate::overhead_stamp::OverheadStamp;
use serde_json::{json, Value};
use std::{fs, os::unix::fs::MetadataExt, path::Path};

#[derive(PartialEq)]
pub(super) struct Identity {
    head: String,
    pub(super) oid: String,
    observed: Vec<Option<[i128; 5]>>,
}

impl Identity {
    // Supplemental race witnesses only. Never answer a Git question from
    // these stats, even when both ends of the transaction match.
    pub(super) fn stamp(path: &Path) -> Option<[i128; 5]> {
        Self::single(path)?;
        let m = fs::symlink_metadata(path).ok()?;
        Some([
            m.dev() as i128,
            m.ino() as i128,
            m.ctime() as i128,
            m.ctime_nsec() as i128,
            m.size() as i128,
        ])
    }

    pub(super) fn adopted(
        root: &Path,
        runtime: &str,
        session: &str,
        marker: &Value,
        claim: &Value,
    ) -> Option<()> {
        let at = claim["at"].as_str()?;
        (marker
            == &json!({"schema":1,"runtime":runtime,"placeholderSessionId":session,
                            "workDir":root,"rebind":false})
            && claim.as_object()?.len() == 2
            && claim["sessionId"] == session
            && at.ends_with("+00:00")
            && OverheadStamp::parse(at)??.iso == at)
            .then_some(())
    }

    // Match agent_run_owner's runtime ancestor, including the session leader
    // fallback for a worker launched under a shell. Missing evidence cannot match.
    #[cfg(target_os = "macos")]
    pub(super) fn owner() -> Option<Value> {
        use crate::darwin_process::DarwinParent;
        let runtime = |s: &str| {
            matches!(s, "codex" | "claude" | "agy" | "agy-real" | "grok" | "muse")
                || s.starts_with("grok-linux")
                || s.starts_with("grok-macos")
                || s.starts_with("muse-bin-")
        };
        let leader = unsafe { libc::getsid(0) };
        if leader <= 1 {
            return None;
        }
        let (parent, name, birth) = DarwinParent::runtime_info(leader)?;
        if runtime(&name) {
            return Some(json!({"pid":leader,"start_token":birth}));
        }
        let mut pid = if unsafe { libc::getpid() } == leader {
            leader
        } else {
            unsafe { libc::getppid() }
        };
        for _ in 0..32 {
            if pid <= 1 || pid == leader {
                break;
            }
            let (next, name, birth) = DarwinParent::runtime_info(pid)?;
            if runtime(&name) {
                return Some(json!({"pid":pid,"start_token":birth}));
            }
            pid = next;
        }
        let anchor = if parent == 1 { leader } else { parent };
        Some(json!({"pid":anchor,"start_token":DarwinParent::runtime_info(anchor)?.2}))
    }

    #[cfg(not(target_os = "macos"))]
    pub(super) fn owner() -> Option<Value> {
        None
    }

    pub(super) fn single(file: &Path) -> Option<()> {
        let meta = fs::symlink_metadata(file).ok()?;
        (meta.is_file() && meta.nlink() == 1).then_some(())
    }

    // Only accept a born, loose branch. No Git state is reused across callbacks.
    pub(super) fn branch(root: &Path) -> Option<Self> {
        for key in [
            "GIT_INDEX_FILE",
            "GIT_CONFIG_COUNT",
            "GIT_CONFIG_PARAMETERS",
            "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES",
            "GIT_NAMESPACE",
        ] {
            if std::env::var_os(key).is_some() {
                return None;
            }
        }
        let marker = root.join(".git");
        let (git, common) = if fs::symlink_metadata(&marker).ok()?.is_dir() {
            absent(&marker.join("commondir"))?;
            (marker.clone(), marker)
        } else {
            let text = State::read(&marker, 4096)?;
            let git = Path::new(text.strip_prefix("gitdir: ")?.trim_end());
            if !git.is_absolute()
                || git.canonicalize().ok()?.as_os_str() != git.as_os_str()
                || git.parent()?.file_name()? != "worktrees"
                || git.parent()?.parent()?.file_name()? != ".git"
                || State::read(&git.join("gitdir"), 4096)?.trim_end() != marker.to_str()?
                || State::read(&git.join("commondir"), 64)?.trim_end() != "../.."
            {
                return None;
            }
            (git.to_owned(), git.parent()?.parent()?.to_owned())
        };
        absent(&root.join(".gitmodules"))?;
        if !fs::symlink_metadata(common.join("objects")).ok()?.is_dir() {
            return None;
        }
        for path in [&git, &common] {
            absent(&path.join("info/sparse-checkout"))?;
            absent(&path.join("config.worktree"))?;
            absent(&path.join("index.lock"))?;
        }
        let head = State::read(&git.join("HEAD"), 1024)?;
        let name = head.trim_end().strip_prefix("ref: refs/heads/")?;
        if !name.split('/').all(|p| {
            !p.is_empty()
                && p.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
        }) {
            return None;
        }
        let path = common.join("refs/heads").join(name);
        State::safe_path(&common, &path)?;
        Self::single(&path)?;
        let oid = State::read(&path, 128)?;
        let hex = oid.trim_end();
        if !(hex.len() == 40
            && hex.bytes().all(|b| b.is_ascii_hexdigit())
            && hex.bytes().any(|b| b != b'0'))
        {
            return None;
        }
        let mut observed = Vec::new();
        for p in [
            git.join("HEAD"),
            git.join("index"),
            path,
            common.join("info/exclude"),
            common.join("config"),
            root.join(".gitignore"),
        ] {
            State::safe_path(if p.starts_with(root) { root } else { &common }, &p)?;
            observed.push(if absent(&p).is_some() {
                None
            } else {
                Some(Self::stamp(&p)?)
            });
        }
        Some(Self {
            head,
            oid,
            observed,
        })
    }
}
