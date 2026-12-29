//! owner: prove failed runs cannot receive this Claude edit observation;
//! allowed imports: bounded local state, registry candidates, serde_json, SHA-256 and std;
//! forbidden imports: Git processes, state writers, resume and permission decisions;
//! callers/tests: claude_post_idle and test_native_claude_failed_edits;
//! verification: real launcher and Python parity including pending sidecars and moving claims.
use crate::{
    callback_state::LocalState as State, pending_publication_receipt::PendingPublicationReceipt,
    registry_read::RegistryRead,
};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{collections::HashSet, fs, os::unix::fs::MetadataExt, path::Path};

fn absent(path: &Path) -> Option<()> {
    fs::symlink_metadata(path)
        .is_err_and(|e| e.kind() == std::io::ErrorKind::NotFound)
        .then_some(())
}

// A linked checkout with an ordinary loose branch. These facts only
// disqualify candidates. Python does not fingerprint an unbound edit.
fn linked(root: &Path) -> Option<()> {
    let marker = root.join(".git");
    let pointer = State::read(&marker, 4096)?;
    let git = Path::new(pointer.strip_prefix("gitdir: ")?.trim_end());
    let common = git.parent()?.parent()?;
    if !git.is_absolute()
        || git.canonicalize().ok()?.as_os_str() != git.as_os_str()
        || git.parent()?.file_name()? != "worktrees"
        || common.file_name()? != ".git"
        || State::read(&git.join("gitdir"), 4096)?.trim_end() != marker.to_str()?
        || State::read(&git.join("commondir"), 64)?.trim_end() != "../.."
    {
        return None;
    }
    absent(&root.join(".gitmodules"))?;
    for dir in [git, common] {
        absent(&dir.join("info/sparse-checkout"))?;
        absent(&dir.join("config.worktree"))?;
    }
    let head = State::read(&git.join("HEAD"), 1024)?;
    let name = head.trim_end().strip_prefix("ref: refs/heads/")?;
    if name.split('/').any(|s| s.is_empty() || s.starts_with('.')) {
        return None;
    }
    let branch = common.join("refs/heads").join(name);
    State::safe_path(common, &branch)?;
    let value = State::read(&branch, 128)?;
    let oid = value.trim_end();
    (oid.len() == 40 && oid.bytes().all(|c| c.is_ascii_hexdigit())).then_some(())
}

// Caller holds project then registry. Failed runs can retain pending
// mutations but are outside ACTIVE_RUN_STATES. Only post-tool may ignore
// them, and only after excluding every active binding independently.
pub(super) fn inactive(root: &Path, session: &str, target: &Path, rows: &[Value]) -> Option<()> {
    let state = root.join(".moru");
    let marker = state
        .join("claude-pretool-gate")
        .join(format!("{session}.edited"));
    State::safe_path(root, &marker)?;
    State::read(&marker, 0)?;
    if fs::symlink_metadata(target).ok()?.nlink() != 1 {
        return None;
    }
    linked(root)?;
    let project_id = format!("{:x}", Sha256::digest(root.to_str()?));
    let mut seen = HashSet::new();
    let mut claims = Vec::new();
    for row in rows {
        let key = row["evidence_key"].as_str()?;
        let id = row["run_id"].as_str()?;
        if !seen.insert(key)
            || row["evidence_name"] != "preflight.json"
            || row["project_id"] != project_id
        {
            return None;
        }
        // Retired evidence may be gone. Keep checking its key and path,
        // exactly as for a completed or cancelled row in prompt_history.
        if matches!(row["state"].as_str()?, "completed" | "cancelled") {
            let relative = format!(".moru/runs/{id}/preflight.json");
            if !PendingPublicationReceipt::is_id(id)
                || key != format!("{:x}", Sha256::digest(&relative))
            {
                return None;
            }
            State::safe_path(root, &root.join(relative))?;
        } else {
            claims.push([key, id, "preflight.json"]);
        }
    }
    RegistryRead::inspect(
        "evidence-candidates",
        &json!({"project":root,"claims":claims}),
    )?;
    let mut remaining = 8 * 1024 * 1024;
    let mut own_failure = false;
    let mut peer = false;
    for row in rows {
        if matches!(row["state"].as_str()?, "completed" | "cancelled") {
            continue;
        }
        let id = row["run_id"].as_str()?;
        let file = state.join("runs").join(id).join("preflight.json");
        let raw = State::read(&file, remaining.min(1024 * 1024))?;
        remaining -= raw.len() as u64;
        let evidence: Value = serde_json::from_str(&raw).ok()?;
        let bound = &evidence["runtime_session"];
        let owner = bound["session_id"].as_str()?;
        if evidence["agent_run_id"] != id
            || evidence["project"] != root.to_str()?
            || bound["runtime"] != "claude"
            || owner.is_empty()
            || row["resume_generation"].as_u64()?
                != bound
                    .get("resume_generation")
                    .map_or(Some(0), Value::as_u64)?
        {
            return None;
        }
        match row["state"].as_str()? {
            "failed" => own_failure |= owner == session,
            "running" if !peer && owner != session => peer = true,
            _ => return None,
        }
    }
    (!peer || own_failure).then_some(())
}

