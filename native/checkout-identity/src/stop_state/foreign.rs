//! owner: read-only proof of an unrelated unfinished Stop claim;
//! allowed imports: Stop state, capsule fingerprint, timestamp, std, JSON and SHA;
//! forbidden imports: continuation, publication and registry writers;
//! callers/tests: StopState, test_native_stop_history; verification: replay and state parity.
use super::{generation, missing, State};
use crate::{completion_process::capsule_binding::CapsuleBinding, overhead_stamp::OverheadStamp};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{fs, os::unix::fs::PermissionsExt, path::Path};

pub(super) struct RetainedPacket(Value);

impl RetainedPacket {
    // paused/resuming participate in active evidence lookup. interrupted/blocked
    // participate in retained turn-boundary matching. Require an unambiguous
    // foreign binding, never age.
    pub(super) fn require_foreign(
        root: &Path,
        path: &Path,
        row: &Value,
        (runtime, session): (&str, &str),
        evidence: &Value,
        raw: &str,
    ) -> Option<()> {
        let bound = evidence.get("runtime_session")?;
        let owner = bound["session_id"].as_str()?;
        let provider = bound["runtime"].as_str()?;
        let id = row["run_id"].as_str()?;
        let snapshot = evidence.get("execution_snapshot")?;
        if owner.is_empty() || owner.trim() != owner
        || !matches!(provider, "codex" | "claude" | "antigravity" | "agy" | "grok" | "cli")
        // Python treats cli as a wildcard for the same session ID.
        || (owner == session && (provider == runtime || provider == "cli"))
        || row["resume_generation"].as_u64()? != generation(bound)?
        || path != root.join(".moru/runs").join(id).join("preflight.json")
        || evidence["project"] != root.to_str()?
        || row["project_id"] != format!("{:x}", Sha256::digest(root.to_str()?.as_bytes()))
        || evidence["route"]["lifecycle_version"].as_u64()? != 2
        || row["command"].as_str()? != evidence["route"]["command"].as_str()?
        || row["route_fingerprint"].as_str()? != snapshot["route_fingerprint"].as_str()?
        || row["request_fingerprint"].as_str()? != snapshot["request_fingerprint"].as_str()?
        {
            return None;
        }
        let dir = path.parent()?;
        // Python selects active and completed rows separately. For an
        // interruption, _matches rejects a distinct session in the preflight
        // before consulting any checkpoint. Require the run id in both the
        // canonical filename and the evidence itself for this proof.
        if row["state"] == "interrupted"
            && owner != session
            && evidence["agent_run_id"] == id
            && snapshot["schema_version"].as_u64()? == 1
            && hex(row["route_fingerprint"].as_str()?, 64)
            && hex(row["request_fingerprint"].as_str()?, 64)
        {
            Self::no_publication(dir)?;
            let checkpoint = dir.join("continuation.json");
            if missing(&checkpoint)? {
                return Some(());
            }
            let meta = fs::symlink_metadata(checkpoint).ok()?;
            return (meta.is_file() && meta.permissions().mode() & 0o077 == 0).then_some(());
        }
        let packet = Self::read(dir, id)?;
        let digest = CapsuleBinding::fingerprint(&json!({"kind":"preflight", "record":snapshot}))?;
        (packet.0["binding"]
            == json!({
                "kind":"preflight_snapshot", "filename":"preflight.json",
                "file_sha256":format!("{:x}", Sha256::digest(raw.as_bytes())),
                "binding_sha256":digest["sha256"]
            }))
        .then_some(())
    }

    fn no_publication(dir: &Path) -> Option<()> {
        for name in [
            "publication.json",
            "pending-publication.json",
            "publication-blocked.json",
        ] {
            missing(&dir.join(name))?.then_some(())?;
        }
        Some(())
    }

    pub(super) fn read(dir: &Path, id: &str) -> Option<Self> {
        Self::no_publication(dir)?;
        let checkpoint = dir.join("continuation.json");
        let meta = fs::symlink_metadata(&checkpoint).ok()?;
        if !meta.is_file() || meta.permissions().mode() & 0o077 != 0 {
            return None;
        }
        let text = State::read(&checkpoint, 24 * 1024)?;
        let mut packet: Value = serde_json::from_str(&text).ok()?;
        packet.sort_all_objects();
        if serde_json::to_string(&packet).ok()? != text
            || packet["run_id"] != id
            || packet["schema_version"].as_u64()? != 1
            || packet["storage_class"] != "project_local_never_sync"
            || !matches!(
                packet["phase"].as_str()?,
                "scoped" | "acting" | "verifying" | "reviewing" | "blocked" | "reconcile_required"
            )
        {
            return None;
        }
        packet_shape(&packet)?;
        Some(Self(packet))
    }
}

