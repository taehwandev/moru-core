//! owner: CardResumeExec; allowed imports: libc/std; forbidden imports: shell fallback,
//! executable inspection, provider retries or post-fork allocation/locks;
//! callers/tests: resume child; PATH/errno/FD process parity and byte-path unit tests.
//! Reference: CPython v3.9.6 Modules/_posixsubprocess.c child_exec search loop.
use std::{
    env,
    ffi::{CString, OsStr, OsString},
    fs, io,
    os::unix::{ffi::OsStrExt, process::CommandExt},
    path::{Path, PathBuf},
    process::{Child, Command},
    ptr,
};

const MORU_INSTALL_HINT: &str = "Install moru to start workers with the Moru Core harness: \
    see https://github.com/getmoru/moru-cli (README, Quick Start).";

#[cfg(target_os = "macos")]
unsafe extern "C" {
    fn _NSGetEnviron() -> *mut *mut *mut libc::c_char;
}
#[cfg(target_os = "linux")]
unsafe extern "C" {
    static mut environ: *mut *mut libc::c_char;
}

pub(crate) struct CardResumeExec;

impl CardResumeExec {
    pub(crate) fn spawn(project: &Path, session: &str) -> io::Result<Child> {
        let explicit = env::var_os("MORU_CLI_BIN");
        let home = env::var_os("HOME");
        let path = env::var_os("PATH");
        Self::spawn_with_env(
            project,
            session,
            explicit.as_deref(),
            home.as_deref(),
            path.as_deref(),
        )
    }

