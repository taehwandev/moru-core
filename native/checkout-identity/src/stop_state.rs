//! Prove quiet history under lock before any single-project turn boundary.
mod active;
mod checkouts;
mod foreign;
pub(crate) mod linked;
use checkouts::Checkouts;
use foreign::RetainedPacket;

use crate::callback_state::{LocalLock, LocalState as State};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    os::unix::fs::PermissionsExt,
    path::{Path, PathBuf},
    time::SystemTime,
};

pub(crate) struct StopState {
    // Absence is distinct from an empty registry. Even another quiet ledger
    // cannot replace the one we observed before the mailbox and source checks.
    observed: Option<String>,
    selected: Option<Value>,
}

struct Claim {
    raw: String,
    evidence: Value,
    packet_text: String,
    packet: Value,
}

impl StopState {
    // stop_signal_ready reads only top-level JSON records. Leave expiry
    // decisions to Python, including pending records with a stale clock.
    pub(crate) fn no_pending_approval(state: &Path, session: &str) -> Option<()> {
        let directory = state.join("codex-operator-review");
        State::safe_path(state, &directory)?;
        if State::absent_dir(&directory)? {
            return Some(());
        }
        let mut records = 0;
        for (index, entry) in fs::read_dir(directory).ok()?.enumerate() {
            let entry = entry.ok()?;
            if index >= 1024 {
                return None;
            }
            if !entry.file_name().to_str()?.ends_with(".json") {
                continue;
            }
            records += 1;
            if records > 128 || !entry.file_type().ok()?.is_file() {
                return None;
            }
            let record: Value = serde_json::from_str(&State::read(&entry.path(), 4096)?).ok()?;
            if record.get("session_id")?.as_str()? == session
                && !matches!(
                    record.get("status")?.as_str()?,
                    "approved" | "rejected" | "always" | "consumed" | "revoked"
                )
            {
                return None;
            }
        }
        Some(())
    }

    // Advisory before the source scan; only rejects. Quiet admission rechecks
    // this exact condition under the existing project and registry locks.
    pub(crate) fn candidate(
        root: &Path,
        identity: Option<(&str, &str)>,
        allow_running: bool,
    ) -> Option<Self> {
        let observed = registry_text(root)?;
        let registry = read_registry(observed.as_deref())?;
        let mut claim = None;
        if allow_running {
            check_history(root, &registry, identity?, true, &mut claim)?;
            // Reject peer debt before the source scan. Without HEAD the
            // checkout candidate already required an empty peer directory.
            let git = root.join(".git");
            if git.is_file() || git.join("HEAD").is_file() {
                for peer in Checkouts::registered(root)? {
                    let registry = read_registry(registry_text(&peer)?.as_deref())?;
                    check_history(&peer, &registry, identity?, false, &mut None)?;
                }
            }
        } else {
            // Keep the existing AGY/disabled-gate filter independent of Stop.
            for row in registry.get("runs")?.as_array()? {
                match row["state"].as_str()? {
                    "cancelled" | "failed" | "completed" => {}
                    _ => return None,
                }
            }
        }
        Some(Self {
            observed,
            selected: claim.map(|c| c.packet["run_id"].clone()),
        })
    }

    // Reject unsupported layouts before the source scan and Git identity lookup.
    pub(crate) fn checkout_candidate(root: &Path) -> Option<()> {
        let git = root.join(".git");
        if [
            "GIT_DIR",
            "GIT_COMMON_DIR",
            "GIT_WORK_TREE",
            "MORU_WORKER_EVIDENCE",
        ]
        .iter()
        .any(|key| env::var_os(key).is_some_and(|v| !v.is_empty()))
        {
            return None;
        }
        if fs::symlink_metadata(&git).ok()?.is_file() {
            return Some(());
        }
        // Without HEAD Python may use Git discovery instead of the fast
        // metadata reader. Only try identity lookup for an isolated checkout.
        if !git.join("HEAD").is_file() {
            return State::empty(&git.join("worktrees"));
        }
        Checkouts::entries(&git).map(|_| ())
    }

