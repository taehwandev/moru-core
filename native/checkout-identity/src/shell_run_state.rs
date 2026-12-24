//! owner: shell-run status and private log storage; allowed imports: atomic sibling I/O,
//! UTC clock and JSON; forbidden imports: child process control and notifications;
//! callers/tests: shell-run supervisor and shell-run fixtures; verification: locked atomic updates and modes.

use crate::{atomic_sibling::AtomicSibling, overhead_clock::OverheadClock};
use serde_json::{json, Value};
use std::{
    ffi::CString,
    fs::File,
    io::{self, Read},
    os::fd::AsRawFd,
    path::{Path, PathBuf},
    time::SystemTime,
};

pub(crate) struct ShellRunState {
    pub(crate) folder: PathBuf,
    directory: File,
}

impl ShellRunState {
    pub(crate) fn create(project: &Path) -> io::Result<Self> {
        let project = project.canonicalize()?;
        let parent = project.join(".moru/shell-runs");
        let mut root = AtomicSibling::open_directory_result(&project)?;
        // Creation is confined to the existing project, even during retirement.
        for name in [c".moru", c"shell-runs"] {
            if unsafe { libc::mkdirat(root.as_raw_fd(), name.as_ptr(), 0o700) } < 0 {
                let error = io::Error::last_os_error();
                if error.kind() != io::ErrorKind::AlreadyExists {
                    return Err(error);
                }
            }
            root = AtomicSibling::open_relative_result(
                &root,
                name,
                libc::O_RDONLY | libc::O_DIRECTORY,
            )?;
        }
        let name = nonce()?;
        let c_name = CString::new(name.as_str()).map_err(io::Error::other)?;
        if unsafe { libc::mkdirat(root.as_raw_fd(), c_name.as_ptr(), 0o700) } < 0 {
            return Err(io::Error::last_os_error());
        }
        let directory = AtomicSibling::open_relative_result(
            &root,
            &c_name,
            libc::O_RDONLY | libc::O_DIRECTORY,
        )?;
        let folder = parent.join(name);
        use std::os::unix::fs::MetadataExt;
        let current = AtomicSibling::open_directory_result(&folder)?.metadata()?;
        let opened = directory.metadata()?;
        if (current.dev(), current.ino()) != (opened.dev(), opened.ino()) {
            return Err(invalid());
        }
        Ok(Self { folder, directory })
    }

    pub(crate) fn open(folder: &Path) -> io::Result<Self> {
        let name = folder
            .file_name()
            .and_then(|name| name.to_str())
            .ok_or_else(invalid)?;
        if name.len() != 32
            || !name
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
            || !folder
                .parent()
                .is_some_and(|p| p.ends_with(".moru/shell-runs"))
            || folder.canonicalize()? != folder
        {
            return Err(invalid());
        }
        Ok(Self {
            folder: folder.into(),
            directory: AtomicSibling::open_directory_result(folder)?,
        })
    }

    pub(crate) fn watch_owner(&self, owner: i32) -> impl FnMut() -> io::Result<bool> + '_ {
        self.watch_status(move |data| {
            let status: Value = serde_json::from_slice(data)?;
            Ok(
                status.get("ownerPid").and_then(Value::as_i64) == Some(i64::from(owner))
                    && matches!(
                        status.get("state").and_then(Value::as_str),
                        Some("starting" | "running")
                    ),
            )
        })
    }

    // The caller stops on any error or inactive result. Only the successful
    // decode belongs to this wait, never the file, directory or PID checks.
    fn watch_status<'a>(
        &'a self,
        mut active: impl FnMut(&[u8]) -> io::Result<bool> + 'a,
    ) -> impl FnMut() -> io::Result<bool> + 'a {
        let mut verified = Vec::new();
        let mut data = Vec::new();
        move || {
            data.clear();
            if !self.read_wait_status(&mut data)? {
                return Ok(false);
            }
            if !verified.is_empty() && data == verified {
                return Ok(true);
            }
            if !active(&data)? {
                return Ok(false);
            }
            std::mem::swap(&mut verified, &mut data);
            Ok(true)
        }
    }

    fn read_wait_status(&self, data: &mut Vec<u8>) -> io::Result<bool> {
        use std::os::unix::fs::MetadataExt;
        let visible = AtomicSibling::open_directory_result(&self.folder)?.metadata()?;
        let held = self.directory.metadata()?;
        if (visible.dev(), visible.ino()) != (held.dev(), held.ino()) {
            return Ok(false);
        }
        // A wait must not create the writer's lock or touch the log.
        let file =
            AtomicSibling::open_relative_result(&self.directory, c"status.json", libc::O_RDONLY)?;
        let meta = file.metadata()?;
        if !meta.is_file() || meta.len() > 262_144 {
            return Err(invalid());
        }
        file.take(262_145).read_to_end(data)?;
        if data.len() > 262_144 {
            return Err(invalid());
        }
        Ok(true)
    }

    pub(crate) fn initialize(&self, name: &str) -> io::Result<File> {
        let flags = libc::O_CREAT | libc::O_EXCL | libc::O_WRONLY;
        let log =
            AtomicSibling::open_relative_with_mode(&self.directory, c"output.log", flags, 0o600)?;
        let started = now()?;
        self.write(
            json!({"name": name, "state": "starting", "startedAt": started, "updatedAt": started,
                          "log": "output.log", "ownerPid": std::process::id()}),
        )?;
        Ok(log)
    }

    pub(crate) fn update(&self, fields: Value) -> io::Result<()> {
        let lock = AtomicSibling::open_relative_with_mode(
            &self.directory,
            c".status.json.lock",
            libc::O_CREAT | libc::O_RDWR,
            0o600,
        )?;
        if !lock.metadata()?.is_file() {
            return Err(invalid());
        }
        if unsafe { libc::flock(lock.as_raw_fd(), libc::LOCK_EX) } < 0 {
            return Err(io::Error::last_os_error());
        }
        let file =
            AtomicSibling::open_relative_result(&self.directory, c"status.json", libc::O_RDONLY)?;
        if !file.metadata()?.is_file() {
            return Err(invalid());
        }
        let mut data = Vec::new();
        file.take(262_145).read_to_end(&mut data)?;
        let mut record: Value = serde_json::from_slice(&data)?;
        if data.len() > 262_144
            || !matches!(
                record.get("state").and_then(Value::as_str),
                Some("starting" | "running")
            )
        {
            return Err(io::Error::other("shell run is missing or already finished"));
        }
        record
            .as_object_mut()
            .ok_or_else(invalid)?
            .extend(fields.as_object().ok_or_else(invalid)?.clone());
        record["updatedAt"] = json!(now()?);
        self.write(record)
    }

    fn write(&self, record: Value) -> io::Result<()> {
        let temp =
            CString::new(format!(".status.json.{}.tmp", nonce()?)).map_err(io::Error::other)?;
        AtomicSibling::Private.replace(
            &self.directory,
            &temp,
            c"status.json",
            &serde_json::to_vec(&record)?,
        )?;
        AtomicSibling::open_relative_result(&self.directory, c"status.json", libc::O_RDWR)?
            .sync_all()
    }
}

