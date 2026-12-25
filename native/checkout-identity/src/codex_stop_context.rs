//! owner: one Codex Stop snapshot of the session's active run and unanswered operator approval.
//! allowed imports: RegistryRead session matching, bounded LocalState reads and JSON.
//! forbidden imports: writes, Git, environment, clocks, owner selection, Stop verdicts and reason text.
//! callers/tests: completion_process, claude_stop_context; agent_mailbox_task_binding, codex_stop_gate and their tests.
//! verification: module tests, Python reference parity, reply replay and fallback on decline.
use crate::{callback_state::LocalState, registry_read::RegistryRead};
use serde_json::{json, Value};
use std::{fs, path::Path};

const MAX_REVIEWS: usize = 128;
const MAX_REVIEW_BYTES: u64 = 64 * 1024;

pub(super) struct CodexStopContext;

impl CodexStopContext {
    /// A decline never means that the turn may end; Python then reads both facts itself.
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let fields = payload.as_object()?;
        if fields.len() != 8 {
            return None;
        }
        let session = fields.get("session")?.as_str()?;
        let now = fields.get("now")?.as_f64()?;
        let claim = Self::active_claim(payload)?;
        let reviews = Path::new(fields.get("reviews")?.as_str()?);
        let (pending, reviewed) = Self::pending_review(reviews, session, now)?;
        Some(json!({"claim": claim, "pending": pending, "reviewed": reviewed}))
    }

    /// The session's only active claim, or null when it has none.
    pub(super) fn active_claim(payload: &Value) -> Option<Value> {
        let found = RegistryRead::session_evidence(payload, payload.get("states")?)?;
        match found.get("matches")?.as_array()?.as_slice() {
            [] => Some(Value::Null),
            [index] => {
                let index = usize::try_from(index.as_u64()?).ok()?;
                Some(found.get("claims")?.get(index)?.clone())
            }
            // Only Python may choose between live peers by process ownership.
            _ => None,
        }
    }

    /// Name the first record that waits for this session, and count the records read.
    pub(super) fn pending_review(
        directory: &Path,
        session: &str,
        now: f64,
    ) -> Option<(Option<String>, usize)> {
        if !directory.is_absolute() {
            return None;
        }
        if LocalState::absent_dir(directory)? {
            return Some((None, 0));
        }
        let mut names = Vec::new();
        for entry in fs::read_dir(directory).ok()? {
            let name = entry.ok()?.file_name().into_string().ok()?;
            if name.ends_with(".json") {
                names.push(name);
            }
            if names.len() > MAX_REVIEWS {
                return None;
            }
        }
        names.sort_unstable();
        let mut pending = None;
        for name in &names {
            let text = LocalState::read(&directory.join(name), MAX_REVIEW_BYTES)?;
            let record: Value = serde_json::from_str(&text).ok()?;
            if waits(&record, session, now)? && pending.is_none() {
                pending = Some(name.clone());
            }
        }
        Some((pending, names.len()))
    }
}

