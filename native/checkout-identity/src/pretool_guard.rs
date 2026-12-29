//! Same-root, exact source and ordinary environment checks for native deferral.
use crate::atomic_sibling::AtomicSibling;
#[cfg(any(test, not(target_os = "macos")))]
use sha2::{Digest, Sha256};
use std::{
    env,
    ffi::{CString, OsStr},
    fs,
    io::Read,
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::{Path, PathBuf},
};

mod contract {
    include!(concat!(env!("OUT_DIR"), "/pretool_contract.rs"));
}

type Source = (&'static str, &'static [u8], u64);

pub(crate) struct CallbackGuard;

impl CallbackGuard {
    pub(crate) fn root(launcher: &OsStr, executable: &str) -> Option<PathBuf> {
        let mut selected = None;
        validate(launcher, executable, &mut selected, contract::SOURCES);
        selected
    }

    pub(crate) fn bash_post_ready(launcher: &OsStr) -> bool {
        validate(
            launcher,
            "claude-continuation-hook",
            &mut None,
            contract::CLAUDE_POST_BASH,
        )
    }

    pub(crate) fn prompt_root(launcher: &OsStr, runtime: &str) -> Option<PathBuf> {
        let sources = match runtime {
            "claude" => contract::CLAUDE_PROMPT,
            "codex" => contract::CODEX_PROMPT,
            _ => return None,
        };
        let mut selected = None;
        validate(launcher, "git", &mut selected, sources);
        selected
    }

    // Only the standalone alias has this import graph. The shared setup
    // protocol still validates all sources for its other operations.
    pub(crate) fn codex_statusline_ready(launcher: &OsStr) -> bool {
        validate(
            launcher,
            "codex-statusline-setup",
            &mut None,
            contract::CODEX_STATUSLINE_SETUP,
        )
    }

    // Rendering has its own root and stream checks. Validate its Python
    // owners before running a chain or deciding a timer needs no fetch.
    pub(crate) fn statusline_sources_current(root: &Path, alias: &OsStr) -> bool {
        let sources = match alias.to_str() {
            Some("claude-statusline") => contract::CLAUDE_STATUSLINE,
            Some("agy-statusline") => contract::AGY_STATUSLINE,
            Some("grok-statusline") => contract::GROK_STATUSLINE,
            _ => return false,
        };
        sources_match(root, sources)
    }

    pub(crate) fn pretool_ready(launcher: &OsStr, alias: &OsStr, executable: &str) -> bool {
        // The executable being classified (e.g. git) is shared by unrelated handlers.
        let sources = match alias.to_str() {
            Some("claude-pretool-gate") => contract::CLAUDE_PRETOOL,
            Some("codex-pretool-gate") => contract::CODEX_PRETOOL,
            _ => return false,
        };
        validate(launcher, executable, &mut None, sources)
    }
}

fn validate(
    launcher: &OsStr,
    executable: &str,
    selected_root: &mut Option<PathBuf>,
    sources: &[Source],
) -> bool {
    if !environment_ready() {
        return false;
    }
    let Some(base) = Path::new(launcher).parent().and_then(Path::parent) else {
        return false;
    };
    let Ok(pointer) = fs::read_to_string(base.join("moru-root")) else {
        return false;
    };
    let Ok(root) = Path::new(pointer.trim()).canonicalize() else {
        return false;
    };
    let selected = match env::var("MORU_HOME") {
        Ok(value) if !value.trim().is_empty() => Path::new(value.trim()).canonicalize(),
        Err(env::VarError::NotUnicode(_)) => return false,
        _ => {
            let Some(home) = env::var_os("HOME") else {
                return false;
            };
            if base.canonicalize().ok() != Path::new(&home).join(".moru").canonicalize().ok() {
                return false;
            }
            Ok(root.clone())
        }
    };
    if selected.ok() != Some(root.clone())
        || !["AGENTS.md", "index.md", "scripts/workflow.py"]
            .iter()
            .all(|p| root.join(p).is_file())
    {
        return false;
    }
    let Ok(cwd) = env::current_dir().and_then(fs::canonicalize) else {
        return false;
    };
    if !resolvable(&cwd.join(executable)) || !resolvable(Path::new(launcher)) {
        return false;
    }
    let Some(home) = env::var_os("HOME") else {
        return false;
    };
    if !Path::new(&home).is_absolute() {
        return false;
    }
    if !resolvable(&Path::new(&home).join(".moru/bin/moru-hook")) {
        return false;
    }
    let valid = sources_match(&root, sources);
    if valid {
        *selected_root = Some(root);
    }
    valid
}