#[cfg(test)]
#[test]
fn failed_edit_rechecks_after_source_scan() {
    use super::unbound;
    use crate::python_json::PythonJson;
    use serde_json::json;

    let base = std::env::temp_dir()
        .canonicalize()
        .unwrap()
        .join(format!("failed-edit-{}", std::process::id()));
    fs::create_dir(&base).unwrap();
    let root = base.join("linked");
    let state = root.join(".moru");
    let common = base.join(".git");
    let git = common.join("worktrees/linked");
    fs::create_dir_all(&git).unwrap();
    fs::create_dir_all(common.join("refs/heads")).unwrap();
    fs::create_dir_all(state.join("claude-pretool-gate")).unwrap();
    let write = |path, text: &str| fs::write(path, text).unwrap();
    write(root.join(".git"), &format!("gitdir: {}\n", git.display()));
    write(git.join("gitdir"), root.join(".git").to_str().unwrap());
    write(git.join("commondir"), "../..");
    write(git.join("HEAD"), "ref: refs/heads/topic");
    write(common.join("refs/heads/topic"), &"1".repeat(40));
    for name in [
        ".state.lock.lock",
        ".run-registry.json.lock",
        "claude-pretool-gate/me.edited",
    ] {
        write(state.join(name), "");
    }
    let target = root.join("file.swift");
    write(target.clone(), "before");
    let payload = PythonJson::parse_with_diagnostic(
        &json!({"cwd":root,"session_id":"me","tool_name":"Edit","tool_use_id":"edit",
                "tool_input":{"file_path":target}})
        .to_string(),
        Some(640),
        None,
    )
    .unwrap()
    .unwrap();
    let register = |session: &str, status: &str| {
        let row = |id: String, owner, state| {
            let relative = format!(".moru/runs/{id}/preflight.json");
            fs::create_dir_all(root.join(&relative).parent().unwrap()).unwrap();
            write(
                root.join(&relative),
                &json!({"project":root,"agent_run_id":id,
                "runtime_session":{"runtime":"claude","session_id":owner}})
                .to_string(),
            );
            json!({"state":state, "run_id":id, "resume_generation":0,
                   "project_id":format!("{:x}",Sha256::digest(root.to_str().unwrap())),
                   "evidence_name":"preflight.json","evidence_key":format!("{:x}",Sha256::digest(relative))})
        };
        write(
            state.join("run-registry.json"),
            &json!({"schema_version":1,
            "runs":[row("a".repeat(32),"me","failed"),row("b".repeat(32),session,status)]})
            .to_string(),
        );
    };
    register("peer", "running");
    assert_eq!(unbound(&payload, "me", || false), None);
    for (session, status, expected) in [
        ("me", "running", None),
        ("peer", "claiming", None),
        ("peer", "completed", Some(true)),
    ] {
        register("peer", "running");
        assert_eq!(
            unbound(&payload, "me", || {
                let _project = State::lock(&state.join(".state.lock.lock")).unwrap();
                let _registry = State::lock(&state.join(".run-registry.json.lock")).unwrap();
                register(session, status);
                true
            }),
            expected
        );
    }
    register("peer", "running");
    assert_eq!(
        unbound(&payload, "me", || {
            write(target.clone(), "peer edit");
            write(common.join("refs/heads/topic"), &"2".repeat(40));
            true
        }),
        Some(true)
    );
    assert_eq!(
        unbound(&payload, "me", || {
            write(git.join("HEAD"), "ref: refs/heads/unborn");
            true
        }),
        None
    );
    fs::remove_dir_all(base).unwrap();
}
