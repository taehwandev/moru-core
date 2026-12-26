//! owner: registered checkout discovery and bounded history reads; allowed imports: std, libc and callback state;
//! forbidden imports: subprocesses, writes and policy transitions;
//! callers/tests: StopState, test_native_stop_active and test_native_prompt_history; verification: history limits and path refusals.
use super::{missing, State};
use std::{
    fs,
    path::{Path, PathBuf},
};

pub(super) struct Checkouts;

impl Checkouts {
    pub(super) fn read_claim(root: &Path, path: &Path, remaining: &mut u64) -> Option<String> {
        let raw = Self::read_regular(root, path, (*remaining).min(1024 * 1024))?;
        *remaining -= raw.len() as u64;
        Some(raw)
    }

    // The caller has already validated the evidence key and every path component.
    // Keep the regular-file check before opening (including for FIFOs and devices).
    fn read_regular(root: &Path, path: &Path, limit: u64) -> Option<String> {
        #[cfg(target_os = "macos")]
        if let Some(regular) = regular_without_links(path) {
            use std::{io::Read, os::unix::fs::OpenOptionsExt};
            regular.then_some(())?;
            let file = fs::File::options()
                .read(true)
                // Darwin rejects combining O_NOFOLLOW_ANY (including the
                // leaf) with the leaf-only O_NOFOLLOW.
                .custom_flags(libc::O_NOFOLLOW_ANY | libc::O_NONBLOCK)
                .open(path)
                .ok()?;
            if !file.metadata().ok()?.is_file() {
                return None;
            }
            let mut raw = String::new();
            file.take(limit + 1).read_to_string(&mut raw).ok()?;
            return (raw.len() as u64 <= limit).then_some(raw);
        }
        State::safe_path(root, path.parent()?)?;
        if !fs::symlink_metadata(path).ok()?.is_file() {
            return None;
        }
        State::read(path, limit)
    }
}

// Darwin can reject symlinks in the entire path in one kernel lookup. A
// kernel without that flag uses the portable component walk.
// A successful lookup still requires an independent check at open time.
#[cfg(target_os = "macos")]
fn regular_without_links(path: &Path) -> Option<bool> {
    use std::{ffi::CString, os::unix::ffi::OsStrExt};
    // Darwin sys/fcntl.h. The pinned libc exposes only the open(2) equivalent.
    const AT_SYMLINK_NOFOLLOW_ANY: libc::c_int = 0x0800;
    let name = CString::new(path.as_os_str().as_bytes()).ok()?;
    let mut meta = std::mem::MaybeUninit::<libc::stat>::uninit();
    let flags = libc::AT_SYMLINK_NOFOLLOW | AT_SYMLINK_NOFOLLOW_ANY;
    // SAFETY: name is NUL terminated and a successful fstatat initializes meta.
    if unsafe { libc::fstatat(libc::AT_FDCWD, name.as_ptr(), meta.as_mut_ptr(), flags) } != 0 {
        return match std::io::Error::last_os_error().raw_os_error() {
            Some(libc::EINVAL | libc::ENOTSUP) => None,
            _ => Some(false),
        };
    }
    Some(unsafe { meta.assume_init() }.st_mode & libc::S_IFMT == libc::S_IFREG)
}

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
            if entries.len() >= 96 || !entry.file_type().ok()?.is_dir() {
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
            let git = absolute_pointer(&entry.join("gitdir"), "")?;
            if git.file_name()? != ".git"
                || State::read(&entry.join("commondir"), 64)?.trim_end_matches('\n') != "../.."
            {
                return None;
            }
            // _fast_worktree_roots skips absent checkout directories. A
            // missing .git alone proves nothing about publication receipts.
            // Both registration scans must still visit this entry.
            let checkout = git.parent()?;
            if missing(checkout)? {
                State::safe_path(Path::new("/"), checkout)?;
                continue;
            }
            if git.canonicalize().ok()?.as_os_str() != git.as_os_str()
                || pointer(&git, "gitdir: ")? != entry
            {
                return None;
            }
            roots.push(checkout.to_owned());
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
    let path = absolute_pointer(file, prefix)?;
    (path.canonicalize().ok()?.as_os_str() == path.as_os_str()).then_some(path)
}

fn absolute_pointer(file: &Path, prefix: &str) -> Option<PathBuf> {
    let text = State::read(file, 4096)?;
    let raw = text
        .strip_suffix('\n')
        .unwrap_or(&text)
        .strip_prefix(prefix)?;
    let path = Path::new(raw);
    if !path.is_absolute()
        || raw.trim() != raw
        || raw.chars().any(char::is_control)
        || raw.split('/').any(|part| matches!(part, "." | ".."))
    {
        return None;
    }
    Some(path.to_owned())
}
