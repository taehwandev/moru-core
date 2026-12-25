//! owner: one Claude Stop snapshot of every edited project's active run and unreported edits.
//! allowed imports: Codex Stop run and approval facts, LocalState reads, file times and JSON.
//! forbidden imports: writes, Git, environment, clocks, owner selection, block verdicts and reason text.
//! callers/tests: completion_process; agent_mailbox_task_binding, claude_stop_gate and their focused tests.
//! verification: module tests, Python reference parity, marker replay and fallback on decline.
use super::codex_stop_context::CodexStopContext;
use crate::callback_state::LocalState;
use serde_json::{json, Value};
use std::{fs, io::ErrorKind, os::unix::fs::MetadataExt, path::Path};

const MAX_PROJECTS: usize = 8;
const MAX_FINISH_BYTES: u64 = 1024 * 1024;

pub(super) struct ClaudeStopContext;

impl ClaudeStopContext {
    /// One uncertain project is null and stays with Python; the others keep their facts.
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let fields = payload.as_object()?;
        let text = |key: &str| fields.get(key).and_then(Value::as_str);
        let projects = fields.get("projects")?.as_array()?;
        if fields.len() != 5 || projects.is_empty() || projects.len() > MAX_PROJECTS {
            return None;
        }
        let (session, marker) = (text("session")?, text("marker")?);
        let now = fields.get("now")?.as_f64()?;
        if marker.is_empty()
            || !marker
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
        {
            return None;
        }
        let (pending, reviewed) =
            CodexStopContext::pending_review(Path::new(text("reviews")?), session, now)?;
        let facts: Vec<_> = projects
            .iter()
            .map(|project| project_facts(project, session, marker, now))
            .collect();
        Some(json!({"pending": pending, "reviewed": reviewed, "projects": facts}))
    }
}

fn project_facts(row: &Value, session: &str, marker: &str, now: f64) -> Option<Value> {
    if row.as_object()?.len() != 7 || row.get("session")?.as_str()? != session {
        return None;
    }
    let limit = match row.get("max_age")? {
        Value::Null => None,
        value => Some(value.as_f64()?),
    };
    let claim = CodexStopContext::active_claim(row)?;
    let project = Path::new(row.get("project")?.as_str()?);
    let edits = edit_state(project, session, marker, now, limit)?;
    Some(json!({"claim": claim, "edits": edits}))
}

/// Name what already answers for this session's newest edit, or say that a report is owed.
fn edit_state(
    project: &Path,
    session: &str,
    marker: &str,
    now: f64,
    limit: Option<f64>,
) -> Option<&'static str> {
    let markers = project.join(".moru/claude-pretool-gate");
    LocalState::safe_path(project, &markers)?;
    let stamp = |suffix: &str| modified(&markers.join(format!("{marker}.{suffix}")));
    let Some(edited) = stamp("edited")? else {
        return Some("none");
    };
    if limit.is_some_and(|limit| now - edited > limit) {
        return Some("stale");
    }
    for (suffix, answer) in [
        ("stop-blocked", "reported"),
        ("finished", "finished"),
        ("settled", "settled"),
    ] {
        // A close or report speaks only for edits that already existed.
        if stamp(suffix)?.is_some_and(|time| edited <= time) {
            return Some(answer);
        }
    }
    let shared = project.join(".moru/finish.json");
    if modified(&shared)?.is_some_and(|time| edited <= time) && names_session(&shared, session) {
        return Some("shared");
    }
    Some("owed")
}

/// Python compares these times as floats, so equal floats must stay equal here.
fn modified(path: &Path) -> Option<Option<f64>> {
    match fs::symlink_metadata(path) {
        Ok(meta) if meta.is_file() => {
            Some(Some(meta.mtime() as f64 + 1e-9 * meta.mtime_nsec() as f64))
        }
        Err(error) if error.kind() == ErrorKind::NotFound => Some(None),
        _ => None,
    }
}