fn hex(text: &str, len: usize) -> bool {
    text.len() == len
        && text
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn head(value: &Value) -> Option<()> {
    let s = value.as_str()?;
    (s == "unborn" || hex(s, 40) || hex(s, 64)).then_some(())
}

fn checkpoint_name(v: &Value) -> Option<&str> {
    let name = v.as_str()?;
    (name.len() <= 64
        && name.as_bytes().first()?.is_ascii_alphanumeric()
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b" _./-".contains(&b)))
    .then_some(name)
}

// Accept a closed subset of agent_continuation_packet. Complex work records
// still use its full validator. No text from this record is rendered or stored.
fn packet_shape(packet: &Value) -> Option<()> {
    let stamp = packet["updated_at"].as_str()?;
    let checkpoint = packet.get("checkpoint")?;
    let drift = packet.get("drift")?;
    if packet.as_object()?.len() != 10
        || packet["generation"].as_u64()? >= 1 << 53
        || !stamp.ends_with("+00:00")
        || OverheadStamp::parse(stamp)??.iso != stamp
        || checkpoint.as_object()?.len() != 5
        || checkpoint["mutation_count"].as_u64()? >= 1 << 53
        || !checkpoint.get("mutation_pending")?.is_null()
        || drift.as_object()?.len() != 3
        || !hex(drift["required_docs_sha256"].as_str()?, 64)
    {
        return None;
    }
    head(&checkpoint["initial_head"])?;
    for name in ["last_completed", "first_unfinished"] {
        let field = checkpoint.get(name)?;
        if !field.is_null() {
            checkpoint_name(field)?;
        }
    }
    for name in ["project", "rules"] {
        let state = &drift[name];
        head(&state["head"])?;
        if state.as_object()?.len() != 3
            || !hex(state["worktree_fingerprint"].as_str()?, 64)
            || !hex(state["worktree_signature"].as_str()?, 64)
        {
            return None;
        }
    }
    let work = packet.get("work")?;
    let mut budget = 4096usize;
    let mut prose = |v: &Value, limit: usize| {
        let s = v.as_str()?;
        budget = budget.checked_sub(s.len())?;
        (!s.is_empty()
            && s.chars().count() <= limit
            && s.chars().all(|c| matches!(c, ' '..='~' | '가'..='힣'))
            && ![
                "-----BEGIN",
                "AKIA",
                "ASIA",
                "ghp_",
                "gho_",
                "ghu_",
                "ghs_",
                "ghr_",
                "github_pat_",
                "sk-",
                "xox",
                "eyJ",
                "://",
            ]
            .iter()
            .any(|prefix| s.contains(prefix)))
        .then_some(())
    };
    prose(&work["objective"], 280)?;
    let decisions = work["decisions"].as_array()?;
    (decisions.len() <= 12).then_some(())?;
    for decision in decisions {
        let id = decision["id"].as_str()?;
        if decision.as_object()?.len() != 3
            || id.len() > 40
            || !id.as_bytes().first()?.is_ascii_alphanumeric()
            || !id
                .bytes()
                .all(|b| matches!(b, b'a'..=b'z' | b'0'..=b'9' | b'_' | b'.' | b'-'))
            || !matches!(
                decision["status"].as_str()?,
                "accepted" | "rejected" | "superseded"
            )
        {
            return None;
        }
        prose(&decision["text"], 280)?;
    }
    for key in ["changed_scope", "inspected_scope", "verification"] {
        work[key].as_array()?.is_empty().then_some(())?;
    }
    for (key, count, max) in [
        ("non_goals", 4, 160),
        ("blockers", 4, 280),
        ("acceptance_criteria", 8, 160),
    ] {
        if key == "acceptance_criteria" && work.get(key).is_none() {
            continue;
        }
        let rows = work[key].as_array()?;
        (rows.len() <= count).then_some(())?;
        for row in rows {
            prose(row, max)?;
        }
    }
    let todo = work["remaining_work"].as_array()?;
    if work.as_object()?.len() != 8 + usize::from(work.get("acceptance_criteria").is_some())
        || todo.len() > 12
    {
        return None;
    }
    for item in todo {
        if item.as_object()?.len() != 2
            || checkpoint_name(&item["checkpoint"])?.starts_with("publication.")
        {
            return None;
        }
        prose(&item["action"], 280)?;
    }
    Some(())
}
