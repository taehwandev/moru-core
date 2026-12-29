//! owner: active Claude edit close; allowed imports: local locks, edit proof, Git snapshots, packet and atomic files;
//! forbidden imports: admission, resume, registry updates, Python after publication;
//! callers/tests: Claude post observer, test_native_claude_active;
//! verification: packet and recovery comparisons with Python under matching claims.
#[path = "claude_edit_checkpoint.rs"]
mod checkpoint;
#[path = "claude_post_claim.rs"]
mod claim;
#[path = "claude_post_git.rs"]
mod git;
#[path = "edit_claim_identity.rs"]
mod identity;
#[path = "claude_post_packet.rs"]
mod packet;
use crate::{
    atomic_sibling::AtomicSibling as Fs, callback_state::LocalState as State,
    python_json::Value as Event,
};
pub(crate) use checkpoint::Opening;
use claim::Claim;
use git::Snapshot;
use identity::Identity;
use sha2::{Digest, Sha256};
use std::{
    env,
    ffi::CString,
    fs::{self, File},
    io::{ErrorKind, Write},
    os::{
        fd::AsRawFd,
        unix::fs::{MetadataExt, OpenOptionsExt},
    },
    path::Path,
};

fn sha(s: &str) -> String {
    format!("{:x}", Sha256::digest(s.as_bytes()))
}
fn hex(s: &str, n: usize) -> bool {
    s.len() == n
        && s.bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}
fn absent(p: &Path) -> Option<()> {
    fs::symlink_metadata(p)
        .is_err_and(|e| e.kind() == ErrorKind::NotFound)
        .then_some(())
}

fn lock(p: &Path) -> Option<File> {
    acquire(p, false)
}