fn names_session(finish: &Path, session: &str) -> bool {
    LocalState::read(finish, MAX_FINISH_BYTES)
        .and_then(|text| serde_json::from_str::<Value>(&text).ok())
        .is_some_and(|value| {
            let bound = value
                .get("runtime_session")
                .and_then(|s| s.get("session_id"));
            bound.and_then(Value::as_str) == Some(session)
        })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        env,
        fs::FileTimes,
        path::PathBuf,
        time::{Duration, UNIX_EPOCH},
    };

    const FINISH: &str = r#"{"runtime_session":{"runtime":"claude","session_id":"bound"}}"#;

    fn project(name: &str) -> PathBuf {
        let base = env::temp_dir().join(format!("moru-claude-stop-{name}-{}", std::process::id()));
        fs::create_dir_all(base.join(".moru/claude-pretool-gate")).unwrap();
        fs::create_dir_all(base.join(".moru/runs")).unwrap();
        let base = fs::canonicalize(base).unwrap();
        for lock in [".state.lock.lock", ".run-registry.json.lock"] {
            fs::write(base.join(".moru").join(lock), "").unwrap();
        }
        let registry = r#"{"schema_version":1,"runs":[]}"#;
        fs::write(base.join(".moru/run-registry.json"), registry).unwrap();
        base
    }

    fn mark(project: &Path, name: &str, text: &str, seconds: f64) {
        let path = project.join(".moru").join(name);
        fs::write(&path, text).unwrap();
        let time = UNIX_EPOCH + Duration::from_secs_f64(seconds);
        let file = fs::File::options().write(true).open(path).unwrap();
        file.set_times(FileTimes::new().set_modified(time)).unwrap();
    }

    fn row(project: &Path) -> Value {
        json!({"project": project, "state_dir": project.join(".moru"), "legacy_key": "0",
            "runtime": "claude", "session": "bound", "states": ["running"], "max_age": null})
    }

    #[test]
    fn only_a_marker_at_least_as_new_as_the_edit_answers_for_it() {
        let base = project("edits");
        let state = |limit| edit_state(&base, "bound", "bound", 200_000.0, limit).unwrap();
        assert_eq!(state(None), "none");
        mark(&base, "claude-pretool-gate/bound.edited", "", 1000.5);
        assert_eq!(state(None), "owed");
        assert_eq!(state(Some(199_000.0)), "owed");
        assert_eq!(state(Some(198_999.0)), "stale");
        mark(&base, "finish.json", FINISH, 1000.5);
        assert_eq!(state(None), "shared");
        mark(
            &base,
            "finish.json",
            &FINISH.replace("bound", "other"),
            1001.0,
        );
        assert_eq!(state(None), "owed");
        for (suffix, answer) in [
            ("settled", "settled"),
            ("finished", "finished"),
            ("stop-blocked", "reported"),
        ] {
            let name = format!("claude-pretool-gate/bound.{suffix}");
            mark(&base, &name, "", 1000.0);
            assert_eq!(state(None), "owed", "{suffix} is older than the edit");
            mark(&base, &name, "", 1000.5);
            assert_eq!(state(None), answer);
            fs::remove_file(base.join(".moru").join(&name)).unwrap();
        }
        fs::create_dir(base.join(".moru/claude-pretool-gate/bound.finished")).unwrap();
        assert!(edit_state(&base, "bound", "bound", 0.0, None).is_none());
        fs::remove_dir_all(base).unwrap();
    }

    #[test]
    fn an_uncertain_project_is_null_without_hiding_the_others() {
        let base = project("rows");
        let mut foreign = row(&base);
        foreign["session"] = json!("other");
        let input = json!({"session": "bound", "marker": "bound", "now": 5.0,
            "reviews": base.join("reviews"), "projects": [foreign, row(&base)]});
        let known = json!({"claim": null, "edits": "none"});
        assert_eq!(
            ClaudeStopContext::probe(&input).unwrap(),
            json!({"pending": null, "reviewed": 0, "projects": [null, known]})
        );
        for (field, value) in [
            ("marker", json!("../bound")),
            ("marker", json!("")),
            ("reviews", json!("relative")),
            ("projects", json!([])),
            ("projects", json!(vec![row(&base); MAX_PROJECTS + 1])),
            ("extra", json!(1)),
        ] {
            let mut changed = input.clone();
            changed[field] = value;
            assert!(ClaudeStopContext::probe(&changed).is_none(), "{field}");
        }
        fs::remove_dir_all(base).unwrap();
    }
}