    fn locked_history(
        root: &Path,
        runtime: &str,
        session: &str,
        preliminary: Option<&Self>,
    ) -> Option<(Vec<LocalLock>, Value, Option<Claim>)> {
        let peers = Checkouts::registered(root)?;
        let mut locks = Vec::new();
        for path in std::iter::once(root).chain(peers.iter().map(PathBuf::as_path)) {
            locks.extend(history_locks(path)?);
            if path != root {
                let registry = read_registry(registry_text(path)?.as_deref())?;
                check_history(path, &registry, (runtime, session), false, &mut None)?;
            }
        }
        let raw = registry_text(root)?;
        if preliminary.is_some_and(|first| first.observed != raw) {
            return None;
        }
        let registry = read_registry(raw.as_deref())?;
        let mut claim = None;
        check_history(root, &registry, (runtime, session), false, &mut claim)?;
        // Rebinding can replace the preflight without changing the registry.
        if preliminary.is_some_and(|first| {
            first.selected.as_ref() != claim.as_ref().map(|c| &c.packet["run_id"])
        }) {
            return None;
        }
        // A newly registered checkout or a newly created registry can add debt.
        (peers == Checkouts::registered(root)?).then_some((locks, registry, claim))
    }

    // Retain both locks while the adapter consumes the sole matching binding.
    pub(crate) fn agy_delivery(root: &Path, sid: &str) -> Option<(Vec<LocalLock>, PathBuf)> {
        let (locks, _, true) =
            Self::submission_history(root, sid, false, Some("antigravity"), None)?
        else {
            return None;
        };
        for row in registry_runs(root)? {
            if row["state"] != "running" {
                continue;
            }
            let path = claim_path(root, &row)?;
            let evidence: Value = serde_json::from_str(&State::read(&path, 1048576)?).ok()?;
            let binding = &evidence["runtime_session"];
            if binding["session_id"] == sid
                && binding["runtime"] == "antigravity"
                && evidence["project"] == root.to_str()?
            {
                return Some((locks, path.parent()?.to_owned()));
            }
        }
        None
    }

    pub(crate) fn prompt_history(
        root: &Path,
        session: &str,
        followup: bool,
    ) -> Option<Vec<LocalLock>> {
        Self::submission_history(root, session, followup, None, None).map(|v| v.0)
    }

    // Only UserPromptSubmit can consume a matching binding. Stop, post-tool
    // and adapter probes retain their existing conservative admission.
    pub(crate) fn submission_history(
        root: &Path,
        session: &str,
        followup: bool,
        runtime: Option<&str>,
        sub_run: Option<&Path>,
    ) -> Option<(Vec<LocalLock>, bool, bool)> {
        let mut completed = false;
        let mut suppressed = false;
        let mut matched = sub_run.is_none();
        let local = root.join(".moru");
        State::safe_path(root, &local)?;
        // Codex and answer_first skip the follow-up lookup. Preserve the
        // empty checkout case where neither Python lock has been created yet.
        if !followup
            && matched
            && missing(&local.join("run-registry.json"))?
            && missing(&local.join(".state.lock.lock"))?
            && missing(&local.join(".run-registry.json.lock"))?
        {
            empty_history(&local)?;
            return Some((Vec::new(), false, false));
        }
        let locks = history_locks(root)?;
        let rows = registry_runs(root)?;
        if rows.is_empty() {
            empty_history(&local)?;
        }
        if rows.len() > 512 {
            return None;
        }
        // active_run_bindings replaces older claims for the same evidence
        // key before filtering by state. Never ignore an unknown state.
        let mut seen = std::collections::HashSet::new();
        // Prompt lookup checks the binding only, not Stop packet contents.
        // Allow several hundred preflights, still bounded per file and in sum.
        let mut remaining = 16 * 1024 * 1024;
        #[derive(serde::Deserialize)]
        struct Binding {
            runtime_session: Value,
        }
        for row in rows.iter().rev() {
            let status = row["state"].as_str()?;
            match status {
                "cancelled" | "completed" | "running" | "paused" | "interrupted" | "blocked"
                | "resuming" | "failed" | "reconcile_required" => {}
                _ => return None,
            }
            let key = row["evidence_key"].as_str()?;
            if !seen.insert(key) {
                if !matches!(status, "completed" | "cancelled") {
                    return None;
                }
                continue;
            }
            let path = claim_path(root, row)?;
            // Prompt history validates even skipped and missing bindings.
            State::safe_path(root, &path)?;
            // Only a possible --continue-from hint needs completed bindings.
            // The index, locks, ledger limits and unfinished claims still apply.
            if status == "cancelled" || (!followup && status == "completed") {
                continue;
            }
            if missing(&path)? {
                // Failed runs are outside follow-up lookup. Without the
                // canonical packet AND binding there is no resume target
                // (agent_continuation_claim._bound_packet).
                if status == "completed"
                    || (status == "failed"
                        && path.parent()?.file_name()? == row["run_id"].as_str()?
                        && missing(&path.with_file_name("continuation.json"))?)
                {
                    continue;
                }
                return None;
            }
            let raw = Checkouts::read_claim(root, &path, &mut remaining)?;
            if !raw.trim_start().starts_with('{') {
                return None;
            }
            let bound = serde_json::from_str::<Binding>(&raw).ok()?.runtime_session;
            let owner = bound["session_id"].as_str()?;
            if owner.is_empty()
                || bound["runtime"].as_str()?.is_empty()
                // Failed runs never supply a hint. Even on a failed resume,
                // only the session in the bound preflight can be its owner.
                || (status != "failed" && generation(row)? != generation(&bound)?)
            {
                return None;
            }
            if owner == session {
                if bound["runtime"] != runtime?
                    || path.parent()?.file_name()? != row["run_id"].as_str()?
                    || path.file_name()? != "preflight.json"
                {
                    return None;
                }
                if status == "running" && sub_run == Some(path.as_path()) {
                    matched = true;
                }
                // resolve_followup_evidence suppresses the hint for a single
                // active or interrupted binding. Multiple active owners need
                // Python's process_owner resolution.
                match status {
                    "completed" => completed = true,
                    "running" | "interrupted" | "blocked" if !suppressed => suppressed = true,
                    _ => return None,
                }
            }
        }
        if suppressed && followup {
            suppressed = complete_hint_lookup(root, &rows);
        }
        matched.then_some((Vec::from(locks), completed, suppressed))
    }

