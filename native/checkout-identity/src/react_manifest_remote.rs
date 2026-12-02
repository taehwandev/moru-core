//! owner: optional React/RN manifest remote HEAD comparison.
//! allowed imports: manifest values, bounded Git subprocesses and output.
//! forbidden imports: local state writes, credential lookup and Python dispatch.
//! callers/tests: ReactManifest and the fake-Git native manifest CLI fixture.
//! verification: sorted results, HTTPS-only transport and no process on unpinned inputs.
use super::validation::ManifestValidation as V;
use crate::{python_json::Value, python_text::PythonText, read_process::status::capture_status};
use std::{
    process::{Command, Stdio},
    time::Duration,
};

pub(super) fn compare(payload: &Value, failures: &mut Vec<String>) {
    let Some(repositories) = payload["repositories"].as_object() else {
        return;
    };
    let mut ordered: Vec<_> = repositories.iter().collect();
    ordered.sort_unstable_by(|(left, _), (right, _)| left.cmp(right));
    for (provider, record) in ordered {
        let Some(record) = record.as_object() else {
            failures.push(format!(
                "remote check skipped: {provider} has no repository record"
            ));
            continue;
        };
        let commit = V::field(record, "commit").unwrap_or_default();
        if commit == "unknown" {
            failures.push(format!(
                "remote check cannot prove {provider}: no pinned commit, so a drifted upstream is indistinguishable from a locally edited snapshot"
            ));
            continue;
        }
        let url = V::field(record, "url").unwrap_or_default();
        match head(&url) {
            None => failures.push(format!("remote check could not reach {provider} at {url}")),
            Some(head) if head == commit => {
                println!("CURRENT: {provider} remote HEAD still matches the pinned commit");
            }
            Some(head) => {
                println!("MOVED: {provider} remote HEAD is {head}; the snapshot stays proven at {commit}");
            }
        }
    }
}

fn head(url: &str) -> Option<String> {
    if !url.starts_with("https://") {
        return None;
    }
    if std::env::var_os("GIT_ALLOW_PROTOCOL").is_some_and(|allowed| {
        !allowed
            .to_str()
            .is_some_and(|protocols| protocols.split(':').any(|item| item == "https"))
    }) {
        return None;
    }
    let (stdout, _, status) = capture_status(
        Command::new("git")
            .args(["ls-remote", "--", url, "HEAD"])
            .env("GIT_ALLOW_PROTOCOL", "https")
            .env("GIT_TERMINAL_PROMPT", "0")
            .stdin(Stdio::null()),
        Duration::from_secs(60),
        Some(64 * 1024),
        None,
    )
    .ok()??;
    if !status.success() {
        return None;
    }
    let text = std::str::from_utf8(&stdout).ok()?;
    let sha = text
        .split(PythonText::whitespace)
        .find(|word| !word.is_empty())?;
    V::sha(sha, 40).then(|| sha.to_owned())
}
