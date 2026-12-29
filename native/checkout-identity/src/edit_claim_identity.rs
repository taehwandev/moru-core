//! owner: edit callback process and checkout identity; allowed imports: local state, Darwin PID, std, serde_json;
//! forbidden imports: subprocesses, writes and adoption; callers/tests: adopted patches and active edit closes;
//! verification: native edit parity, branch, owner and birth-token changes.
use super::{absent, State};
use crate::overhead_stamp::OverheadStamp;
use serde_json::{json, Value};
use std::{fs, os::unix::fs::MetadataExt, path::Path};

#[derive(PartialEq)]
pub(in super::super) struct Identity {
    head: String,
    pub(super) oid: String,
    observed: Vec<Option<[i128; 5]>>,
}

impl Identity {
    pub(in super::super) fn adopted_row<'a>(
        root: &Path,
        id: &str,
        rows: &'a [Value],
    ) -> Option<&'a Value> {
        use sha2::{Digest, Sha256};
        let sha = |s: &str| format!("{:x}", Sha256::digest(s.as_bytes()));
        let project = sha(root.to_str()?);
        if rows.len() > 512 {
            return None;
        }
        let mut seen = std::collections::HashSet::new();
        let mut selected = None;
        for row in rows {
            let rid = row["run_id"].as_str()?;
            if rid.len() != 32
                || !rid.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
                || !seen.insert(rid)
                || row["project_id"] != project
                || row["evidence_name"] != "preflight.json"
                || row["evidence_key"] != sha(&format!(".moru/runs/{rid}/preflight.json"))
            {
                return None;
            }
            if rid == id {
                selected = Some(row);
            } else if !matches!(row["state"].as_str()?, "completed" | "cancelled" | "failed") {
                return None;
            }
        }
        let row = selected?;
        if row["state"] != "running"
            || row["resume_generation"] != 1
            || row["owner"] != Self::owner()?
        {
            return None;
        }
        Some(row)
    }

    // Caller holds project, then registry. Prove each live binding, but only
    // return the selected row. Peers may advance between observations.
    pub(in super::super) fn interactive<'a>(
        root: &Path,
        rows: &'a [Value],
        runtime: &str,
        session: &str,
    ) -> Option<&'a Value> {
        use sha2::{Digest, Sha256};
        use std::{collections::HashSet, env};
        let hash = |s: &str| format!("{:x}", Sha256::digest(s.as_bytes()));
        Self::single(&root.join(".moru/run-registry.json"))?;
        if rows.len() > 512
            || env::current_dir().ok()? != root
            || env::vars_os().any(|(key, _)| {
                let key = key.to_string_lossy();
                key.starts_with("MORU_SUB_RUN")
                    || key.starts_with("MORU_WORKER_")
                    || key == "MORU_CORE_RUN_ID"
            })
        {
            return None;
        }
        let mut ids = HashSet::new();
        let mut keys = HashSet::new();
        let mut selected = None;
        let mut remaining = 8 * 1024 * 1024;
        for row in rows {
            let id = row["run_id"].as_str()?;
            if !ids.insert(id) || !keys.insert(row["evidence_key"].as_str()?) {
                return None;
            }
            match row["state"].as_str()? {
                "completed" | "cancelled" | "failed" | "interrupted" | "blocked"
                | "reconcile_required" => continue,
                "running" | "resuming" | "paused" => {}
                _ => return None,
            }
            let relative = format!(".moru/runs/{id}/preflight.json");
            if id.len() != 32
                || !id.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
                || row["project_id"] != hash(root.to_str()?)
                || row["evidence_name"] != "preflight.json"
                || row["evidence_key"] != hash(&relative)
            {
                return None;
            }
            let file = root.join(relative);
            State::safe_path(root, &file)?;
            Self::single(&file)?;
            let raw = State::read(&file, remaining.min(1048576))?;
            remaining -= raw.len() as u64;
            let pre: Value = serde_json::from_str(&raw).ok()?;
            let bound = &pre["runtime_session"];
            let other = bound["session_id"].as_str()?;
            let generation = row["resume_generation"].as_u64()?;
            if pre["project"] != root.to_str()?
                || pre["agent_run_id"] != id
                || other.trim().is_empty()
                || bound["runtime"].as_str()?.trim().is_empty()
                || bound
                    .get("resume_generation")
                    .map_or(generation != 0, |v| v != generation)
            {
                return None;
            }
            if other == session {
                if bound["runtime"] != runtime
                    || selected.is_some()
                    || row["state"] != "running"
                    || row["owner"] != Self::owner()?
                    || pre.get("sub_run_rebind").is_some()
                    || row.get("hq_run_id").is_some()
                {
                    return None;
                }
                for marker in [
                    "sub-run-binding.json",
                    "sub-run-owner.claim",
                    "sub-run-rebind.claim",
                    ".checkpoint-transaction",
                ] {
                    absent(&file.parent()?.join(marker))?;
                }
                selected = Some(row);
            }
        }
        selected
    }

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
        (marker
            == &json!({"schema":1,"runtime":runtime,"placeholderSessionId":session,
                            "workDir":root,"rebind":false}))
            .then_some(())?;
        Self::receipt(session, claim)
    }

    pub(super) fn receipt(session: &str, claim: &Value) -> Option<()> {
        let at = claim["at"].as_str()?;
        (claim.as_object()?.len() == 2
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