fn waits(record: &Value, session: &str, now: f64) -> Option<bool> {
    let text = |key: &str| record.get(key).and_then(Value::as_str);
    if text("session_id") != Some(session) || text("status") != Some("pending") {
        return Some(false);
    }
    match record.get("expires_at") {
        None => Some(0.0 > now),
        Some(Value::Number(expires)) => Some(expires.as_f64()? > now),
        // Python's comparison raises here, so Python must decide the outcome.
        Some(_) => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use sha2::{Digest, Sha256};
    use std::{env, os::unix::fs::symlink, path::PathBuf};

    const ID: &str = "0123456789abcdef0123456789abcdef";

    fn sha(text: &str) -> String {
        format!("{:x}", Sha256::digest(text.as_bytes()))
    }

    fn fixture(name: &str) -> PathBuf {
        let base = env::temp_dir().join(format!("moru-codex-stop-{name}-{}", std::process::id()));
        fs::create_dir_all(base.join("project/.moru/runs").join(ID)).unwrap();
        fs::create_dir_all(base.join("reviews")).unwrap();
        let base = fs::canonicalize(base).unwrap();
        for lock in [".state.lock.lock", ".run-registry.json.lock"] {
            fs::write(base.join("project/.moru").join(lock), "").unwrap();
        }
        register(&base, "running", ID);
        let stamp = json!({"runtime_session": {"runtime": "codex", "session_id": "bound"}});
        let run = base.join("project/.moru/runs").join(ID);
        fs::write(run.join("preflight.json"), stamp.to_string()).unwrap();
        base
    }

    fn register(base: &Path, state: &str, id: &str) {
        let key = sha(&format!(".moru/runs/{id}/preflight.json"));
        let run = json!({"run_id": id, "evidence_name": "preflight.json",
            "evidence_key": key, "state": state});
        let registry = json!({"schema_version": 1, "runs": [run]});
        let path = base.join("project/.moru/run-registry.json");
        fs::write(path, registry.to_string()).unwrap();
    }

    fn request(base: &Path) -> Value {
        let project = base.join("project");
        json!({"project": project, "state_dir": project.join(".moru"),
            "legacy_key": sha(".moru/preflight.json"), "runtime": "codex", "session": "bound",
            "states": ["paused", "resuming", "running"], "reviews": base.join("reviews"),
            "now": 100.5})
    }

    #[test]
    fn one_snapshot_names_the_exact_run_and_the_unanswered_approval() {
        let base = fixture("facts");
        let mut input = request(&base);
        let claim = json!([
            sha(&format!(".moru/runs/{ID}/preflight.json")),
            ID,
            "preflight.json"
        ]);
        let reply = |input: &Value| CodexStopContext::probe(input).unwrap();
        assert_eq!(
            reply(&input),
            json!({"claim": claim, "pending": null, "reviewed": 0})
        );
        for (name, session, status, expires) in [
            ("a.json", "other", "pending", json!(900)),
            ("b.json", "bound", "approved", json!(900)),
            ("c.json", "bound", "pending", json!(100.5)),
            ("d.json", "bound", "pending", json!(101)),
        ] {
            let record = json!({"session_id": session, "status": status, "expires_at": expires});
            fs::write(base.join("reviews").join(name), record.to_string()).unwrap();
        }
        fs::write(base.join("reviews/e.json.lock"), "").unwrap();
        assert_eq!(
            reply(&input),
            json!({"claim": claim, "pending": "d.json", "reviewed": 4})
        );
        input["session"] = json!("foreign");
        assert_eq!(
            reply(&input),
            json!({"claim": null, "pending": null, "reviewed": 4})
        );
        input = request(&base);
        register(&base, "interrupted", ID);
        assert_eq!(reply(&input)["claim"], Value::Null);
        fs::remove_dir_all(base).unwrap();
    }

    #[test]
    fn unreadable_records_and_requests_decline_instead_of_ending_the_turn() {
        let base = fixture("decline");
        let input = request(&base);
        assert!(CodexStopContext::probe(&input).is_some());
        for (field, value) in [
            ("reviews", json!("relative")),
            (
                "reviews",
                json!(base.join("project/.moru/run-registry.json")),
            ),
            ("state_dir", json!(base)),
            ("states", json!([1])),
            ("session", json!("")),
            ("now", json!("100")),
            ("extra", json!(true)),
        ] {
            let mut changed = input.clone();
            changed[field] = value;
            assert!(CodexStopContext::probe(&changed).is_none(), "{field}");
        }
        let review = base.join("reviews/a.json");
        for text in [
            "{",
            r#"{"session_id":"bound","status":"pending","expires_at":"soon"}"#,
            r#"{"session_id":"bound","status":"pending","expires_at":null}"#,
        ] {
            fs::write(&review, text).unwrap();
            assert!(CodexStopContext::probe(&input).is_none(), "{text}");
        }
        fs::remove_file(&review).unwrap();
        symlink(base.join("project/.moru/run-registry.json"), &review).unwrap();
        assert!(CodexStopContext::probe(&input).is_none());
        fs::remove_dir_all(base).unwrap();
    }
}