fn sources_match(root: &Path, sources: &[Source]) -> bool {
    // Resolve the common prefix once per validation. Each source still needs
    // its own no-follow open, descriptor metadata and exact content digest.
    let scripts = root.join("scripts");
    let Ok(directory) = fs::File::options()
        .read(true)
        .custom_flags(libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(&scripts)
    else {
        return false;
    };
    // Sizes come from the binary's receipt, never from an unchecked file.
    let max = sources.iter().map(|entry| entry.2).max().unwrap_or(0);
    let Some(capacity) = usize::try_from(max).ok().and_then(|n| n.checked_add(1)) else {
        return false;
    };
    let mut buffer = vec![0; capacity];
    for (relative, expected, size) in sources {
        let Some(name) = source_name(root, relative) else {
            return false;
        };
        if digest_file(&directory, &name, *size, &mut buffer)
            .as_ref()
            .map(|d| d.as_slice())
            != Some(*expected)
        {
            return false;
        }
    }
    // A new module can shadow an import, even outside the original closure.
    contract::DIRECTORIES
        .iter()
        .all(|relative| source_directory_matches(root, relative))
        && still_named(&scripts, &directory)
}

fn source_name(root: &Path, relative: &str) -> Option<CString> {
    // A shorter openat path must not admit a source whose full path would
    // exceed the kernel's limit (including the separator and terminating NUL).
    if root.as_os_str().len() + 1 + relative.len() >= libc::PATH_MAX as usize {
        return None;
    }
    let name = relative.strip_prefix("scripts/")?;
    if name.split('/').any(|part| matches!(part, "" | "." | "..")) {
        return None;
    }
    CString::new(name).ok()
}

fn still_named(path: &Path, directory: &fs::File) -> bool {
    // A replacement tree may have the same names but different file contents.
    let (Ok(current), Ok(opened)) = (fs::symlink_metadata(path), directory.metadata()) else {
        return false;
    };
    current.is_dir() && current.dev() == opened.dev() && current.ino() == opened.ino()
}

fn source_directory_matches(root: &Path, relative: &str) -> bool {
    let dir = root.join(relative);
    if !fs::symlink_metadata(&dir).is_ok_and(|meta| meta.is_dir()) {
        return false;
    }
    let entries = match fs::read_dir(dir) {
        Ok(entries) => entries,
        Err(_) => return false,
    };
    for entry in entries {
        let Ok(entry) = entry else { return false };
        let name = entry.file_name();
        let Some(name) = name.to_str() else {
            return false;
        };
        let path = format!("{relative}/{name}");
        let Ok(kind) = entry.file_type() else {
            return false;
        };
        if kind.is_dir() && contract::CACHES.binary_search(&name).is_ok() {
            continue;
        }
        if kind.is_dir() && contract::DIRECTORIES.binary_search(&path.as_str()).is_err() {
            return false;
        }
        if kind.is_symlink() && (name.ends_with(".py") || entry.path().is_dir()) {
            return false;
        }
        if name.ends_with(".py")
            && contract::SOURCES
                .binary_search_by(|(p, _, _)| p.cmp(&path.as_str()))
                .is_err()
        {
            return false;
        }
        if [".pyc", ".pyo", ".so", ".pyd", ".dll", ".dylib"]
            .iter()
            .any(|suffix| name.ends_with(suffix))
        {
            return false;
        }
    }
    true
}

fn environment_ready() -> bool {
    for (key, value) in env::vars_os() {
        let key = key.to_string_lossy();
        if key.starts_with("PYTHON") || key.starts_with("_PYTHON") {
            match key.as_ref() {
                "PYTHONDONTWRITEBYTECODE" | "PYTHONPYCACHEPREFIX" => {}
                "PYTHONUTF8" if value == "1" => {}
                _ => return false,
            }
        }
    }
    for key in ["MORU_STATE_HOME", "CLAUDE_PROJECT_DIR", "CODEX_PROJECT_DIR"] {
        match env::var(key) {
            Ok(value) => {
                let value = crate::statusline::Renderer::strip(&value);
                if !value.is_empty()
                    && (!Path::new(value).is_absolute() || !resolvable(Path::new(value)))
                {
                    return false;
                }
            }
            Err(env::VarError::NotUnicode(_)) => return false,
            Err(env::VarError::NotPresent) => {}
        }
    }
    true
}

fn digest_file(
    directory: &fs::File,
    name: &std::ffi::CStr,
    expected: u64,
    buffer: &mut [u8],
) -> Option<[u8; 32]> {
    let mut file = AtomicSibling::open_relative(directory, name, libc::O_RDONLY)?;
    let meta = file.metadata().ok()?;
    if !meta.is_file() || meta.nlink() != 1 || meta.len() != expected {
        return None;
    }
    // Reject a short read or growth. Never hash leftover bytes from a prior file.
    let len = usize::try_from(expected).ok()?;
    (file.read(&mut buffer[..=len]).ok()? == len).then_some(())?;
    sha256(&buffer[..len])
}

#[cfg(target_os = "macos")]
fn sha256(bytes: &[u8]) -> Option<[u8; 32]> {
    // CommonCrypto is part of libSystem. Its one-shot path stays optimized in
    // developer builds too. CC_LONG is a 32-bit unsigned integer.
    extern "C" {
        fn CC_SHA256(input: *const libc::c_void, len: u32, out: *mut u8) -> *mut u8;
    }
    let len = u32::try_from(bytes.len()).ok()?;
    let mut digest = [0u8; 32];
    // SAFETY: the input spans len bytes and the separate output holds 32 bytes.
    let result = unsafe { CC_SHA256(bytes.as_ptr().cast(), len, digest.as_mut_ptr()) };
    (!result.is_null()).then_some(digest)
}

#[cfg(not(target_os = "macos"))]
fn sha256(bytes: &[u8]) -> Option<[u8; 32]> {
    Some(Sha256::digest(bytes).into())
}

fn resolvable(path: &Path) -> bool {
    match fs::symlink_metadata(path) {
        Ok(_) => path.canonicalize().is_ok(),
        Err(error) => error.kind() == std::io::ErrorKind::NotFound,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn relative_open_preserves_full_path_limit_and_scripts_scope() {
        let name = "scripts/support/test.py";
        let prefix = "a".repeat(libc::PATH_MAX as usize - name.len() - 2);
        assert_eq!(
            source_name(Path::new(&prefix), name).unwrap().to_bytes(),
            b"support/test.py"
        );
        assert!(source_name(Path::new(&format!("/{prefix}")), name).is_none());
        for invalid in [
            "test.py",
            "scripts//test.py",
            "scripts/../test.py",
            "scripts/./test.py",
        ] {
            assert!(source_name(Path::new("/root"), invalid).is_none());
        }
    }

    #[test]
    fn reject_a_different_directory_at_the_guarded_path() {
        let scripts = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../scripts");
        let directory = fs::File::open(&scripts).unwrap();
        assert!(still_named(&scripts, &directory));
        assert!(!still_named(&scripts.join("support"), &directory));
    }

    #[test]
    fn pretool_source_receipts_match_checkout() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let receipts = [
            ("claude", contract::CLAUDE_PRETOOL),
            ("codex", contract::CODEX_PRETOOL),
            ("full", contract::SOURCES),
        ];
        let mut samples = [Vec::new(), Vec::new(), Vec::new()];
        for round in 0..11 {
            for offset in 0..receipts.len() {
                let i = (round + offset) % receipts.len();
                let start = std::time::Instant::now();
                assert!(sources_match(&root, receipts[i].1));
                samples[i].push(start.elapsed());
            }
        }
        for ((name, sources), mut times) in receipts.into_iter().zip(samples) {
            times.sort_unstable();
            eprintln!("{name}: {} sources, median {:?}", sources.len(), times[5]);
        }
    }

    #[test]
    fn sha256_backend_matches_standard_vectors() {
        for (input, expected) in [
            (
                "",
                "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            ),
            (
                "abc",
                "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
            ),
            (
                "abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq",
                "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1",
            ),
        ] {
            assert_eq!(format!("{:x}", Sha256::digest(input.as_bytes())), expected);
            assert_eq!(
                sha256(input.as_bytes()).unwrap()[..],
                Sha256::digest(input.as_bytes())[..]
            );
        }
    }

    #[test]
    fn sha256_streaming_backend_matches_multiblock_vector() {
        let input = vec![b'a'; 1_000_000];
        let mut hash = Sha256::new();
        for chunk in input.chunks(17) {
            hash.update(chunk);
        }
        assert_eq!(sha256(&input).unwrap()[..], Sha256::digest(&input)[..]);
        assert_eq!(
            format!("{:x}", hash.finalize()),
            "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0"
        );
    }
}
