//! owner: HQ sub-run preflight admission and bound start-evidence reads.
//! allowed imports: read-only DiscoveryFs resolution, the bounded regular-file reader and JSON.
//! forbidden imports: writes, subprocesses, Git, environment, approval records and prompt text.
//! callers/tests: completion_process; agent_sub_run_preflight and its focused tests.
//! verification: module tests, Python reference parity, reply replay and fallback on decline.
use crate::{
    discovery_fs::DiscoveryFs,
    python_input_file::{FileRead, PythonInputFile},
};
use serde_json::{json, Value};
use std::path::{Path, PathBuf};

const EFFECTS: &[&str] = &[
    "read",
    "local_write",
    "git_write",
    "external_write",
    "destructive",
];
const APPROVAL_REQUIRED_FROM: usize = 2;
const READONLY_ROUTES: &[&str] = &["review", "triage", "analysis"];
const MAX_EVIDENCE_BYTES: u64 = 4 * 1024 * 1024;

/// Every refusal is a decline, so Python alone words the error and picks its order.
pub(super) struct SubRunPreflight;

impl SubRunPreflight {
    /// Resolve the bound directories and the route and effects the request may use.
    pub(super) fn plan(payload: &Value) -> Option<Value> {
        let fields = payload.as_object()?;
        if fields.len() != 9 {
            return None;
        }
        let path = |key: &str| resolved(fields.get(key)?.as_str()?);
        let text = |key: &str| optional(fields.get(key)?);
        let (project, target) = (path("requesting_project")?, path("target")?);
        let (work, rules) = (path("work")?, path("rules")?);
        let isolation = fields.get("isolation")?.as_str()?;
        if !target.is_dir()
            || !work.is_dir()
            || !rules.join("scripts/agent-hook.py").is_file()
            || !bound_work_dir(&target, &work, isolation, text("req_id")?)
        {
            return None;
        }
        let (route, requested, approved) = effects(
            isolation,
            text("requested_effect")?,
            text("approved_effect")?,
            text("command")?,
        )?;
        Some(json!({
            "requesting_project": project.to_str()?, "target": target.to_str()?,
            "work": work.to_str()?, "rules": rules.to_str()?,
            "route": route, "requested_effect": requested, "approved_effect": approved,
        }))
    }

    /// Report the session and project stamped in evidence that this work directory owns.
    pub(super) fn evidence(payload: &Value) -> Option<Value> {
        let fields = payload.as_object()?;
        if fields.len() != 3 {
            return None;
        }
        let session = fields.get("session_id")?.as_str()?;
        let work = Path::new(fields.get("work")?.as_str()?);
        let evidence = resolved(fields.get("evidence")?.as_str()?)?;
        // A linked runs directory resolves elsewhere and stays with Python.
        if !session_id(session)
            || resolved(work.to_str()?)? != work
            || !evidence.starts_with(work.join(".moru/runs"))
        {
            return None;
        }
        let FileRead::Bytes(bytes) =
            PythonInputFile::read(evidence.as_os_str(), MAX_EVIDENCE_BYTES, false)?
        else {
            return None;
        };
        let stamp: Value = serde_json::from_slice(&bytes).ok()?;
        let stamped = stamp.get("runtime_session")?.get("session_id")?.as_str()?;
        let project = resolved(stamp.get("project")?.as_str()?)?;
        if stamped != session || project != work {
            return None;
        }
        Some(json!({
            "evidence": evidence.to_str()?, "session_id": stamped, "project": project.to_str()?,
        }))
    }
}

fn resolved(path: &str) -> Option<PathBuf> {
    let path = Path::new(path);
    if !path.is_absolute() {
        return None;
    }
    DiscoveryFs::resolve_allow_missing(path)
}

// The outer None declines a malformed field. Python treats empty text as absent.
fn optional(value: &Value) -> Option<Option<&str>> {
    match value {
        Value::Null => Some(None),
        Value::String(text) => Some(Some(text.as_str()).filter(|text| !text.is_empty())),
        _ => None,
    }
}

fn session_id(text: &str) -> bool {
    (1..=128).contains(&text.len())
        && text.bytes().enumerate().all(|(index, byte)| {
            byte.is_ascii_alphanumeric()
                || byte == b'_'
                || (index > 0 && matches!(byte, b'.' | b':' | b'-'))
        })
}

fn bound_work_dir(target: &Path, work: &Path, isolation: &str, req_id: Option<&str>) -> bool {
    let worktrees = target.join(".moru/worktrees");
    match (isolation, req_id) {
        ("worktree", Some(req_id)) => work == worktrees.join(format!("hq-{req_id}")),
        ("worktree", None) => work.parent() == Some(worktrees.as_path()),
        ("readonly" | "shared", _) => work == target,
        _ => false,
    }
}

