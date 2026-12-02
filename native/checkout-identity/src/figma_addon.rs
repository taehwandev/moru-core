//! owner: checked installation of the standalone Figma extractor.
//! allowed imports: scratch directories, SHA-256 and fixed subprocesses.
//! forbidden imports: Figma credentials, workflow state and project writes.
//! callers/tests: Figma launcher entries and offline installer tests.
//! verification: pinned digest, atomic publication and cache reuse.
use crate::smoke_workspace::SmokeWorkspace;
use sha2::{Digest, Sha256};
use std::{
    env,
    fs::{self, DirBuilder},
    io,
    os::unix::fs::{DirBuilderExt, MetadataExt},
    path::{Path, PathBuf},
    process::{Command, ExitStatus, Stdio},
};

const VERSION: &str = "moru-figma-handoff-v0.1.0";
const URL: &str = "https://github.com/getmoru/moru-figma-handoff/releases/download/v0.1.0/moru-figma-handoff-v0.1.0.tar.gz";
const MAX_ARCHIVE_SIZE: u64 = 1024 * 1024;
const SHA256: &str = "a989ffdcf14512ebc7adaab94140e1278c69a3bd314f3276f509601d0e1e480e";
const ENTRY: &str = "moru-figma-handoff";

pub(super) fn command() -> io::Result<Command> {
    let home = env::var_os("HOME")
        .map(PathBuf::from)
        .filter(|path| path.is_absolute())
        .ok_or_else(|| io::Error::other("the Figma add-on requires an absolute HOME"))?;
    let cache = home.join(".moru/addons/figma-handoff");
    DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(&cache)?;
    let metadata = fs::symlink_metadata(&cache)?;
    if !metadata.is_dir()
        || metadata.uid() != unsafe { libc::geteuid() }
        || metadata.mode() & 0o022 != 0
    {
        return Err(io::Error::other(format!(
            "unsafe add-on cache: {}",
            cache.display()
        )));
    }
    let mut command = Command::new(resolve(&cache, install)?);
    command.arg("extract");
    Ok(command)
}

fn executable(directory: &Path) -> io::Result<PathBuf> {
    if !fs::symlink_metadata(directory)?.is_dir() {
        return Err(io::Error::other("add-on version path is not a directory"));
    }
    let path = directory.join(ENTRY);
    let metadata = fs::symlink_metadata(&path)?;
    if !metadata.is_file() || metadata.mode() & 0o100 == 0 {
        return Err(io::Error::other("add-on entry is not an executable file"));
    }
    Ok(path)
}

fn resolve(cache: &Path, fetch: impl FnOnce(&Path) -> io::Result<()>) -> io::Result<PathBuf> {
    let destination = cache.join(VERSION);
    match fs::symlink_metadata(&destination) {
        Ok(_) => return executable(&destination),
        Err(err) if err.kind() == io::ErrorKind::NotFound => {}
        Err(err) => return Err(err),
    }
    let staging = SmokeWorkspace::allocate(cache)?;
    fetch(staging.path())?;
    let unpacked = staging.path().join(VERSION);
    executable(&unpacked)?;
    match fs::rename(&unpacked, &destination) {
        Ok(()) => executable(&destination),
        // A simultaneous successful install leaves a nonempty destination.
        Err(err) => executable(&destination).map_err(|_| err),
    }
}

fn require_success(status: ExitStatus, operation: &str) -> io::Result<()> {
    if status.success() {
        Ok(())
    } else {
        Err(io::Error::other(format!(
            "Figma add-on {operation} failed ({status})"
        )))
    }
}

fn verify_archive(archive: &Path) -> io::Result<()> {
    if fs::metadata(archive)?.len() > MAX_ARCHIVE_SIZE
        || format!("{:x}", Sha256::digest(fs::read(archive)?)) != SHA256
    {
        return Err(io::Error::other("Figma add-on archive SHA-256 mismatch"));
    }
    Ok(())
}

fn install(staging: &Path) -> io::Result<()> {
    let archive = staging.join("release.tar.gz");
    let status = Command::new("curl")
        .args(["-q", "--fail", "--silent", "--show-error", "--location"])
        .args(["--proto", "=https", "--proto-redir", "=https"])
        .args(["--connect-timeout", "10", "--max-time", "60"])
        .arg("--max-filesize")
        .arg(MAX_ARCHIVE_SIZE.to_string())
        .arg("--output")
        .arg(&archive)
        .arg(URL)
        .stdin(Stdio::null())
        .status()?;
    require_success(status, "download")?;
    verify_archive(&archive)?;
    let status = Command::new("tar")
        .env_remove("TAR_OPTIONS")
        .env_remove("GZIP")
        .arg("-xzf")
        .arg(archive)
        .arg("-C")
        .arg(staging)
        .stdin(Stdio::null())
        .status()?;
    require_success(status, "extraction")
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;

    #[test]
    fn installs_once_and_reuses_the_executable() {
        let workspace = SmokeWorkspace::allocate(&env::temp_dir()).unwrap();
        let cache = workspace.path();
        let installed = resolve(cache, |staging| {
            let directory = staging.join(VERSION);
            fs::create_dir(&directory)?;
            let entry = directory.join(ENTRY);
            fs::write(&entry, b"test executable")?;
            fs::set_permissions(entry, fs::Permissions::from_mode(0o700))
        })
        .unwrap();

        assert_eq!(installed, cache.join(VERSION).join(ENTRY));
        assert_eq!(
            resolve(cache, |_| panic!("warm cache fetched")).unwrap(),
            installed
        );
        assert_eq!(fs::read_dir(cache).unwrap().count(), 1);
    }

    #[test]
    fn wrong_digest_never_publishes_the_version() {
        let workspace = SmokeWorkspace::allocate(&env::temp_dir()).unwrap();
        let error = resolve(workspace.path(), |staging| {
            let archive = staging.join("release.tar.gz");
            fs::File::create(&archive)?.set_len(128)?;
            verify_archive(&archive)
        })
        .unwrap_err();

        assert!(error.to_string().contains("SHA-256 mismatch"));
        assert_eq!(fs::read_dir(workspace.path()).unwrap().count(), 0);
    }
}
