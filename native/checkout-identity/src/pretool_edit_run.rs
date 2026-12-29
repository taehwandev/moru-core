//! owner: writable session proof; allowed imports: local state, std, SHA-256, serde_json;
//! forbidden imports: writes, transcript ingestion; callers/tests: pretool_edit, test_native_pretool_edits;
//! verification: replay on stale, conflicting, read-only or ambiguous evidence.
use super::{absent, State};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
};

fn digest(text: &str) -> String {
    format!("{:x}", Sha256::digest(text.as_bytes()))
}

// Compare the selected row and the exact evidence on re-entry. A peer's
// terminal transition must not invalidate an unrelated live admission.
#[derive(PartialEq)]
pub(super) struct Admission {
    pub(super) directory: PathBuf,
    claim: Value,
    receipt: Option<String>,
    pub(super) evidence: String,
}

impl Admission {
    pub(super) fn opening(root: &Path, session: &str) -> Option<Self> {
        let registry = registry(root)?;
        let rows = registry["runs"].as_array()?;
        let (row, receipt) = if std::env::var_os("MORU_SUB_RUN_EVIDENCE").is_some() {
            let (row, receipt) = crate::quiet_hook_process::Opening::worker(root, rows, session)?;
            (row, Some(receipt))
        } else {
            (
                super::adopted::identity::Identity::interactive(root, rows, "claude", session)?,
                None,
            )
        };
        let mut admission = validated(
            root,
            "claude",
            session,
            false,
            row,
            Some(row["resume_generation"].as_u64()?),
        )?;
        admission.receipt = receipt;
        Some(admission)
    }
    // Both existing registry locks are held by the caller through the final path check.
    pub(super) fn edit(root: &Path, runtime: &str, session: &str, patch: bool) -> Option<Self> {
        let registry = registry(root)?;
        let rows = registry["runs"].as_array()?;
        if patch && cfg!(target_os = "macos") {
            use super::adopted::identity::Identity;
            let run = if std::env::var_os("MORU_SUB_RUN_EVIDENCE").is_some() {
                Identity::adopted_row(root, &std::env::var("MORU_CORE_RUN_ID").ok()?, rows)?
            } else {
                Identity::interactive(root, rows, runtime, session)?
            };
            return validated(root, runtime, session, true, run, None);
        }
        let (run, history) = rows.split_last()?;
        if history.iter().any(|r| {
            !matches!(r["state"].as_str(), Some("completed" | "cancelled"))
                || r["evidence_key"] == run["evidence_key"]
        }) {
            return None;
        }
        validated(root, runtime, session, patch, run, None)
    }

    // Use the same canonical evidence matcher as registered_session_matches.
    // A duplicate key, ambiguous owner, or noncanonical active claim needs
    // Python's compatibility walk. Neither lock is acquired by the matcher.
    pub(super) fn bash(root: &Path, runtime: &str, session: &str) -> Option<Self> {
        let registry = registry(root)?;
        let mut keys = std::collections::HashSet::new();
        let mut active = Vec::new();
        let mut claims = Vec::new();
        let mut generations = Vec::new();
        for run in registry["runs"].as_array()? {
            let key = run.get("evidence_key")?.as_str()?;
            if !keys.insert(key) {
                return None;
            }
            match run["state"].as_str()? {
                "completed" | "cancelled" => continue,
                "running" | "resuming" | "paused" => {}
                _ => return None,
            }
            active.push(run);
            claims.push(json!([key, run["run_id"], run["evidence_name"]]));
            generations.push(run["resume_generation"].as_i64()?);
        }
        let payload = json!({"project":root,"runtime":runtime,"session":session,
            "claims":claims,"generations":generations});
        let matched =
            crate::registry_read::RegistryRead::inspect("evidence-session-matches", &payload)?;
        let [index] = matched.as_array()?.as_slice() else {
            return None;
        };
        validated(
            root,
            runtime,
            session,
            false,
            active.get(index.as_u64()? as usize)?,
            None,
        )
    }
}

fn registry(root: &Path) -> Option<Value> {
    let state = root.join(".moru");
    let registry: Value =
        serde_json::from_str(&State::read(&state.join("run-registry.json"), 1048576)?).ok()?;
    (registry["schema_version"] == 1).then_some(registry)
}

fn validated(
    root: &Path,
    runtime: &str,
    session: &str,
    patch: bool,
    run: &Value,
    opening_generation: Option<u64>,
) -> Option<Admission> {
    let state = root.join(".moru");
    let generation = if let Some(generation) = opening_generation {
        generation
    } else if patch && runtime == "codex" {
        if std::env::var_os("MORU_SUB_RUN_EVIDENCE").is_some() {
            1
        } else if cfg!(target_os = "macos") {
            run["resume_generation"].as_u64()?
        } else {
            0
        }
    } else {
        0
    };
    let id = run.get("run_id")?.as_str()?;
    let relative = format!(".moru/runs/{id}/preflight.json");
    if run["state"] != "running"
        || id.len() != 32
        || !id.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
        || run["project_id"] != digest(root.to_str()?)
        || run["evidence_name"] != "preflight.json"
        || run["evidence_key"] != digest(&relative)
        || run["resume_generation"] != generation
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
    let raw = State::read(&path, 1048576)?;
    let evidence: Value = serde_json::from_str(&raw).ok()?;
    let bound = &evidence["runtime_session"];
    let route = &evidence["route"];
    let intent = &route["request_classification"]["intent_envelope"];
    if opening_generation.is_some()
        && std::env::var_os("MORU_SUB_RUN_EVIDENCE").is_some()
        && (evidence.get("sub_run_rebind").is_some()
            || bound != &json!({"runtime":"claude","session_id":session,"resume_generation":1}))
    {
        return None;
    }
    if evidence["project"] != root.to_str()?
        || evidence["agent_run_id"] != id
        || bound["runtime"] != runtime
        || bound["session_id"] != session
        || bound
            .get("resume_generation")
            .map_or(generation != 0, |v| v != generation)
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
    if patch {
        settled_patch(dir, id, &digest(&raw))?;
    }
    Some(Admission {
        directory: dir.to_owned(),
        claim: run.clone(),
        receipt: None,
        evidence: raw,
    })
}

// Codex never opens a mutation bracket. Limit this path to the settled
// preflight bytes seen by the packet. Never trust a packet to grant entry.
fn settled_patch(dir: &Path, run: &str, preflight: &str) -> Option<()> {
    absent(&dir.join(".mutation-baseline.json"))?;
    let path = dir.join("continuation.json");
    let meta = fs::symlink_metadata(&path).ok()?;
    if !meta.is_file() || meta.nlink() != 1 || meta.mode() & 0o077 != 0 {
        return None;
    }
    let packet: Value = serde_json::from_str(&State::read(&path, 24 * 1024)?).ok()?;
    let binding = packet.get("binding")?;
    (packet["schema_version"] == 1
        && packet["storage_class"] == "project_local_never_sync"
        && packet["run_id"] == run
        && packet.get("checkpoint")?.get("mutation_pending")?.is_null()
        && binding["kind"] == "preflight_snapshot"
        && binding["filename"] == "preflight.json"
        && binding["file_sha256"] == preflight)
        .then_some(())
}