fn effects<'a>(
    isolation: &str,
    requested: Option<&'a str>,
    approved: Option<&'a str>,
    command: Option<&'a str>,
) -> Option<(&'a str, &'a str, &'a str)> {
    let rank = |name: &str| EFFECTS.iter().position(|effect| *effect == name);
    if isolation == "readonly" {
        let route = command.unwrap_or("review");
        let read = [requested, approved]
            .into_iter()
            .flatten()
            .all(|effect| effect == "read");
        return (read && READONLY_ROUTES.contains(&route)).then_some((route, "read", "read"));
    }
    let requested = requested.unwrap_or("local_write");
    let needed = rank(requested)?;
    let gated = needed >= APPROVAL_REQUIRED_FROM;
    let granted = match approved {
        Some(effect) => rank(effect)?,
        None if gated => return None,
        None => needed,
    };
    if granted > needed || (gated && granted < needed) {
        return None;
    }
    let route = command.unwrap_or(match requested {
        "destructive" => "cleanup",
        "read" => "analysis",
        _ => "feature",
    });
    Some((route, requested, EFFECTS[granted]))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{env, fs, os::unix::fs::symlink};

    fn base(name: &str) -> PathBuf {
        let base = env::temp_dir().join(format!("moru-sub-run-{name}-{}", std::process::id()));
        fs::create_dir_all(&base).unwrap();
        fs::canonicalize(base).unwrap()
    }

    #[test]
    fn effects_never_widen_and_gated_effects_need_the_same_approval() {
        // Columns: isolation, requested, approved, command, resolved text or a decline.
        for (isolation, requested, approved, command, expected) in [
            ("readonly", "", "", "", "review read read"),
            ("readonly", "read", "read", "analysis", "analysis read read"),
            ("readonly", "", "", "feature", ""),
            ("readonly", "local_write", "", "", ""),
            ("readonly", "", "local_write", "", ""),
            ("shared", "", "", "", "feature local_write local_write"),
            ("shared", "", "read", "", "feature local_write read"),
            ("shared", "", "git_write", "", ""),
            ("shared", "read", "", "", "analysis read read"),
            ("worktree", "git_write", "", "", ""),
            ("worktree", "git_write", "local_write", "", ""),
            (
                "worktree",
                "git_write",
                "git_write",
                "commit",
                "commit git_write git_write",
            ),
            (
                "worktree",
                "destructive",
                "destructive",
                "",
                "cleanup destructive destructive",
            ),
            ("worktree", "unknown", "", "", ""),
        ] {
            let some = |text: &'static str| Some(text).filter(|text| !text.is_empty());
            let found = effects(isolation, some(requested), some(approved), some(command))
                .map(|(route, requested, approved)| format!("{route} {requested} {approved}"));
            assert_eq!(
                found.unwrap_or_default(),
                expected,
                "{isolation} {requested} {approved}"
            );
        }
    }

    #[test]
    fn plan_binds_the_exact_worktree_and_declines_every_other_directory() {
        let base = base("plan");
        let (target, rules) = (base.join("target"), base.join("rules"));
        let work = target.join(".moru/worktrees/hq-req-1");
        fs::create_dir_all(&work).unwrap();
        fs::create_dir_all(rules.join("scripts")).unwrap();
        fs::write(rules.join("scripts/agent-hook.py"), "").unwrap();
        symlink(&target, base.join("linked")).unwrap();
        let request = json!({
            "requesting_project": base.join("absent"), "target": base.join("linked"),
            "work": base.join("linked/.moru/worktrees/hq-req-1"), "rules": rules,
            "isolation": "worktree", "req_id": "req-1", "requested_effect": null,
            "approved_effect": null, "command": null,
        });
        let plan = SubRunPreflight::plan(&request).unwrap();
        assert_eq!(plan["target"], json!(target));
        assert_eq!(plan["work"], json!(work));
        assert_eq!(plan["route"], "feature");
        for (field, value, accepted) in [
            ("req_id", json!(null), true),
            ("req_id", json!("req-2"), false),
            ("req_id", json!(1), false),
            ("isolation", json!("shared"), false),
            ("isolation", json!("other"), false),
            ("work", json!(target), false),
            ("work", json!(".moru/worktrees/hq-req-1"), false),
            ("target", json!(base.join("absent")), false),
            ("rules", json!(target), false),
            ("extra", json!(true), false),
        ] {
            let mut input = request.clone();
            input[field] = value;
            let plan = SubRunPreflight::plan(&input);
            assert_eq!(plan.is_some(), accepted, "{field}");
        }
        fs::remove_dir_all(base).unwrap();
    }

    #[test]
    fn evidence_must_belong_to_the_session_project_and_runs_directory() {
        let base = base("evidence");
        let work = base.join("work");
        let run = work.join(".moru/runs/run-1");
        fs::create_dir_all(&run).unwrap();
        let (evidence, outside) = (run.join("preflight.json"), base.join("outside.json"));
        let stamp = json!({"runtime_session": {"session_id": "sess-1"}, "project": work});
        fs::write(&evidence, stamp.to_string()).unwrap();
        fs::write(&outside, stamp.to_string()).unwrap();
        symlink(&outside, run.join("linked.json")).unwrap();
        let request = json!({"evidence": evidence, "work": work, "session_id": "sess-1"});
        assert_eq!(
            SubRunPreflight::evidence(&request),
            Some(json!({"evidence": evidence, "session_id": "sess-1", "project": work}))
        );
        for (field, value) in [
            ("session_id", json!("sess-2")),
            ("session_id", json!("-sess")),
            ("work", json!(base)),
            ("evidence", json!(outside)),
            ("evidence", json!(run.join("linked.json"))),
            ("evidence", json!(run.join("missing.json"))),
            ("evidence", json!(run)),
            ("extra", json!(true)),
        ] {
            let mut input = request.clone();
            input[field] = value;
            assert!(SubRunPreflight::evidence(&input).is_none(), "{field}");
        }
        for text in [
            "{",
            "[]",
            r#"{"runtime_session":{"session_id":"sess-1"}}"#,
            r#"{"runtime_session":{"session_id":"sess-1"},"project":"/"}"#,
            r#"{"runtime_session":null,"project":"/"}"#,
        ] {
            fs::write(&evidence, text).unwrap();
            assert!(SubRunPreflight::evidence(&request).is_none(), "{text}");
        }
        fs::remove_dir_all(base).unwrap();
    }
}
