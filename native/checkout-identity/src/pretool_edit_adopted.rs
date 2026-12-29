//! owner: bound Codex patch claims; allowed imports: local edit guards, Darwin process identity, std and JSON;
//! forbidden imports: handoff, subprocesses, permission changes, checkpoint writers;
//! callers/tests: pretool_edit, test_native_claude_active;
//! verification: real launcher parity, stale claims and lock contention.
use super::{absent, lock, run::Admission, State};
use serde_json::{json, Value};
use std::{
    env, fs,
    path::{Path, PathBuf},
};

#[path = "edit_claim_identity.rs"]
pub(super) mod identity;
use identity::Identity;

pub(super) struct Claim<'a> {
    root: &'a Path,
    admission: &'a Admission,
    session: &'a str,
    targets: &'a [PathBuf],
    added: &'a [usize],
    adopted: Option<((Value, Identity), [fs::File; 2])>,
}
impl<'a> Claim<'a> {
    pub(super) fn hold(
        root: &'a Path,
        admission: &'a Admission,
        session: &'a str,
        targets: &'a [PathBuf],
        added: &'a [usize],
    ) -> Option<Self> {
        let dir = &admission.directory;
        let adopted = if env::var_os("MORU_SUB_RUN_EVIDENCE").is_some() {
            let locks = [
                lock(&dir.join(".sub-run-owner.claim.lock"))?,
                lock(&dir.join(".checkpoint-transaction.lock"))?,
            ];
            Some((proof(root, dir, session)?, locks))
        } else {
            None
        };
        Some(Self {
            root,
            admission,
            session,
            targets,
            added,
            adopted,
        })
    }

    pub(super) fn confirm(&self) -> Option<()> {
        if !super::checkout(self.root, self.adopted.is_some())? {
            return None;
        }
        for (i, target) in self.targets.iter().enumerate() {
            let added = self.added.contains(&i);
            if super::ordinary(self.root, target, added)? != added {
                return None;
            }
        }
        State::empty(&self.root.join(".moru/claims"))?;
        if let Some((opening, _)) = &self.adopted {
            if proof(self.root, &self.admission.directory, self.session)? != *opening {
                return None;
            }
        }
        (Admission::edit(self.root, "codex", self.session, true)? == *self.admission).then_some(())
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
    {
        return None;
    }
    let registry = root.join(".moru/run-registry.json");
    Identity::single(&registry)?;
    let rows: Value = serde_json::from_str(&State::read(&registry, 1048576)?).ok()?;
    let row = Identity::adopted_row(root, id, rows["runs"].as_array()?)?;
    absent(&dir.join(".checkpoint-transaction"))?;
    let read = |name: &str| -> Option<Value> {
        let file = dir.join(name);
        Identity::single(&file)?;
        serde_json::from_str(&State::read(&file, 1048576)?).ok()
    };
    let marker = read("sub-run-binding.json")?;
    let claim = read("sub-run-owner.claim")?;
    let preflight = read("preflight.json")?;
    let placeholder = env::var("MORU_SUB_RUN_SESSION_ID").ok()?;
    let rebind = if placeholder == session {
        absent(&dir.join("sub-run-rebind.claim"))?;
        Identity::adopted(root, "codex", session, &marker, &claim)?;
        if preflight.get("sub_run_rebind").is_some() {
            return None;
        }
        None
    } else {
        // A finished handoff has two receipts for the real session. A
        // placeholder alone never authorizes a rebind or a record write.
        if !super::identifier(&placeholder)
            || marker
                != json!({"schema":1,"runtime":"codex","placeholderSessionId":placeholder,
                                 "workDir":root,"rebind":true})
            || preflight["sub_run_rebind"] != json!({"from":placeholder,"to":session})
        {
            return None;
        }
        let second = read("sub-run-rebind.claim")?;
        Identity::receipt(session, &claim)?;
        Identity::receipt(session, &second)?;
        Some(second)
    };
    if preflight["runtime_session"]
        != json!({"runtime":"codex","session_id":session,"resume_generation":1})
    {
        return None;
    }
    Some((
        json!([row, claim, rebind, preflight]),
        Identity::branch(root)?,
    ))
}