    pub(crate) fn quiet(
        &self,
        project: &Path,
        state: &Path,
        core: &Path,
        runtime: &str,
        session: &str,
        repeated_claude_stop: bool,
    ) -> Option<()> {
        let local = project.join(".moru");
        // Prove the nearest Git root is also Claude's opt-in root.
        State::safe_path(project, &local)?;
        if State::absent_dir(&local)?
            || local.canonicalize().ok()? == state.canonicalize().ok()?
            || local.canonicalize().ok()?
                == PathBuf::from(env::var_os("HOME")?)
                    .join(".moru")
                    .canonicalize()
                    .ok()?
        {
            return None;
        }
        for marker in ["moru-root", "projects.json", "bin/moru-hook"] {
            if !missing(&local.join(marker))? {
                return None;
            }
        }
        let mut roots = vec![project.to_owned()];
        if runtime == "claude" {
            let index = state.join("claude-session-projects").join(session);
            State::safe_path(state, &index)?;
            if !missing(&index)? {
                for line in State::read(&index, 8192)?.lines() {
                    let line = crate::statusline::Renderer::strip(line);
                    if line.is_empty() {
                        continue;
                    }
                    let path = Path::new(line);
                    if !path.is_absolute() || path.canonicalize().ok()?.as_path() != path {
                        return None;
                    }
                    if !roots.iter().any(|p| p == path) {
                        roots.push(path.to_owned());
                    }
                    if roots.len() > 8 {
                        return None;
                    }
                }
            }
        }
        let single = roots.len() == 1;
        for root in roots {
            let first = (root == project).then_some(self);
            let (_locks, registry, claim) = Self::locked_history(&root, runtime, session, first)?;
            let running = claim.is_some();
            // Claude suppresses a second legacy reminder. Still validate the
            // markers before applying this exception and check every root.
            if (runtime == "claude" || running)
                && !legacy_quiet(&root, session)?
                && !repeated_claude_stop
            {
                return None;
            }
            if running {
                // No other project may produce a later reminder after we write.
                if !single {
                    return None;
                }
                return active::interrupt(&root, core, runtime, session, registry, claim?);
            }
        }
        Some(())
    }
}

// An incomplete Python discovery can discard all matches. Never use one
// to hide a completed hint here or in another indexed checkout.
fn complete_hint_lookup(root: &Path, rows: &[Value]) -> bool {
    let local = root.join(".moru");
    let runs = local.join("runs");
    let readable =
        |dir: &Path| fs::read_dir(dir).is_ok() && missing(&dir.join(".git")) == Some(true);
    readable(&local)
        && readable(&runs)
        && rows.iter().all(|row| {
            matches!(
                row["state"].as_str(),
                Some("cancelled" | "failed" | "reconcile_required")
            ) || claim_path(root, row).is_some_and(|path| {
                path.parent()
                    .is_some_and(|dir| dir.parent() == Some(runs.as_path()) && readable(dir))
                    && path.is_file()
            })
        })
}

