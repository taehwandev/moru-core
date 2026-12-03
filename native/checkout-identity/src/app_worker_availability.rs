//! Owner: app worker executable availability. Allowed imports: std, libc, serde_json.
//! Forbidden: spawning helpers, opening app sessions, state writes or lifecycle policy.
//! Callers/tests: completion probe dispatch, test_agent_app_worker, local Rust fixtures.
//! Verification: candidate order, regular executable files, and Python decline.

use serde_json::{json, Value};
use std::{ffi::CString, fs, io::ErrorKind, os::unix::ffi::OsStrExt, path::Path};

pub(crate) fn availability(payload: &Value) -> Option<Value> {
    let candidates = payload.get("candidates")?.as_array()?;
    if !(1..=2).contains(&candidates.len()) {
        return None;
    }
    for candidate in candidates {
        let path = Path::new(candidate.as_str()?);
        if !path.is_absolute() {
            continue;
        }
        let metadata = match fs::metadata(path) {
            Ok(metadata) => metadata,
            Err(error) if error.kind() == ErrorKind::NotFound => continue,
            Err(_) => return None,
        };
        if metadata.is_file() {
            let name = CString::new(path.as_os_str().as_bytes()).ok()?;
            // access(X_OK) matches the reference check using real credentials.
            if unsafe { libc::access(name.as_ptr(), libc::X_OK) } == 0 {
                return Some(json!({"available": true}));
            }
        }
    }
    Some(json!({"available": false}))
}
