//! owner: ordinary Claude pre-edit admission; allowed imports: shared guards, records and checkpoint transaction;
//! forbidden imports: adoption, lifecycle and verdict output; callers/tests: pretool_edit, test_native_claude_open;
//! verification: exact Python retry after each interruptible effect and silent launcher parity.
use super::{
    absent, checkout, core_profile, lock, ordinary, records::Record, run::Admission, CallbackGuard,
    Renderer, State,
};
use crate::quiet_hook_process::Opening;
use serde_json::Value;
use std::{
    env,
    ffi::OsStr,
    fs,
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
};

fn stamp(path: &Path) -> Option<(u64, u64, i64, i64)> {
    let m = fs::symlink_metadata(path).ok()?;
    (m.is_file() && m.nlink() == 1).then_some((m.dev(), m.ino(), m.ctime(), m.ctime_nsec()))
}

fn no_overrides(root: &Path, global: &Path) -> Option<()> {
    if env::var_os("MORU_SESSION_ID").is_some() {
        for folder in root.ancestors() {
            absent(&folder.join(".moru/hq/owner.json"))?;
        }
    }
    let staged = global.join("skill-learning/staged");
    State::safe_path(Path::new("/"), &staged)?;
    State::empty(&staged)?;
    State::empty(&root.join(".moru/claims"))?;
    (!core_profile(root)?).then_some(())
}

pub(super) fn admit(
    launcher: &OsStr,
    root: &Path,
    session: &str,
    event: &Value,
    target: &Path,
) -> Option<()> {
    let tool = event["tool_name"].as_str()?;
    let id = event["tool_use_id"].as_str()?;
    let relative = target.strip_prefix(root).ok()?.to_str()?;
    if event["hook_event_name"] != "PreToolUse"
        || id.is_empty()
        || id.len() > 256
        || event["tool_input"]
            .as_object()?
            .values()
            .any(|v| v.as_str().is_some_and(|s| s.contains("*** ")))
        || event["tool_input"]["file_path"] != target.to_str()?
        || env::var_os("MORU_SCOPE_FIREWALL").is_some()
    {
        return None;
    }
    let global = match env::var("MORU_STATE_HOME") {
        Ok(v) if !v.is_empty() && Renderer::strip(&v) == v => PathBuf::from(v),
        Err(env::VarError::NotPresent) => PathBuf::from(env::var_os("HOME")?).join(".moru"),
        _ => return None,
    };
    CallbackGuard::root(launcher, "pretool-edit")?;
    let admission = {
        let _locks = Opening::claim_locks(root, false)?;
        Admission::opening(root, session)?
    };
    let dir = &admission.directory;
    let worker = env::var_os("MORU_SUB_RUN_EVIDENCE").is_some();
    // The project and registry locks have been released. Use the same
    // owner-before-transaction order as the adopted post callback.
    let _owner = if worker {
        Some(lock(&dir.join(".sub-run-owner.claim.lock"))?)
    } else {
        None
    };
    let marker = dir.join("required-docs-delivered.json");
    let delivery = dir.join("required-docs-delivered.json.lock");
    let transcript = Path::new(event["transcript_path"].as_str()?);
    let delivery_stamp = || Some((stamp(&marker)?, stamp(transcript)?));
    let (delivered, preview) = {
        let _lock = lock(&delivery)?;
        let stamp = delivery_stamp()?;
        (stamp, admission.offset(event)?.0)
    };
    let policy = root.join(".agents/shared/worktree-policy.json");
    let observe_policy = || {
        if worker && absent(&policy).is_some() {
            Some(None)
        } else {
            Some(Some(stamp(&policy)?))
        }
    };
    let policy_stamp = observe_policy()?;
    let create = ordinary(root, target, tool == "Write")?;
    let opening = Opening::new(root, dir, &admission.evidence, (id, tool, relative), create)?;
    let original = if create { None } else { Some(stamp(target)?) };
    let confirm = || {
        no_overrides(root, &global)?;
        if !checkout(root, worker)?
            || policy_stamp != observe_policy()?
            || delivered != delivery_stamp()?
            || create != ordinary(root, target, tool == "Write")?
            || (!create && original != Some(stamp(target)?))
            || Admission::opening(root, session)? != admission
        {
            return None;
        }
        Some(())
    };
    let recheck = |wait| {
        let _locks = Opening::claim_locks(root, wait)?;
        opening.current()?;
        confirm()
    };
    recheck(false)?;
    Record::activity(root, &global, session, target, create)?;
    let published = opening.execute(confirm, || {
        CallbackGuard::root(launcher, "pretool-edit")?;
        recheck(false)?;
        {
            let _lock = lock(&delivery)?;
            let (bytes, write) = admission.offset(event)?;
            if delivered != delivery_stamp()? || bytes != preview {
                return None;
            }
            write()?;
        }
        // From here a decline retries the original input, just as after a
        // Python interruption. Release the delivery lock before the registry.
        // Read-only resolution, worktree policy and workflow entry.
        recheck(true)?;
        checkout(root, worker)?.then_some(())?;
        recheck(true)?;
        if let Some(budget) = Record::budget(root, session, target, create)? {
            budget.try_apply()?;
        }
        // Both the gate and adapter resolve evidence after accounting.
        recheck(true)?;
        (ordinary(root, target, tool == "Write")? == create).then_some(())?;
        recheck(true)
    })?;
    let committed = || {
        recheck(true)?;
        published()
    };
    committed()?;
    Record::edited(root, session)?.try_apply()?;
    committed()?;
    if let Some(index) = Record::index(root, &global, session)? {
        index.try_apply()?;
        committed()?;
    }
    Some(())
}
