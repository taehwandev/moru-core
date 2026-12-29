//! owner: quiet v2 Stop interruption under the project and registry locks;
//! allowed imports: Stop evidence, capsule observations, Git reads, JSON, atomic siblings and UTC;
//! forbidden imports: continuation grants, delivery, completion and checkpoint writers;
//! callers/tests: StopState and test_native_stop; verification: isolated byte parity and pre-effect replay.
use super::{missing, Claim, State};
use crate::{
    atomic_sibling::AtomicSibling,
    completion_process::{capsule_binding::CapsuleBinding, capsule_refresh_cli::CapsuleRefresh},
    gitrun::GitRead,
    pending_publication_receipt::PendingPublicationReceipt as Artifact,
    python_json::PythonJson,
    route_identity::RouteIdentity,
    status_snapshot::StatusSnapshot,
};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{ffi::CString, fs::File, io::Read, path::Path};

// Like agent_run_interruption._matches, never revive a superseded claim.
fn unique_run(registry: &Value, selected: &Value) -> Option<usize> {
    let rows = registry["runs"].as_array()?;
    let mut active = rows
        .iter()
        .enumerate()
        .filter(|(_, r)| r["state"] == "running" && r["run_id"] == *selected);
    let (index, run) = active.next()?;
    if active.next().is_some() || run["evidence_name"] != "preflight.json" {
        return None;
    }
    for (i, other) in rows.iter().enumerate() {
        other["resume_generation"].as_u64()?;
        if i != index
            && (other["run_id"] == run["run_id"] || other["evidence_key"] == run["evidence_key"])
        {
            return None;
        }
    }
    Some(index)
}

fn reconciled(packet: &Value, command: &str) -> Option<()> {
    let work = packet.get("work")?;
    let checkpoint = packet.get("checkpoint")?;
    packet["generation"].as_u64()?;
    packet["updated_at"].as_str()?;
    checkpoint["mutation_count"].as_u64()?;
    checkpoint["initial_head"].as_str()?;
    checkpoint.get("first_unfinished")?;
    checkpoint.get("last_completed")?;
    for field in [
        "non_goals",
        "decisions",
        "changed_scope",
        "inspected_scope",
        "verification",
    ] {
        work[field].as_array()?;
    }
    let objective = work.get("objective")?.as_str()?;
    if objective.trim().is_empty() || work.get("requirements").is_some() || command == "commit" {
        return None;
    }
    let criteria = match work.get("acceptance_criteria") {
        None => false,
        Some(items) => !items.as_array()?.is_empty(),
    };
    // The placeholder can trigger scope_unreconciled even without remaining work.
    (criteria || objective != format!("{command} workflow")).then_some(())
}

// A clean strong snapshot means Python would not rewrite the checkpoint or
// reset verification. Limit the second Git observation to the trusted Core.
fn unchanged(project: &Path, core: &Path, evidence: &Value, packet: &Value) -> Option<()> {
    let rules = Path::new(evidence["rules"].as_str()?);
    if rules != project && rules != core {
        return None;
    }
    let current = CapsuleRefresh::observe_stop(project)?;
    let drift = packet.get("drift")?;
    if drift["project"] != current {
        return None;
    }
    let other = if rules == project {
        current
    } else {
        CapsuleRefresh::observe_stop(core)?
    };
    (drift["rules"] == other).then_some(())
}