fn registry_text(root: &Path) -> Option<Option<String>> {
    let registry = root.join(".moru/run-registry.json");
    State::safe_path(root, &registry)?;
    if missing(&registry)? {
        return Some(None);
    }
    Some(Some(State::read(&registry, 1048576)?))
}

fn read_registry(raw: Option<&str>) -> Option<Value> {
    let Some(raw) = raw else {
        return Some(serde_json::json!({"schema_version": 1, "runs": []}));
    };
    let value: Value = serde_json::from_str(raw).ok()?;
    (value.get("schema_version")?.as_u64()? == 1).then_some(value)
}

// A normal writer retains 100 rows, not 100 live claims. Bound registry
// work separately from I/O (also 1 MiB per preflight, 24 KiB per packet).
fn check_history(
    root: &Path,
    registry: &Value,
    identity: (&str, &str),
    preview: bool,
    claim: &mut Option<Claim>,
) -> Option<()> {
    let rows = registry.get("runs")?.as_array()?;
    (rows.len() <= 1024).then_some(())?;
    let mut keys = std::collections::HashSet::new();
    let mut ids = std::collections::HashSet::new();
    let mut primary = Vec::new();
    let mut retained = Vec::new();
    for row in rows {
        // Python selects the latest binding *before* filtering by state.
        // Decline collisions even when one of the records would be ignored.
        if !keys.insert(row["evidence_key"].as_str()?) || !ids.insert(row["run_id"].as_str()?) {
            return None;
        }
        match row["state"].as_str()? {
            // Neither active resolution, completed_session_evidence nor
            // _matches visits these states. They need no owner inference.
            "cancelled" | "failed" | "reconcile_required" => {}
            "running" | "completed" | "paused" | "resuming" => primary.push(row),
            "interrupted" | "blocked" => retained.push(row),
            _ => return None,
        }
    }
    (primary.len() + retained.len() <= 128).then_some(())?;
    let mut remaining = 4 * 1024 * 1024;
    // Detect foreign running claims and publication reminders before the
    // source scan. Only the locked pass can admit or interrupt a run.
    for row in primary {
        quiet_claim(root, row, identity.0, identity.1, &mut remaining, claim)?;
    }
    for row in retained {
        if preview {
            // Only the locked preflight can tell whether an interruption
            // needs a checkpoint. Blocked rows always need one.
            let path = claim_path(root, row)?;
            State::safe_path(root, &path)?;
            let meta = fs::symlink_metadata(&path).ok()?;
            (meta.is_file() && meta.len() <= 1024 * 1024).then_some(())?;
            remaining = remaining.checked_sub(meta.len())?;
            if row["state"] == "blocked" {
                RetainedPacket::read(path.parent()?, row["run_id"].as_str()?)?;
            }
        } else {
            quiet_claim(root, row, identity.0, identity.1, &mut remaining, claim)?;
        }
    }
    Some(())
}

fn empty_history(local: &Path) -> Option<()> {
    missing(&local.join("preflight.json"))?.then_some(())?;
    State::empty(&local.join("runs"))
}

fn generation(record: &Value) -> Option<u64> {
    record
        .get("resume_generation")
        .map_or(Some(0), Value::as_u64)
}

fn history_locks(root: &Path) -> Option<[LocalLock; 2]> {
    let local = root.join(".moru");
    State::safe_path(root, &local.join(".state.lock"))?;
    State::safe_path(root, &local.join("run-registry.json"))?;
    Some([
        State::lock(&local.join(".state.lock.lock"))?,
        State::lock(&local.join(".run-registry.json.lock"))?,
    ])
}

fn registry_runs(root: &Path) -> Option<Vec<Value>> {
    let mut registry = read_registry(registry_text(root)?.as_deref())?;
    Some(std::mem::take(registry.get_mut("runs")?.as_array_mut()?))
}

