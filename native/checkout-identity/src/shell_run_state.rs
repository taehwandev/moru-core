//! owner: shell-run status records; allowed imports: atomic sibling I/O,
//! UTC clock and JSON; forbidden imports: child process control and notifications;
//! callers/tests: shell-run phase command and shell-run fixtures; verification: locked atomic updates and modes.

use crate::{atomic_sibling::AtomicSibling, overhead_clock::OverheadClock};
use serde_json::{json, Value};
use std::{
    ffi::CString,
    fs::File,
    io::{self, Read},
    os::fd::AsRawFd,
    path::Path,
    time::SystemTime,
};

pub(crate) struct ShellRunState {
    directory: File,
}

impl ShellRunState {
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
            directory: AtomicSibling::open_directory_result(folder)?,
        })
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
        self.write(record)
    }

    fn write(&self, mut record: Value) -> io::Result<()> {
        record["updatedAt"] = json!(now()?);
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
