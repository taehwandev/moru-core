//! Owner: managed worker launcher discovery.
//! Allowed imports: std, JSON, and the existing executable file check.
//! Forbidden: shell execution, workflow writes, provider and process state.
//! Callers/tests: completion probe, worker open, background worker launch fixtures.
//! Verification: candidate ordering and missing executable behavior.

use super::worker_executable::executable;
use serde_json::{json, Value};
use std::{
    env,
    path::{Path, PathBuf},
};

pub(crate) fn launcher(payload: &Value) -> Option<Value> {
    let explicit = payload.get("explicit")?.as_str()?;
    let home = payload.get("home")?.as_str()?;
    let path = payload.get("path")?.as_str()?;
    if explicit.len() + home.len() + path.len() > 32_768 {
        return None;
    }

    let candidates = (!explicit.is_empty())
        .then(|| PathBuf::from(explicit))
        .into_iter()
        .chain((!home.is_empty()).then(|| Path::new(home).join(".local/bin/moru")))
        .chain(
            env::split_paths(path)
                .filter(|_| !path.is_empty())
                .map(|directory| directory.join("moru")),
        );
    for (index, candidate) in candidates.enumerate() {
        // Decline long PATH lists rather than ignoring unexamined candidates.
        if index >= 256 {
            return None;
        }
        if executable(&candidate)? {
            return Some(json!({"launcher": candidate.canonicalize().ok()?.to_str()?}));
        }
    }
    Some(json!({"launcher": null}))
}

#[cfg(test)]
mod tests {
    use super::launcher;
    use serde_json::json;

    #[test]
    fn selects_executable_before_searching_path() {
        let result =
            launcher(&json!({"explicit": "/bin/sh", "home": "", "path": "/nowhere"})).unwrap();
        assert_eq!(
            result["launcher"].as_str(),
            std::path::Path::new("/bin/sh")
                .canonicalize()
                .unwrap()
                .to_str()
        );
        assert_eq!(
            launcher(&json!({"explicit": "", "home": "", "path": ""})),
            Some(json!({"launcher": null}))
        );
    }
}
