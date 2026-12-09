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
        let moru = project.canonicalize()?.join(".moru");
        let parent = moru.join("shell-runs");
        for root in [&moru, &parent] {
            AtomicSibling::open_or_create_directory(root, 0o700).ok_or_else(invalid)??;
        }
        let root = AtomicSibling::open_directory_result(&parent)?;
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
        Ok(Self {
            folder: parent.join(name),
            directory,
        })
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
