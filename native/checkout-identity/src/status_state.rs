//! Status reads with Python's project/file lock order.
//! Owner: status-state I/O. Allowed: LocalState, PythonJson, std/libc.
//! Forbidden: registry/scheduler mutations and policy decisions.
//! Callers/tests: StatusProcess; native status parity/contention/transport tests.
//! Verification: existing writable locks, bounded JSON and conservative fallback.
use crate::{
    callback_state::LocalState as State,
    discovery_fs::DiscoveryFs,
    python_json::{InputDiagnostic, PythonJson, Value},
};
use std::{
    fs::{self, File},
    os::{fd::AsRawFd, unix::fs::OpenOptionsExt},
    path::Path,
};

pub(crate) struct StatusState;

impl StatusState {
    pub(crate) fn read(project: &Path) -> Option<[Value; 3]> {
        Self::read_with_locks(project, false)
    }

    pub(crate) fn read_cli(project: &Path) -> Option<[Value; 3]> {
        Self::read_with_locks(project, true)
    }

    fn read_with_locks(project: &Path, create: bool) -> Option<[Value; 3]> {
        let local = project.join(".moru");
        let (local, create) = if create
            && fs::symlink_metadata(&local).is_ok_and(|meta| meta.file_type().is_symlink())
        {
            // A linked state directory can be read under its existing locks
            // when its resolved location still belongs to this project.
            let resolved = DiscoveryFs::resolve(&local)?;
            if resolved == project || !resolved.starts_with(project) {
                return None;
            }
            (resolved, false)
        } else {
            (local, create)
        };
        State::safe_path(project, &local.join(".state.lock"))?;
        if create {
            match fs::create_dir(&local) {
                Ok(()) => {}
                Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => {}
                Err(_) => return None,
            }
        }
        let _project_lock = lock(&local.join(".state.lock.lock"), create)?;
        let read = |name: &str| {
            let path = local.join(name);
            State::safe_path(project, &path)?;
            let _file_lock = lock(&local.join(format!(".{name}.lock")), create)?;
            match fs::symlink_metadata(&path) {
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => Some(Value::Null),
                Ok(meta) if meta.is_file() && !meta.file_type().is_symlink() => {
                    match PythonJson::parse_with_diagnostic(
                        &State::read(&path, 1_048_576)?,
                        None,
                        None,
                    ) {
                        Ok(Some(value)) => Some(value),
                        Err(InputDiagnostic::Syntax(_)) => Some(Value::Null),
                        _ => None,
                    }
                }
                _ => None,
            }
        };
        Some([
            read("run-registry.json")?,
            read("scheduler.json")?,
            read("events.json")?,
        ])
    }
}

fn lock(path: &Path, create: bool) -> Option<File> {
    let file = fs::OpenOptions::new()
        .read(true)
        .append(true)
        .create(create)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
        .ok()?;
    if !file.metadata().ok()?.is_file() {
        return None;
    }
    (unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } == 0).then_some(file)
}
