//! owner: already adopted Codex patch claims; allowed imports: local edit guards, Darwin process identity, std and JSON;
//! forbidden imports: handoff, subprocesses, permission changes, checkpoint writers;
//! callers/tests: pretool_edit, test_native_claude_active;
//! verification: real launcher parity, stale claims and lock contention.
use super::{absent, lock, State};
use serde_json::{json, Value};
use std::{
    env, fs,
    path::{Path, PathBuf},
};

#[path = "edit_claim_identity.rs"]
mod identity;
use identity::Identity;

pub(super) struct Claim<'a> {
    root: &'a Path,
    dir: &'a Path,
    session: &'a str,
    targets: &'a [PathBuf],
    added: Option<usize>,
    opening: (Value, Identity),
    _locks: [fs::File; 2],
}
impl<'a> Claim<'a> {
    pub(super) fn hold(
        root: &'a Path,
        dir: &'a Path,
        session: &'a str,
        targets: &'a [PathBuf],
        added: Option<usize>,
    ) -> Option<Self> {
        let locks = [
            lock(&dir.join(".sub-run-owner.claim.lock"))?,
            lock(&dir.join(".checkpoint-transaction.lock"))?,
        ];
        let opening = proof(root, dir, session)?;
        Some(Self {
            root,
            dir,
            session,
            targets,
            added,
            opening,
            _locks: locks,
        })
    }

    pub(super) fn confirm(&self) -> Option<()> {
        if !super::isolated(self.root)?
            || super::run::Admission::edit(self.root, "codex", self.session, true)? != self.dir
        {
            return None;
        }
        for (i, target) in self.targets.iter().enumerate() {
            let added = self.added == Some(i);
            if super::ordinary(self.root, target, added)? != added {
                return None;
            }
        }
        State::empty(&self.root.join(".moru/claims"))?;
        (proof(self.root, self.dir, self.session)? == self.opening).then_some(())
    }
}
// Project and registry are already held. The adoption lock is try-only,
// since adoption itself can take the registry locks in the opposite order.
fn proof(root: &Path, dir: &Path, session: &str) -> Option<(Value, Identity)> {
    let id = dir.file_name()?.to_str()?;
    let path = dir.join("preflight.json");
    if env::current_dir().ok()?.as_os_str() != root.as_os_str()
        || env::var_os("MORU_SUB_RUN_EVIDENCE")? != path.as_os_str()
        || env::var("MORU_CORE_RUN_ID").ok()? != id
        || env::var("MORU_SUB_RUN_SESSION_ID").ok()? != session
    {
        return None;
    }
    let registry = root.join(".moru/run-registry.json");
    Identity::single(&registry)?;
    let rows: Value = serde_json::from_str(&State::read(&registry, 1048576)?).ok()?;
    let (row, history) = rows["runs"].as_array()?.split_last()?;
    if row["run_id"] != id
        || row["owner"] != Identity::owner()?
        || row["resume_generation"] != 1
        || history.iter().any(|other| other["run_id"] == id)
    {
        return None;
    }
    absent(&dir.join(".checkpoint-transaction"))?;
    absent(&dir.join("sub-run-rebind.claim"))?;
    let read = |name: &str| -> Option<Value> {
        let file = dir.join(name);
        Identity::single(&file)?;
        serde_json::from_str(&State::read(&file, 1048576)?).ok()
    };
    let marker = read("sub-run-binding.json")?;
    let claim = read("sub-run-owner.claim")?;
    let preflight = read("preflight.json")?;
    Identity::adopted(root, "codex", session, &marker, &claim)?;
    if preflight.get("sub_run_rebind").is_some()
        || preflight["runtime_session"]
            != json!({"runtime":"codex","session_id":session,"resume_generation":1})
    {
        return None;
    }
    Some((json!([row, claim, preflight]), Identity::branch(root)?))
}
