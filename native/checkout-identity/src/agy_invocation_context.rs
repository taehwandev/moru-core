//! owner: one AGY model step's decoded request, compaction count and active run of each workspace.
//! allowed imports: AGY request decoding, transcript scans, Codex Stop run claims, paths, hashing and JSON.
//! forbidden imports: writes, Git, environment, clocks, delivery markers, guidance text and tool verdicts.
//! callers/tests: completion_process; agy_required_docs_hook, agy_hook_adapter and their focused tests.
//! verification: module tests, Python reference parity, reply replay and fallback on decline.
use super::codex_stop_context::CodexStopContext;
use crate::{doc_transcript::DocTranscript, doc_transcript_process::agy_doc_request};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{fs, path::Path};

const MAX_WORKSPACES: usize = 8;

pub(super) struct AgyInvocationContext;

impl AgyInvocationContext {
    /// An uncertain count or run is null on its own, so Python reads only that fact again.
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let fields = payload.as_object()?;
        let event = fields.get("event")?;
        if fields.len() != 3 || event.as_object()?.len() != 3 {
            return None;
        }
        let states = fields.get("states")?;
        let digits = usize::try_from(fields.get("digit_limit")?.as_u64()?).ok()?;
        let request = agy_doc_request::decode(json!({"payload": event}).as_object()?)?;
        let session = request.get(0)?.as_str()?;
        let workspaces = request.get(1)?.as_array()?;
        if workspaces.len() > MAX_WORKSPACES {
            return None;
        }
        let runs: Vec<_> = workspaces
            .iter()
            .map(|workspace| active_run(workspace, session, states))
            .collect();
        let compactions = compactions(event, digits);
        Some(json!({"request": request, "compactions": compactions, "runs": runs}))
    }
}

fn compactions(event: &Value, digits: usize) -> Option<usize> {
    let transcript = Path::new(event.get("transcriptPath")?.as_str()?);
    if !transcript.is_absolute() {
        return None;
    }
    DocTranscript::agy_compaction_count(transcript, digits)
}

