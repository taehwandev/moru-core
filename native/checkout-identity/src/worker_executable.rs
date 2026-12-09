//! Owner: executable-file discovery for local worker and launcher probes.
//! Allowed imports: std and libc. Forbidden: execution, writes and provider calls.
//! Callers/tests: app-worker and managed-worker completion probes. Verification:
//! regular file and execute access checks with real credentials.

use std::{ffi::CString, fs, io::ErrorKind, os::unix::ffi::OsStrExt, path::Path};

pub(super) fn executable(path: &Path) -> Option<bool> {
    let metadata = match fs::metadata(path) {
        Ok(metadata) => metadata,
        Err(error) if error.kind() == ErrorKind::NotFound => return Some(false),
        Err(_) => return None,
    };
    if !metadata.is_file() {
        return Some(false);
    }
    let name = CString::new(path.as_os_str().as_bytes()).ok()?;
    // Access checks use the same real credentials as the Python reference.
    Some(unsafe { libc::access(name.as_ptr(), libc::X_OK) } == 0)
}
