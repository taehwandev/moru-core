//! owner: writable session proof; allowed imports: local state, std, SHA-256, serde_json;
//! forbidden imports: writes, transcript ingestion; callers/tests: pretool_edit, test_native_pretool_edits;
//! verification: replay on stale, conflicting, read-only or ambiguous evidence.
use super::{absent, State};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{env, fs, path::Path};

fn digest(text: &str) -> String {
    format!("{:x}", Sha256::digest(text.as_bytes()))
}

// Both existing registry locks are held by the caller through the final path check.
pub(super) fn admitted(root: &Path, runtime: &str, session: &str, payload: &Value) -> Option<()> {
    let state = root.join(".moru");
    let registry: Value =
        serde_json::from_str(&State::read(&state.join("run-registry.json"), 1048576)?).ok()?;
    let (run, history) = registry.get("runs")?.as_array()?.split_last()?;
    let id = run.get("run_id")?.as_str()?;
    let relative = format!(".moru/runs/{id}/preflight.json");
    if registry["schema_version"] != 1
        || run["state"] != "running"
        || history.iter().any(|r| {
            !matches!(r["state"].as_str(), Some("completed" | "cancelled"))
                || r["evidence_key"] == run["evidence_key"]
        })
        || id.len() != 32
        || !id.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
        || run["project_id"] != digest(root.to_str()?)
        || run["evidence_name"] != "preflight.json"
        || run["evidence_key"] != digest(&relative)
        || run["resume_generation"] != 0
    {
        return None;
    }
    let path = root.join(relative);
    let dir = path.parent()?;
    State::safe_path(root, &path)?;
    for folder in [&state, dir.parent()?, dir] {
        fs::read_dir(folder).ok()?;
        absent(&folder.join(".git"))?;
    }
    let age = fs::metadata(&path).ok()?.modified().ok()?.elapsed().ok()?;
    let evidence: Value = serde_json::from_str(&State::read(&path, 1048576)?).ok()?;
    let bound = &evidence["runtime_session"];
    let route = &evidence["route"];
    let intent = &route["request_classification"]["intent_envelope"];
    if evidence["project"] != root.to_str()?
        || evidence["agent_run_id"] != id
        || bound["runtime"] != runtime
        || bound["session_id"] != session
        || bound.get("resume_generation").is_some_and(|v| v != 0)
        || evidence["execution_mode"]["read_only"] != false
        || route["command"] != run["command"]
        || !matches!(
            route["command"].as_str()?,
            "build" | "small-change" | "bugfix" | "feature" | "refactor" | "task"
        )
        || !route["blocking"].as_array()?.is_empty()
        || !route["missing"].as_array()?.is_empty()
        || intent["authority"] != "envelope"
        || intent["schema_valid"] != true
        || intent["envelope_present"] != true
        || !intent["failures"].as_array()?.is_empty()
        || !matches!(
            intent["effective_effect"].as_str()?,
            "local_write" | "git_write"
        )
        || age.as_secs() >= 86400
    {
        return None;
    }
    for key in ["request_fingerprint", "route_fingerprint"] {
        if run[key].as_str()?.len() != 64 || evidence["execution_snapshot"][key] != run[key] {
            return None;
        }
    }
    quiet_docs(root, dir, payload)
}

fn quiet_docs(root: &Path, dir: &Path, payload: &Value) -> Option<()> {
    // Only the exact checklist emitted by core_profile_setup, with env precedence.
    let core = match env::var_os("MORU_WORKFLOW_PROFILE") {
        Some(value) => value == "core",
        None => State::read(&root.join("AGENTS.md"), 65536).is_some_and(|text| {
            text.split_once("<!-- BEGIN MANAGED MORU CORE ROUTING -->")
                .is_some_and(|(_, body)| {
                    body.starts_with("\n<!-- moru-profile: core -->\n")
                        && body.contains("<!-- END MANAGED MORU CORE ROUTING -->")
                })
        }),
    };
    if core {
        if let Some(path) = payload.get("transcript_path") {
            State::safe_path(Path::new("/"), Path::new(path.as_str()?))?;
        }
        return Some(());
    }
    // A transcript can trigger both redelivery and the compaction words writer.
    // Without one, a completed delivery at offset zero is a no-op.
    if payload.get("transcript_path").is_some() {
        return None;
    }
    let _lock = State::lock(&dir.join("required-docs-delivered.json.lock"))?;
    let file = dir.join("required-docs-delivered.json");
    let marker: Value = serde_json::from_str(&State::read(&file, 65536)?).ok()?;
    (marker["transcript_bytes"].as_u64()? == 0
        && marker["redeliveries"].as_u64()? <= 3
        && marker["delivered"].as_array()?.iter().all(Value::is_string))
    .then_some(())
}