fn claim_path(root: &Path, run: &Value) -> Option<PathBuf> {
    let id = run.get("run_id")?.as_str()?;
    let name = run.get("evidence_name")?.as_str()?;
    if id.len() != 32
        || !id.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
        || matches!(name, "" | "." | "..")
        || name.contains('/')
    {
        return None;
    }
    let key = run.get("evidence_key")?.as_str()?;
    let relative = [format!(".moru/runs/{id}/{name}"), format!(".moru/{name}")]
        .into_iter()
        .find(|path| format!("{:x}", Sha256::digest(path.as_bytes())) == key)?;
    let path = root.join(relative);
    Some(path)
}

// Never use the newest finish to excuse debt from an earlier run.
fn quiet_claim(
    root: &Path,
    run: &Value,
    runtime: &str,
    session: &str,
    remaining: &mut u64,
    claim: &mut Option<Claim>,
) -> Option<()> {
    let id = run["run_id"].as_str()?;
    let name = run["evidence_name"].as_str()?;
    let path = claim_path(root, run)?;
    // Legacy completed rows can refer to an already removed shared file.
    // Always check the full ancestor chain before accepting that absence.
    if path.parent()? == root.join(".moru") {
        State::safe_path(root, &path)?;
        if missing(&path)? {
            return (run["state"] == "completed").then_some(());
        }
    }
    // completed_session_evidence can only select an existing binding.
    // A retired run directory also excludes every sibling publication
    // receipt. A partial directory or dangling link still requires replay.
    let Some(raw) = Checkouts::read_claim(root, &path, remaining) else {
        let directory = path.parent()?;
        if run["state"] != "completed" || name != "preflight.json" || !directory.ends_with(id) {
            return None;
        }
        State::safe_path(root, directory)?;
        return missing(directory)?.then_some(());
    };
    let evidence: Value = serde_json::from_str(&raw).ok()?;
    let bound = evidence.get("runtime_session")?;
    let running = run["state"] == "running";
    if running {
        // A process owner only breaks ties among matching sessions in Python.
        // Never infer foreign ownership from a dead PID or a missing stamp.
        run["started_at"].as_str()?;
        run["updated_at"].as_str()?;
        run["owner"].as_object()?;
        if evidence
            .get("agent_run_id")
            .is_some_and(|value| value != id)
        {
            return None;
        }
    }
    let own = bound["session_id"].as_str()? == session && bound["runtime"] == runtime;
    // A scoped interruption is no longer active. _matches returns handled
    // without writing for this state. Keep all other local history conservative.
    let scoped = run["state"] == "interrupted" && own;
    if run["state"] != "completed" && !(running && own) && !scoped {
        return RetainedPacket::require_foreign(
            root,
            &path,
            run,
            (runtime, session),
            &evidence,
            &raw,
        );
    }
    if bound.get("session_id")?.as_str()? != session {
        return Some(());
    }
    // Only the canonical v2 layout puts both the checkpoint and the
    // publication receipt beside this exact preflight. Legacy stays in Python.
    let generation = match bound.get("resume_generation") {
        Some(value) => value.as_u64()?,
        None => 0,
    };
    if path.parent()?.file_name()? != id
        || name != "preflight.json"
        || bound["runtime"] != runtime
        || evidence["project"] != root.to_str()?
        || evidence["route"]["lifecycle_version"].as_u64()? != 2
        || run["resume_generation"].as_u64()? != generation
        || !missing(&path.with_file_name("pending-publication.json"))?
        || !publication_quiet(root, &path, run["state"] == "completed")?
    {
        return None;
    }
    let checkpoint = path.with_file_name("continuation.json");
    let meta = fs::symlink_metadata(&checkpoint).ok()?;
    if !meta.is_file() || meta.permissions().mode() & 0o077 != 0 {
        return None;
    }
    let packet_text = State::read(&checkpoint, 24 * 1024)?;
    let packet: Value = serde_json::from_str(&packet_text).ok()?;
    settled_packet(&packet, id, &raw, run["state"] == "completed")?;
    if scoped {
        (packet["phase"] == "scoped").then_some(())?;
        RetainedPacket::read(path.parent()?, id)?;
    }
    if running {
        if claim.is_some() {
            return None;
        }
        *claim = Some(Claim {
            raw,
            evidence,
            packet_text,
            packet,
        });
    }
    Some(())
}