pub(super) fn interrupt(
    project: &Path,
    core: &Path,
    runtime: &str,
    session: &str,
    mut registry: Value,
    claim: Claim,
) -> Option<()> {
    let index = unique_run(&registry, &claim.packet["run_id"])?;
    let run = &registry["runs"][index];
    let id = run["run_id"].as_str()?;
    let local = project.join(".moru");
    let directory = local.join("runs").join(id);
    let path = directory.join("preflight.json");
    let checkpoint = directory.join("continuation.json");
    // quiet_claim already checked the run id, session generation, receipt
    // absence and checkpoint mode. Require canonical local discovery as well.
    if project.canonicalize().ok()?.as_os_str() != project.as_os_str()
        || !missing(&local.join("runs/.git"))?
        || !missing(&directory.join(".git"))?
        || !missing(&directory.join("exhaustive-manifest.json"))?
        || !missing(&directory.join("publication-blocked.json"))?
        || run["project_id"] != format!("{:x}", Sha256::digest(project.to_str()?.as_bytes()))
        || run["evidence_key"]
            != format!(
                "{:x}",
                Sha256::digest(format!(".moru/runs/{id}/preflight.json"))
            )
    {
        return None;
    }
    // Checkpoint writers take this lock first, so never wait for it here.
    let _transaction = State::lock(&directory.join(".checkpoint-transaction.lock"))?;
    // The matching running claim was parsed and hash-bound under the registry
    // lock. Reuse it only if both files are still byte-identical here.
    let Claim {
        raw,
        evidence,
        packet_text,
        mut packet,
    } = claim;
    if State::read(&path, 1024 * 1024)? != raw
        || State::read(&checkpoint, 24 * 1024)? != packet_text
    {
        return None;
    }
    packet.sort_all_objects();
    if serde_json::to_string(&packet).ok()? != packet_text {
        return None;
    }
    let command = evidence["route"]["command"].as_str()?;
    reconciled(&packet, command)?;
    let snapshot = evidence.get("execution_snapshot")?;
    let binding = CapsuleBinding::fingerprint(&json!({"kind":"preflight", "record":snapshot}))?;
    let parsed = PythonJson::parse(&raw)?;
    if evidence["runtime_session"]["session_id"] != session
        || evidence["runtime_session"]["runtime"] != runtime
        || evidence["runtime_session"]
            .get("resume_generation")
            .unwrap_or(&json!(0))
            != &run["resume_generation"]
        || evidence["route"]["lifecycle_version"] != 2
        || evidence["project"] != project.to_str()?
        || run["command"] != command
        || run["route_fingerprint"] != RouteIdentity::route_hash(parsed.get("route")?.as_object()?)?
        || run["route_fingerprint"] != snapshot["route_fingerprint"]
        || run["request_fingerprint"] != snapshot["request_fingerprint"]
        || packet["binding"]["binding_sha256"] != binding["sha256"]
        || !Artifact::artifact_safe(&registry)
        || !Artifact::safe_artifact_text(local.join("run-registry.json").to_str()?)
    {
        return None;
    }
    let dir = AtomicSibling::open_directory(&local)?;
    State::safe_path(&local, &local.join(".state.lock"))?;
    for name in [c".state.lock.lock", c".run-registry.json.lock"] {
        AtomicSibling::open_relative(&dir, name, libc::O_RDWR | libc::O_APPEND)?;
    }
    GitRead::run(
        project.to_str()?,
        &["check-ignore", "-q", checkpoint.to_str()?],
    )
    .ok()??;
    unchanged(project, core, &evidence, &packet)?;
    let original = Artifact::encode(registry.clone())?;
    if State::read(&local.join("run-registry.json"), 1024 * 1024)? != original
        || State::read(&path, 1024 * 1024)? != raw
        || State::read(&checkpoint, 24 * 1024)? != packet_text
    {
        return None;
    }
    let row = &mut registry["runs"][index];
    row["state"] = Value::from("interrupted");
    row["updated_at"] = Value::from(StatusSnapshot::capture_time()?);
    let bytes = Artifact::encode(registry)?;
    let mut nonce = [0u8; 16];
    File::open("/dev/urandom")
        .ok()?
        .read_exact(&mut nonce)
        .ok()?;
    let temp = CString::new(format!(
        "run-registry.json.{:032x}.tmp",
        u128::from_be_bytes(nonce)
    ))
    .ok()?;
    // record_turn_boundary lets a v2 turn end even on write failure. Never
    // replay after attempting the one atomic effect.
    let _ = AtomicSibling::Private.replace(&dir, &temp, c"run-registry.json", bytes.as_bytes());
    Some(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stop_never_interrupts_an_ambiguous_or_superseded_run() {
        let run = json!({"state":"running", "evidence_name":"preflight.json", "run_id":"a",
                         "evidence_key":"key", "resume_generation":0});
        assert_eq!(unique_run(&json!({"runs":[run]}), &run["run_id"]), Some(0));
        for state in ["completed", "cancelled", "running"] {
            let mut other = run.clone();
            other["state"] = Value::from(state);
            other["run_id"] = Value::from("b");
            assert!(unique_run(&json!({"runs":[run, other]}), &run["run_id"]).is_none());
        }
    }
}