fn acquire(p: &Path, wait: bool) -> Option<File> {
    let f = fs::OpenOptions::new()
        .read(true)
        .append(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(p)
        .ok()?;
    let m = f.metadata().ok()?;
    let flags = if wait {
        libc::LOCK_EX
    } else {
        libc::LOCK_EX | libc::LOCK_NB
    };
    if !m.is_file() || m.nlink() != 1 || unsafe { libc::flock(f.as_raw_fd(), flags) } != 0 {
        return None;
    }
    if wait {
        let now = fs::symlink_metadata(p).ok()?;
        if (m.dev(), m.ino(), 1) != (now.dev(), now.ino(), now.nlink()) {
            return None;
        }
    }
    Some(f)
}

fn locks(root: &Path, wait: bool) -> Option<[File; 2]> {
    let state = root.join(".moru");
    State::safe_path(root, &state.join(".state.lock"))?;
    Some([
        acquire(&state.join(".state.lock.lock"), wait)?,
        acquire(&state.join(".run-registry.json.lock"), wait)?,
    ])
}

fn private(p: &Path, max: u64) -> Option<String> {
    let m = fs::symlink_metadata(p).ok()?;
    if !m.is_file()
        || m.nlink() != 1
        || m.mode() & 0o777 != 0o600
        || m.uid() != unsafe { libc::geteuid() }
    {
        return None;
    }
    State::read(p, max)
}

fn publish(
    dir: &File,
    temp: &CString,
    mut file: File,
    bytes: &[u8],
    baseline: bool,
    opening: bool,
) -> bool {
    let fd = dir.as_raw_fd();
    let target = if baseline {
        c".mutation-baseline.json"
    } else {
        c"continuation.json"
    };
    // Match os.fsync for the packet and directory. On Darwin sync_all can
    // request a full device flush through fcntl instead.
    let mut ok = file.write_all(bytes).is_ok()
        && (baseline || unsafe { libc::fsync(file.as_raw_fd()) } == 0);
    drop(file);
    if ok && baseline {
        let changed =
            unsafe { libc::fchmodat(fd, temp.as_ptr(), 0o600, libc::AT_SYMLINK_NOFOLLOW) };
        ok = changed == 0 || !opening;
    }
    if !ok || unsafe { libc::renameat(fd, temp.as_ptr(), fd, target.as_ptr()) } != 0 {
        unsafe { libc::unlinkat(fd, temp.as_ptr(), 0) };
        return false;
    }
    baseline || unsafe { libc::fsync(fd) == 0 } || !opening
}

#[cfg(target_os = "macos")]
fn sibling(name: &str) -> Option<CString> {
    let mut uuid = [0u8; 16];
    unsafe {
        libc::arc4random_buf(uuid.as_mut_ptr().cast(), 16);
    }
    uuid[6] = uuid[6] & 15 | 64;
    uuid[8] = uuid[8] & 63 | 128;
    CString::new(format!("{name}.{:032x}.tmp", u128::from_be_bytes(uuid))).ok()
}
#[cfg(not(target_os = "macos"))]
fn sibling(_: &str) -> Option<CString> {
    None
}

fn adopted_dir(
    root: &Path,
    session: &str,
    evidence: &std::ffi::OsStr,
) -> Option<std::path::PathBuf> {
    let id = env::var("MORU_CORE_RUN_ID").ok()?;
    if !hex(&id, 32) || env::var("MORU_SUB_RUN_SESSION_ID").ok()? != session {
        return None;
    }
    let dir = root.join(".moru/runs").join(id);
    (evidence == dir.join("preflight.json").as_os_str()).then_some(dir)
}

pub(super) fn close(event: &Event, session: &str, current: impl FnOnce() -> bool) -> Option<bool> {
    let cwd = Path::new(event.get("cwd")?.as_str()?);
    let root = super::project_root(cwd)?;
    let adopted = env::var_os("MORU_SUB_RUN_EVIDENCE");
    let dir = if let Some(evidence) = &adopted {
        adopted_dir(&root, session, evidence)?
    } else {
        match super::bound_run(&root, session)? {
            Some(dir) => dir,
            None => return super::idle::unbound(event, session, current),
        }
    };
    let id = dir.file_name()?.to_str()?;
    if !hex(id, 32)
        || session.len() > 128
        || !session
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
        || cwd.as_os_str() != root.as_os_str()
        || env::current_dir().ok()? != root
        || env::vars_os().any(|(key, _)| {
            matches!(
                key.to_str(),
                Some("GIT_DIR" | "GIT_WORK_TREE" | "GIT_COMMON_DIR" | "GIT_INDEX_FILE")
            ) || key.to_string_lossy().starts_with("GIT_TRACE")
        })
        || !current()
    {
        return None;
    }
    let file = dir.join("continuation.json");
    let sidecar = dir.join(".mutation-baseline.json");
    let ledger = dir.join("gate-evidence.json");
    let opening = {
        let _pair = locks(&root, false)?;
        Claim::read(&root, &dir, session, event)?
    };
    let _adopt = if adopted.is_some() {
        Some(lock(&dir.join(".sub-run-owner.claim.lock"))?)
    } else {
        None
    };
    Snapshot::ignored(&root, &file)?;
    let _transaction = lock(&dir.join(".checkpoint-transaction.lock"))?;
    {
        let _pair = locks(&root, false)?;
        if opening != Claim::read(&root, &dir, session, event)? {
            return None;
        }
    }
    Snapshot::ignored_set(&root, &dir, true)?;
    let raw = private(&file, 24576)?;
    let target = Path::new(event.get("tool_input")?.get("file_path")?.as_str()?);
    let relative = target.strip_prefix(&root).ok()?.to_str()?;
    let close = packet::Close::parse(&raw, &opening.pre, id, event, relative)?;
    let targets = close
        .paths
        .iter()
        .map(|name| root.join(name))
        .collect::<Vec<_>>();
    let observe = || {
        targets
            .iter()
            .map(|p| {
                State::safe_path(&root, p)?;
                Identity::stamp(p)
            })
            .collect::<Option<Vec<_>>>()
    };
    let stamps = observe()?;
    let baseline = private(&sidecar, 2097152)?;
    let (snapshot, shared) = Snapshot::pair(&root, &opening.rules)?;
    if snapshot.facts["head"] != opening.head.oid.trim_end()
        || shared["head"] != opening.shared.oid.trim_end()
    {
        return None;
    }
    Identity::single(&ledger)?;
    let gates = State::read(&ledger, 1048576)?;
    let (out, kept) = close.finish(&baseline, &snapshot, shared, &opening.pre, &gates)?;
    let check_baseline = || {
        Snapshot::ignored(&root, &sidecar)?;
        (private(&sidecar, 2097152)? == baseline).then_some(())
    };
    check_baseline()?;
    snapshot.confirm(&root)?;
    if kept.is_some() {
        check_baseline()?;
    }
    let _pair = locks(&root, false)?;
    if opening != Claim::read(&root, &dir, session, event)? {
        return None;
    }
    Snapshot::ignored_set(&root, &dir, kept.is_some())?;
    if private(&file, 24576)? != raw {
        return None;
    }
    let directory = Fs::open_directory(&dir)?;
    let m = directory.metadata().ok()?;
    if m.mode() & 0o777 != 0o700 || m.uid() != unsafe { libc::geteuid() } {
        return None;
    }
    let stable = |expected: Option<&str>| {
        let end = fs::symlink_metadata(&dir).ok()?;
        (end.dev() == m.dev()
            && end.ino() == m.ino()
            && end.mode() == m.mode()
            && end.uid() == m.uid()
            && private(&sidecar, 2097152)? == expected.unwrap_or(&baseline)
            && private(&file, 24576)? == raw
            && State::read(&ledger, 1048576)? == gates
            && observe()? == stamps
            && opening == Claim::read(&root, &dir, session, event)?)
        .then_some(())
    };
    install(&root, &dir, directory, out, kept, stable, false)
}

fn install(
    root: &Path,
    dir: &Path,
    mut directory: File,
    out: String,
    kept: Option<String>,
    stable: impl Fn(Option<&str>) -> Option<()>,
    opening: bool,
) -> Option<bool> {
    // Post observers stop on interruption. Only the pre-tool opening
    // can retry the original event from a Python interruption boundary.
    let interrupted = (!opening).then_some(true);
    let tmp = sibling(".continuation.json")?;
    absent(&dir.join(tmp.to_str().ok()?))?;
    let flags = libc::O_WRONLY | libc::O_CREAT | libc::O_EXCL;
    if let Some(text) = &kept {
        let name = sibling(".mutation-baseline.json")?;
        stable(None)?;
        let temp = Fs::open_relative(&directory, &name, flags)?;
        // Python reopens the directory and asks Git again *after* replacing
        // the baseline. An interrupted write can leave a newer orphan.
        if !publish(&directory, &name, temp, text.as_bytes(), true, opening) {
            return interrupted;
        }
        let Some(reopened) = Fs::open_directory(dir) else {
            return interrupted;
        };
        if opening {
            let a = directory.metadata().ok()?;
            let b = reopened.metadata().ok()?;
            if (a.dev(), a.ino()) != (b.dev(), b.ino()) {
                return None;
            }
            stable(Some(text))?;
            if unsafe { libc::fchmod(reopened.as_raw_fd(), 0o700) } != 0 {
                return None;
            }
        }
        directory = reopened;
        if Snapshot::ignored_set(root, dir, false)
            .and_then(|_| stable(Some(text)))
            .is_none()
        {
            return interrupted;
        }
    } else {
        Snapshot::ignored_set(root, dir, false)?;
        stable(None)?;
    }
    let Ok(temp) = Fs::open_relative_with_mode(&directory, &tmp, flags, 0o600) else {
        return kept.and(interrupted);
    };
    if !publish(&directory, &tmp, temp, out.as_bytes(), false, opening) {
        return interrupted;
    }
    if kept.is_none() {
        unsafe {
            libc::unlinkat(
                directory.as_raw_fd(),
                c".mutation-baseline.json".as_ptr(),
                0,
            )
        };
    }
    Some(true)
}