// _pending_checkout_reason can still notify after local integration without
// pending debt. Only Python observes Git and writes the one-shot marker.
fn publication_quiet(root: &Path, path: &Path, completed: bool) -> Option<bool> {
    let receipt = path.with_file_name("publication.json");
    if !completed {
        return missing(&receipt);
    }
    if fs::symlink_metadata(root.join(".git")).ok()?.is_dir() {
        return Some(true);
    }
    let marker = path.with_file_name("retirement-notified.json");
    if !missing(&marker)? {
        return fs::symlink_metadata(marker).ok()?.is_file().then_some(true);
    }
    if missing(&receipt)? {
        return Some(true);
    }
    let record: Value = serde_json::from_str(&State::read(&receipt, 65536)?).ok()?;
    let fields = record.as_object()?;
    Some(!fields.contains_key("local_checkout") || fields.get("effect")?.as_str()? != "git_write")
}

fn settled_packet(packet: &Value, id: &str, raw: &str, completed: bool) -> Option<()> {
    let phase = packet.get("phase")?.as_str()?;
    let binding = packet.get("binding")?;
    let work = packet.get("work")?;
    let idle = if completed {
        phase == "done"
    } else {
        matches!(phase, "scoped" | "acting" | "verifying" | "reviewing")
    };
    (idle
        && packet["schema_version"].as_u64()? == 1
        && packet["storage_class"] == "project_local_never_sync"
        && packet["run_id"] == id
        && binding["kind"] == "preflight_snapshot"
        && binding["filename"] == "preflight.json"
        && binding["file_sha256"] == format!("{:x}", Sha256::digest(raw.as_bytes()))
        && packet.get("checkpoint")?.get("mutation_pending")?.is_null()
        && work.get("blockers")?.as_array()?.is_empty()
        && work.get("remaining_work")?.as_array()?.is_empty())
    .then_some(())
}

fn missing(path: &Path) -> Option<bool> {
    match fs::symlink_metadata(path) {
        Ok(_) => Some(false),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Some(true),
        _ => None,
    }
}

fn timestamp(path: &Path) -> Option<Option<SystemTime>> {
    State::safe_path(path.parent()?, path)?;
    if missing(path)? {
        return Some(None);
    }
    let meta = fs::symlink_metadata(path).ok()?;
    if !meta.is_file() {
        return None;
    }
    Some(Some(meta.modified().ok()?))
}

fn legacy_quiet(root: &Path, session: &str) -> Option<bool> {
    let directory = root.join(".moru/claude-pretool-gate");
    State::safe_path(root, &directory)?;
    let Some(edited) = timestamp(&directory.join(format!("{session}.edited")))? else {
        return Some(true);
    };
    for suffix in ["finished", "settled", "stop-blocked"] {
        if timestamp(&directory.join(format!("{session}.{suffix}")))?
            .is_some_and(|stamp| stamp >= edited)
        {
            return Some(true);
        }
    }
    let shared = root.join(".moru/finish.json");
    if let Some(stamp) = timestamp(&shared)?.filter(|stamp| *stamp >= edited) {
        let finish: Value = serde_json::from_str(&State::read(&shared, 65536)?).ok()?;
        return Some(
            finish["runtime_session"]["session_id"] == session
                && timestamp(&shared)? == Some(stamp),
        );
    }
    Some(false)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stop_requires_a_bound_empty_checkpoint() {
        let mut packet = serde_json::json!({
            "run_id": "synthetic", "phase": "done", "schema_version": 1,
            "storage_class": "project_local_never_sync",
            "binding": {"kind": "preflight_snapshot", "filename": "preflight.json",
                        "file_sha256": format!("{:x}", Sha256::digest(b"input"))},
            "checkpoint": {"mutation_pending": null},
            "work": {"blockers": [], "remaining_work": []}
        });
        let ready = |packet: &Value| settled_packet(packet, "synthetic", "input", true).is_some();
        assert!(ready(&packet));
        assert!(settled_packet(&packet, "synthetic", "changed", true).is_none());
        for field in ["blockers", "remaining_work"] {
            let mut pending = packet.clone();
            pending["work"][field] = serde_json::json!(["pending"]);
            assert!(!ready(&pending));
        }
        packet["phase"] = Value::from("acting");
        assert!(!ready(&packet));
        assert!(settled_packet(&packet, "synthetic", "input", false).is_some());
        packet["checkpoint"]["mutation_pending"] = serde_json::json!({});
        assert!(settled_packet(&packet, "synthetic", "input", false).is_none());
    }
}