/// Name the nearest project above a workspace and this conversation's only active claim in it.
/// Null states mean that a launcher binding decides the run, which only Python may follow.
fn active_run(workspace: &Value, session: &str, states: &Value) -> Option<Value> {
    states.as_array()?;
    let nearest = DocTranscript::nearest_registry_project(Path::new(workspace.as_str()?))?;
    let Some(project) = nearest.get(0) else {
        return Some(json!({"project": null, "claim": null}));
    };
    let root = fs::canonicalize(project.as_str()?).ok()?;
    let claim = CodexStopContext::active_claim(&json!({
        "project": root.to_str()?, "state_dir": root.join(".moru").to_str()?,
        "legacy_key": format!("{:x}", Sha256::digest(".moru/preflight.json")),
        "runtime": "antigravity", "session": session, "states": states,
    }))?;
    Some(json!({"project": project, "claim": claim}))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{env, path::PathBuf};

    const ID: &str = "0123456789abcdef0123456789abcdef";
    const CHECKPOINT: &str = r##"{"type":"CHECKPOINT","content":"# Resuming from a compaction"}"##;

    fn fixture(name: &str) -> PathBuf {
        let base = env::temp_dir().join(format!("moru-agy-step-{name}-{}", std::process::id()));
        let run = base.join("project/.moru/runs").join(ID);
        fs::create_dir_all(&run).unwrap();
        fs::create_dir_all(base.join("project/app/src")).unwrap();
        fs::create_dir_all(base.join("plain")).unwrap();
        let state = base.join("project/.moru");
        for lock in [".state.lock.lock", ".run-registry.json.lock"] {
            fs::write(state.join(lock), "").unwrap();
        }
        let row = json!({"run_id": ID, "evidence_name": "preflight.json",
            "evidence_key": claim()[0], "state": "running"});
        let registry = json!({"schema_version": 1, "runs": [row]});
        fs::write(state.join("run-registry.json"), registry.to_string()).unwrap();
        let bound = json!({"runtime_session": {"runtime": "agy", "session_id": "bound"}});
        fs::write(run.join("preflight.json"), bound.to_string()).unwrap();
        let rows = format!("{CHECKPOINT}\n{{\"type\":\"PLANNER_RESPONSE\"}}\n{CHECKPOINT}\n");
        fs::write(base.join("transcript.jsonl"), rows).unwrap();
        fs::canonicalize(base).unwrap()
    }

    fn claim() -> Value {
        let key = Sha256::digest(format!(".moru/runs/{ID}/preflight.json"));
        json!([format!("{key:x}"), ID, "preflight.json"])
    }

    fn input(base: &Path, workspaces: &[&str]) -> Value {
        let workspaces: Vec<_> = workspaces.iter().map(|name| base.join(name)).collect();
        json!({"event": {"conversationId": "bound", "workspacePaths": workspaces,
                "transcriptPath": base.join("transcript.jsonl")},
            "states": ["paused", "resuming", "running"], "digit_limit": 0})
    }

    #[test]
    fn one_step_names_its_request_compactions_and_each_workspace_run() {
        let base = fixture("facts");
        let mut step = input(&base, &["plain", "project/app/src"]);
        let project = base.join("project");
        let reply = AgyInvocationContext::probe(&step).unwrap();
        let event = &step["event"];
        let request = json!(["bound", event["workspacePaths"], event["transcriptPath"]]);
        assert_eq!(reply["request"], request);
        assert_eq!(reply["compactions"], 2);
        let known =
            json!([{"project": null, "claim": null}, {"project": project, "claim": claim()}]);
        assert_eq!(reply["runs"], known);
        step["event"]["conversationId"] = json!("foreign");
        let reply = AgyInvocationContext::probe(&step).unwrap();
        assert_eq!(reply["runs"][1], json!({"project": project, "claim": null}));
        fs::remove_dir_all(base).unwrap();
    }

    #[test]
    fn an_uncertain_fact_is_null_without_hiding_the_others() {
        let base = fixture("partial");
        let step = input(&base, &["project"]);
        let changed = |path: &[&str], value: Value| {
            let mut step = step.clone();
            *path.iter().fold(&mut step, |at, key| &mut at[*key]) = value;
            AgyInvocationContext::probe(&step)
        };
        for transcript in [
            json!(null),
            json!("transcript.jsonl"),
            json!(base.join("gone")),
        ] {
            let reply = changed(&["event", "transcriptPath"], transcript).unwrap();
            assert_eq!(reply["compactions"], Value::Null);
            assert_eq!(reply["runs"][0]["claim"], claim());
        }
        let bound = changed(&["states"], json!(null)).unwrap();
        assert_eq!(
            (&bound["compactions"], &bound["runs"]),
            (&json!(2), &json!([null]))
        );
        let relative = changed(&["event", "workspacePaths"], json!(["project"])).unwrap();
        assert_eq!(relative["runs"], json!([null]));
        for (path, value) in [
            (vec!["event"], json!([])),
            (vec!["event", "conversationId"], json!(1)),
            (vec!["event", "workspacePaths"], json!([1])),
            (
                vec!["event", "workspacePaths"],
                json!(vec!["/a"; MAX_WORKSPACES + 1]),
            ),
            (vec!["event", "extra"], json!(1)),
            (vec!["digit_limit"], json!(-1)),
            (vec!["extra"], json!(1)),
        ] {
            assert!(changed(&path, value).is_none(), "{path:?}");
        }
        fs::write(base.join("project/.moru/run-registry.json"), "{").unwrap();
        let broken = AgyInvocationContext::probe(&step).unwrap();
        assert_eq!(
            (&broken["compactions"], &broken["runs"]),
            (&json!(2), &json!([null]))
        );
        fs::remove_dir_all(base).unwrap();
    }
}
