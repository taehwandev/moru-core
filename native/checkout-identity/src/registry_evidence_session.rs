//! owner: session and resume-generation validation for canonical run evidence;
//! allowed imports: canonical candidates, bounded state reads, Python whitespace and JSON;
//! forbidden imports: owner selection, registry mutation and worker admission;
//! callers/tests: private registry probe, Codex Stop snapshot and native registry/session parity;
//! verification: exact session, aliases, generation defaults and compatibility replay.
use super::RegistryRead;
use crate::{callback_state::LocalState, python_text::PythonText};
use serde_json::{json, Value};
use std::path::Path;

impl RegistryRead {
    pub(super) fn completed_session_evidence(payload: &Value) -> Option<Value> {
        if payload.as_object()?.len() != 5 {
            return None;
        }
        Self::session_evidence(payload, &json!(["completed"]))
    }

    /// Match one exact session against every claim whose latest state is in `states`.
    pub(crate) fn session_evidence(payload: &Value, states: &Value) -> Option<Value> {
        let project = payload.get("project")?.as_str()?;
        let state = payload.get("state_dir")?.as_str()?;
        let runtime = payload.get("runtime")?.as_str()?;
        let session = payload.get("session")?.as_str()?;
        if Path::new(project).join(".moru") != Path::new(state)
            || runtime.is_empty()
            || session.is_empty()
        {
            return None;
        }
        // Existing snapshot code releases both locks before any evidence file is read.
        let snapshot = Self::inspect(
            "bindings",
            &json!({
                "state_dir": state, "legacy_key": payload.get("legacy_key")?.as_str()?,
                "states": states,
            }),
        )?;
        let rows = snapshot.as_array()?;
        if rows.len() > 256 {
            return None;
        }
        if rows.is_empty() {
            return Some(json!({"claims": [], "matches": []}));
        }
        let mut claims = Vec::with_capacity(rows.len());
        let mut generations = Vec::with_capacity(rows.len());
        for row in rows {
            let [key, run] = row.as_array()?.as_slice() else {
                return None;
            };
            claims.push([key, run.get("run_id")?, run.get("evidence_name")?]);
            generations.push(run.get("resume_generation")?.as_i64()?);
        }
        let matches = Self::evidence_session_matches(&json!({
            "project": project, "claims": claims, "generations": generations,
            "runtime": runtime, "session": session,
        }))?;
        Some(json!({"claims": claims, "matches": matches}))
    }

    pub(super) fn evidence_session_matches(payload: &Value) -> Option<Value> {
        if payload.as_object()?.len() != 5 {
            return None;
        }
        let expected_runtime = runtime_name(payload.get("runtime"))?;
        let session = payload.get("session")?.as_str()?;
        let generations = payload.get("generations")?.as_array()?;
        if expected_runtime.is_empty()
            || session.is_empty()
            || generations.len() != payload.get("claims")?.as_array()?.len()
        {
            return None;
        }
        let mut remaining = 8 * 1024 * 1024;
        let mut matched = Vec::new();
        for (path, index) in Self::canonical_evidence_paths(payload)? {
            let generation = generations[index].as_i64()?;
            let raw = LocalState::read(&path, remaining)?;
            remaining -= raw.len() as u64;
            let evidence: Value = serde_json::from_str(&raw).ok()?;
            if binding_matches(&evidence, &expected_runtime, session, generation)? {
                matched.push(index);
            }
        }
        Some(json!(matched))
    }
}

fn binding_matches(
    evidence: &Value,
    runtime: &str,
    session: &str,
    generation: i64,
) -> Option<bool> {
    let Some(bound) = evidence.get("runtime_session").and_then(Value::as_object) else {
        return Some(false);
    };
    if bound.get("session_id").and_then(Value::as_str) != Some(session) {
        return Some(false);
    }
    let bound_runtime = runtime_name(bound.get("runtime"))?;
    if bound_runtime != runtime && bound_runtime != "cli" && runtime != "cli" {
        return Some(false);
    }
    Some(match bound.get("resume_generation") {
        None => generation == 0,
        Some(Value::Number(value)) => value.as_i64()? == generation,
        Some(Value::Bool(value)) => i64::from(*value) == generation,
        _ => false,
    })
}

fn runtime_name(value: Option<&Value>) -> Option<String> {
    let name = match value {
        None | Some(Value::Null) => "",
        Some(value) => value.as_str()?.trim_matches(PythonText::whitespace),
    };
    if !name.is_ascii() {
        return None;
    }
    let name = name.to_ascii_lowercase();
    Some(if name == "agy" {
        "antigravity".into()
    } else {
        name
    })
}