    pub(crate) fn spawn_with_env(
        project: &Path,
        session: &str,
        explicit: Option<&OsStr>,
        home: Option<&OsStr>,
        path: Option<&OsStr>,
    ) -> io::Result<Child> {
        let launcher = Self::resolve_launcher(explicit, home, path)
            .ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, MORU_INSTALL_HINT))?;
        let program = CString::new(launcher.as_os_str().as_bytes())
            .map_err(|_| io::Error::from_raw_os_error(libc::EINVAL))?;
        let runtime = CString::new("codex").unwrap();
        let harness = CString::new("--harness").unwrap();
        let separator = CString::new("--").unwrap();
        let action = CString::new("resume").unwrap();
        let session =
            CString::new(session).map_err(|_| io::Error::from_raw_os_error(libc::EINVAL))?;
        // The input reader is joined before this call. Snapshot while the parent
        // descriptor table is quiescent; Rust creates its error pipe afterwards.
        let descriptors = Self::descriptors()?;
        let mut command = Command::new(&launcher);
        command
            .args(["codex", "--harness", "--", "resume"])
            .arg(OsStr::from_bytes(session.as_bytes()))
            .current_dir(project);
        unsafe {
            command.pre_exec(move || {
                // std already applies cwd/stdin/out before this closure. Restore
                // Python's ignored signals, keeping the inherited signal mask.
                let mut reset: libc::sigaction = std::mem::zeroed();
                reset.sa_sigaction = libc::SIG_DFL;
                libc::sigemptyset(&mut reset.sa_mask);
                for signal in [libc::SIGPIPE, libc::SIGXFSZ] {
                    if libc::sigaction(signal, &reset, ptr::null_mut()) != 0 {
                        return Err(io::Error::from_raw_os_error(Self::errno()));
                    }
                }
                for &fd in &descriptors {
                    libc::close(fd);
                }
                let argv = [
                    program.as_ptr(),
                    runtime.as_ptr(),
                    harness.as_ptr(),
                    separator.as_ptr(),
                    action.as_ptr(),
                    session.as_ptr(),
                    ptr::null(),
                ];
                let environment = Self::environment();
                libc::execve(program.as_ptr(), argv.as_ptr(), environment);
                // Always fail on return: std's execvp (including implicit shell
                // handling of ENOEXEC) must never run.
                Err(io::Error::from_raw_os_error(Self::errno()))
            });
        }
        command.spawn()
    }

    pub(crate) fn resolve_launcher(
        explicit: Option<&OsStr>,
        home: Option<&OsStr>,
        path: Option<&OsStr>,
    ) -> Option<PathBuf> {
        if let Some(raw) = explicit {
            let trimmed = Self::trim_os_str(raw);
            if !trimmed.is_empty() {
                let candidate = PathBuf::from(&trimmed);
                if Self::is_runnable(&candidate) {
                    return Some(fs::canonicalize(&candidate).unwrap_or(candidate));
                }
            }
        }
        if let Some(home) = home.filter(|value| !value.is_empty()) {
            let local = Path::new(home).join(".local").join("bin").join("moru");
            if Self::is_runnable(&local) {
                return Some(fs::canonicalize(&local).unwrap_or(local));
            }
        }
        let path = path.filter(|value| !value.is_empty())?;
        for directory in path.as_bytes().split(|byte| *byte == b':') {
            let mut candidate = directory.to_vec();
            if !candidate.is_empty() && !candidate.ends_with(b"/") {
                candidate.push(b'/');
            }
            candidate.extend_from_slice(b"moru");
            let candidate = PathBuf::from(OsStr::from_bytes(&candidate));
            if Self::is_runnable(&candidate) {
                return Some(fs::canonicalize(&candidate).unwrap_or(candidate));
            }
        }
        None
    }

    fn trim_os_str(value: &OsStr) -> OsString {
        if let Some(text) = value.to_str() {
            return OsString::from(text.trim());
        }
        let bytes = value.as_bytes();
        let start = bytes
            .iter()
            .position(|byte| !byte.is_ascii_whitespace())
            .unwrap_or(bytes.len());
        let end = bytes
            .iter()
            .rposition(|byte| !byte.is_ascii_whitespace())
            .map(|index| index + 1)
            .unwrap_or(start);
        OsStr::from_bytes(&bytes[start..end]).to_os_string()
    }

    fn is_runnable(candidate: &Path) -> bool {
        let Ok(metadata) = fs::metadata(candidate) else {
            return false;
        };
        if !metadata.is_file() {
            return false;
        }
        let Ok(path) = CString::new(candidate.as_os_str().as_bytes()) else {
            return false;
        };
        unsafe { libc::access(path.as_ptr(), libc::X_OK) == 0 }
    }

    fn descriptors() -> io::Result<Vec<libc::c_int>> {
        #[cfg(target_os = "macos")]
        let directory = "/dev/fd";
        #[cfg(target_os = "linux")]
        let directory = "/proc/self/fd";
        Self::descriptors_from(Path::new(directory))
    }

    fn descriptors_from(directory: &Path) -> io::Result<Vec<libc::c_int>> {
        // Drop ReadDir/DirEntry before filtering out their closed own FD.
        // CPython falls back to brute-force close when FD enumeration is absent
        // or fails. Filter in the parent so later-created error pipes stay open.
        match Self::directory_descriptors(directory) {
            Ok(inventory) => Self::live_descriptors(inventory),
            Err(_) => {
                let maximum = Self::scan_limit(unsafe { libc::sysconf(libc::_SC_OPEN_MAX) });
                Self::live_descriptors((3..maximum).map(|fd| fd as libc::c_int))
            }
        }
    }

    fn directory_descriptors(directory: &Path) -> io::Result<Vec<libc::c_int>> {
        let mut inventory = Vec::new();
        for entry in fs::read_dir(directory)? {
            let name = entry?.file_name();
            if let Some(fd) = name
                .to_str()
                .and_then(|name| name.parse::<libc::c_int>().ok())
                .filter(|fd| *fd >= 3)
            {
                inventory
                    .try_reserve(1)
                    .map_err(|_| io::Error::from_raw_os_error(libc::ENOMEM))?;
                inventory.push(fd);
            }
        }
        Ok(inventory)
    }

    fn scan_limit(probed: libc::c_long) -> libc::c_long {
        let maximum = if probed == -1 { 256 } else { probed };
        // FDs are c_int. Include every representable number without allowing
        // the C reference's int-loop overflow for a larger reported bound.
        maximum.min(libc::c_int::MAX as libc::c_long + 1)
    }

    fn live_descriptors(
        inventory: impl IntoIterator<Item = libc::c_int>,
    ) -> io::Result<Vec<libc::c_int>> {
        let mut descriptors = Vec::new();
        for fd in inventory {
            loop {
                if unsafe { libc::fcntl(fd, libc::F_GETFD) } >= 0 {
                    descriptors
                        .try_reserve(1)
                        .map_err(|_| io::Error::from_raw_os_error(libc::ENOMEM))?;
                    descriptors.push(fd);
                    break;
                }
                let error = io::Error::last_os_error();
                if error.kind() == io::ErrorKind::Interrupted {
                    continue;
                }
                if error.raw_os_error() != Some(libc::EBADF) {
                    return Err(error);
                }
                break;
            }
        }
        descriptors.sort_unstable();
        descriptors.dedup();
        Ok(descriptors)
    }

    fn environment() -> *const *const libc::c_char {
        #[cfg(target_os = "macos")]
        unsafe {
            *_NSGetEnviron() as *const *const libc::c_char
        }
        #[cfg(target_os = "linux")]
        unsafe {
            environ as *const *const libc::c_char
        }
    }

    fn errno() -> libc::c_int {
        #[cfg(target_os = "macos")]
        unsafe {
            *libc::__error()
        }
        #[cfg(target_os = "linux")]
        unsafe {
            *libc::__errno_location()
        }
    }
}

#[cfg(test)]
#[path = "cards_resume_exec_tests.rs"]
mod tests;
