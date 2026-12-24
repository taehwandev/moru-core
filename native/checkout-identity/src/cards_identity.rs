//! Owner: shared canonical repository identity for one CLI invocation.
//! Allowed: std, sha2 and existing bounded Git/whitespace readers.
//! Forbidden: database access, writes, cross-call memoization or authority.
//! Callers/tests: cards_process/mailbox_status_process; identity and bundle tests.
use crate::{gitrun::GitRead, statusline::Renderer};
use sha2::{Digest, Sha256};
use std::path::Path;

pub(crate) struct CardRepository;

impl CardRepository {
    pub(crate) fn key(project: &Path) -> Option<String> {
        Self::lookup(project, false)
    }

    pub(crate) fn mailbox_key(project: &Path) -> Option<String> {
        Self::lookup(project, true)
    }

    fn lookup(project: &Path, mailbox: bool) -> Option<String> {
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
        Some(format!("{:x}", Sha256::digest(identity.as_bytes()))[..24].to_owned())
    }
}
