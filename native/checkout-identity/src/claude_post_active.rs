//! owner: active single-operation Claude edit close; allowed imports: local locks, edit proof, Git snapshots, packet and atomic files;
//! forbidden imports: admission, resume, registry updates, Python after publication;
//! callers/tests: Claude post observer, test_native_claude_active;
//! verification: packet and recovery comparisons with Python under matching claims.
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
    let f = fs::OpenOptions::new()
        .read(true)
        .append(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(p)
        .ok()?;
    let m = f.metadata().ok()?;
    (m.is_file()
        && m.nlink() == 1
        && unsafe { libc::flock(f.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } == 0)
        .then_some(f)
}

fn locks(root: &Path) -> Option<[File; 2]> {
    let state = root.join(".moru");
    State::safe_path(root, &state.join(".state.lock"))?;
    Some([
        lock(&state.join(".state.lock.lock"))?,
        lock(&state.join(".run-registry.json.lock"))?,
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

fn publish(dir: File, temp: &CString, mut file: File, bytes: &[u8]) {
    let fd = dir.as_raw_fd();
    // A failed close is silent and leaves the baseline for reconciliation.
    let ok = file.write_all(bytes).and_then(|_| file.sync_all()).is_ok();
    drop(file);
    if !ok || unsafe { libc::renameat(fd, temp.as_ptr(), fd, c"continuation.json".as_ptr()) } != 0 {
        unsafe { libc::unlinkat(fd, temp.as_ptr(), 0) };
        return;
    }
    let _ = dir.sync_all();
    unsafe { libc::unlinkat(fd, c".mutation-baseline.json".as_ptr(), 0) };
}

#[cfg(target_os = "macos")]
fn sibling() -> Option<CString> {
    let mut uuid = [0u8; 16];
    unsafe {
        libc::arc4random_buf(uuid.as_mut_ptr().cast(), 16);
    }
    uuid[6] = uuid[6] & 15 | 64;
    uuid[8] = uuid[8] & 63 | 128;
    CString::new(format!(
        ".continuation.json.{:032x}.tmp",
        u128::from_be_bytes(uuid)
    ))
    .ok()
}
#[cfg(not(target_os = "macos"))]
fn sibling() -> Option<CString> {
    None
}

pub(super) fn close(event: &Event, session: &str, current: impl FnOnce() -> bool) -> Option<bool> {
    let cwd = Path::new(event.get("cwd")?.as_str()?);
    let root = super::project_root(cwd)?;
    let id = env::var("MORU_CORE_RUN_ID").ok()?;
    let dir = root.join(".moru/runs").join(&id);
    if !hex(&id, 32)
        || session.len() > 128
        || !session
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
        || cwd.as_os_str() != root.as_os_str()
        || env::current_dir().ok()? != root
        || env::var("MORU_SUB_RUN_SESSION_ID").ok()? != session
        || env::var_os("MORU_SUB_RUN_EVIDENCE")? != dir.join("preflight.json").as_os_str()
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
        let _pair = locks(&root)?;
        Claim::read(&root, &dir, session, event)?
    };
    let _adopt = lock(&dir.join(".sub-run-owner.claim.lock"))?;
    Snapshot::ignored(&root, &file)?;
    let _transaction = lock(&dir.join(".checkpoint-transaction.lock"))?;
    {
        let _pair = locks(&root)?;
        if opening != Claim::read(&root, &dir, session, event)? {
            return None;
        }
    }
    Snapshot::ignored_set(&root, &dir, true)?;
    let raw = private(&file, 24576)?;
    let target = Path::new(event.get("tool_input")?.get("file_path")?.as_str()?);
    let relative = target.strip_prefix(&root).ok()?.to_str()?;
    let close = packet::Close::parse(&raw, &opening.pre, &id, event, relative)?;
    let baseline = private(&sidecar, 2097152)?;
    let (snapshot, shared) = Snapshot::pair(&root, &opening.rules)?;
    if snapshot.facts["head"] != opening.head.oid.trim_end()
        || shared["head"] != opening.shared.oid.trim_end()
    {
        return None;
    }
    Identity::single(&ledger)?;
    let gates = State::read(&ledger, 1048576)?;
    let out = close.finish(&baseline, &snapshot, shared, &opening.pre, &gates)?;
    Snapshot::ignored(&root, &sidecar)?;
    if private(&sidecar, 2097152)? != baseline {
        return None;
    }
    snapshot.confirm(&root)?;
    let _pair = locks(&root)?;
    if opening != Claim::read(&root, &dir, session, event)? {
        return None;
    }
    Snapshot::ignored_set(&root, &dir, false)?;
    if private(&file, 24576)? != raw {
        return None;
    }
    let directory = Fs::open_directory(&dir)?;
    let m = directory.metadata().ok()?;
    if m.mode() & 0o777 != 0o700 || m.uid() != unsafe { libc::geteuid() } {
        return None;
    }
    Snapshot::ignored_set(&root, &dir, false)?;
    let tmp = sibling()?;
    absent(&dir.join(tmp.to_str().ok()?))?;
    let end = fs::symlink_metadata(&dir).ok()?;
    if end.dev() != m.dev()
        || end.ino() != m.ino()
        || private(&sidecar, 2097152)? != baseline
        || private(&file, 24576)? != raw
        || State::read(&ledger, 1048576)? != gates
        || opening != Claim::read(&root, &dir, session, event)?
    {
        return None;
    }
    // An exclusive create failure has no effect. Nothing below a successful
    // open may decline to the backend, including a failed sync or rename.
    let temp = Fs::open_relative_with_mode(
        &directory,
        &tmp,
        libc::O_WRONLY | libc::O_CREAT | libc::O_EXCL,
        0o600,
    )
    .ok()?;
    publish(directory, &tmp, temp, out.as_bytes());
    Some(true)
}
