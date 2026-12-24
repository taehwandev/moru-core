//! Owner: shared canonical repository identity for one CLI invocation.
//! Allowed: std, sha2, bounded metadata, executable and Git/whitespace readers.
//! Forbidden: database access, writes, cross-call memoization or authority.
//! Callers/tests: cards_process/mailbox_status_process; identity and bundle tests.
use crate::{
    discovery_fs::DiscoveryFs,
    gitrun::GitRead,
    python_input_file::{FileRead, PythonInputFile},
    statusline::Renderer,
    worker_executable::executable,
};
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    path::{Path, PathBuf},
};

pub(crate) struct CardRepository;

impl CardRepository {
    pub(crate) fn key(project: &Path) -> Option<String> {
        Self::lookup(project, false)
    }

    pub(crate) fn mailbox_key(project: &Path) -> Option<String> {
        Self::lookup(project, true)
    }

    fn lookup(project: &Path, mailbox: bool) -> Option<String> {
        if let Some(directory) = Self::direct_directory(project)? {
            return Some(Self::digest(directory.to_str()?));
        }
        let root = project.to_str()?;
        let identity = GitRead::run(
            root,
            &["rev-parse", "--path-format=absolute", "--git-common-dir"],
        )
        .ok()?;
        // When git is installed Python can resolve .git metadata even if
        // rev-parse fails. Do not accidentally query an unrelated empty store.
        // With no git on PATH both readers use the resolved project path.
        if mailbox && identity.is_none() && project.join(".git").try_exists().ok()? {
            for directory in std::env::split_paths(&std::env::var_os("PATH")?) {
                if directory.join("git").try_exists().ok()? {
                    return None;
                }
            }
        }
        let identity = identity
            .as_ref()
            .map(|s| Renderer::strip(s))
            .unwrap_or(root);
        Some(Self::digest(identity))
    }

    fn digest(identity: &str) -> String {
        format!("{:x}", Sha256::digest(identity.as_bytes()))[..24].to_owned()
    }

    // Python only consults checkout metadata when git is discoverable.
    // Some(None) keeps the ordinary Git lookup. None defers uncertain reads.
    fn direct_directory(project: &Path) -> Option<Option<PathBuf>> {
        if ["GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE"]
            .iter()
            .any(|name| env::var_os(name).is_some_and(|v| !v.is_empty()))
        {
            return Some(None);
        }
        let marker = project.join(".git");
        if !marker.try_exists().ok()? {
            return Some(None);
        }
        if marker.is_dir() && !marker.join("HEAD").try_exists().ok()? {
            return Some(None);
        }
        let path = env::var_os("PATH")?;
        if !path.is_empty() {
            for folder in env::split_paths(&path) {
                if executable(&folder.join("git"))? {
                    return Self::from_marker(project, &marker).map(Some);
                }
            }
        }
        Some(None)
    }

    fn from_marker(project: &Path, marker: &Path) -> Option<PathBuf> {
        let metadata = fs::symlink_metadata(marker).ok()?;
        if metadata.is_dir() {
            return Self::ordinary_directory(marker);
        }
        if !metadata.is_file() {
            return None;
        }
        let text = Self::metadata_text(marker)?;
        let named = Renderer::strip(text.strip_prefix("gitdir:")?);
        if named.is_empty() {
            return None;
        }
        let checkout = DiscoveryFs::resolve(&project.join(named))?;
        let common = checkout.join("commondir");
        if !common.try_exists().ok()? {
            return Self::ordinary_directory(&checkout);
        }
        let relative = Self::metadata_text(&common)?;
        let directory = DiscoveryFs::resolve(&checkout.join(relative))?;
        directory.is_dir().then_some(directory)
    }

    fn ordinary_directory(directory: &Path) -> Option<PathBuf> {
        if directory.join("HEAD").is_file() && directory.join("objects").is_dir() {
            DiscoveryFs::resolve(directory)
        } else {
            None
        }
    }

    fn metadata_text(path: &Path) -> Option<String> {
        if !fs::symlink_metadata(path).ok()?.is_file() {
            return None;
        }
        let FileRead::Bytes(bytes) = PythonInputFile::read(path.as_os_str(), 4096, false)? else {
            return None;
        };
        let lines = crate::python_text::PythonText::splitlines(std::str::from_utf8(&bytes).ok()?);
        let [line] = lines.as_slice() else {
            return None;
        };
        let text = Renderer::strip(line);
        // Decline multiline or ambiguous names instead of selecting another store.
        (!text.is_empty() && !text.chars().any(char::is_control)).then(|| text.to_owned())
    }
}