fn invalid() -> io::Error {
    io::Error::from(io::ErrorKind::InvalidInput)
}

fn now() -> io::Result<String> {
    let seconds = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .map_err(io::Error::other)?
        .as_secs();
    OverheadClock::utc_seconds(seconds as f64)
        .map(|stamp| stamp.replace("+00:00", "Z"))
        .ok_or_else(invalid)
}

fn nonce() -> io::Result<String> {
    let mut bytes = [0; 16];
    File::open("/dev/urandom")?.read_exact(&mut bytes)?;
    Ok(bytes.iter().map(|b| format!("{b:02x}")).collect())
}

#[test]
fn shell_watch_reuses_only_identical_verified_bytes_in_one_wait() {
    use std::{cell::Cell, fs};
    let project = std::env::temp_dir().join(format!("moru-shell-watch-{}", nonce().unwrap()));
    fs::create_dir(&project).unwrap();
    let state = ShellRunState::create(&project).unwrap();
    let path = state.folder.join("status.json");
    let decodes = Cell::new(0);
    let decode = |bytes: &[u8]| -> io::Result<bool> {
        decodes.set(decodes.get() + 1);
        let row: Value = serde_json::from_slice(bytes)?;
        Ok(row["state"] == "running")
    };
    let mut poll = state.watch_status(decode);
    let initial = br#"{"ownerPid":11,"state":"running"}"#;
    fs::write(&path, initial).unwrap();
    assert!(poll().unwrap());
    assert!(poll().unwrap());
    assert_eq!(decodes.get(), 1);
    assert!(state.watch_status(decode)().unwrap());
    assert_eq!(decodes.get(), 2);
    let mut owner = state.watch_owner(11);
    assert!(owner().unwrap());
    fs::write(&path, br#"{"ownerPid":12,"state":"running"}"#).unwrap();
    assert!(poll().unwrap());
    assert_eq!(decodes.get(), 3);
    assert!(!owner().unwrap());
    fs::write(&path, vec![b'x'; initial.len()]).unwrap();
    assert!(poll().is_err());
    fs::write(&path, []).unwrap();
    assert!(state.watch_owner(11)().is_err());
    fs::remove_dir_all(project).unwrap();
}

#[test]
fn shell_watch_rechecks_the_directory_even_with_identical_bytes() {
    use std::fs;
    let project = std::env::temp_dir().join(format!("moru-shell-folder-{}", nonce().unwrap()));
    fs::create_dir(&project).unwrap();
    let state = ShellRunState::create(&project).unwrap();
    let path = state.folder.join("status.json");
    let bytes = br#"{"ownerPid":11,"state":"starting"}"#;
    fs::write(&path, bytes).unwrap();
    let mut owner = state.watch_owner(11);
    assert!(owner().unwrap());
    fs::rename(&state.folder, project.join("old")).unwrap();
    fs::create_dir(&state.folder).unwrap();
    fs::write(&path, bytes).unwrap();
    assert!(!owner().unwrap());
    fs::remove_dir_all(project).unwrap();
}

#[test]
fn shell_run_requires_existing_project_and_real_state_directories() {
    let project = std::env::temp_dir().join(format!("moru-shell-root-{}", nonce().unwrap()));
    assert!(ShellRunState::create(&project).is_err());
    assert!(!project.exists());
    std::fs::create_dir(&project).unwrap();
    std::os::unix::fs::symlink(&project, project.join(".moru")).unwrap();
    assert!(ShellRunState::create(&project).is_err());
    assert!(!project.join("shell-runs").exists());
    std::fs::remove_file(project.join(".moru")).unwrap();
    std::fs::remove_dir(project).unwrap();
}
