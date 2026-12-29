//! owner: exact active Claude edit binding; allowed imports: local state, identity, JSON;
//! forbidden imports: writes and adoption; callers/tests: active post, test_native_claude_active;
//! verification: peer changes under project then registry locks.
use super::{absent, hex, sha, Event, Identity, State};
use serde_json::{json, Value};
use std::{
    env,
    path::{Path, PathBuf},
};

// Compare only this claim. Unrelated terminal history can legitimately move.
#[derive(PartialEq)]
pub(super) struct Claim {
    row: Value,
    pub(super) pre: String,
    pub(super) rules: PathBuf,
    receipt: String,
    observed: Vec<Option<[i128; 5]>>,
    pub(super) head: Identity,
    pub(super) shared: Identity,
}
impl Claim {
    fn adopted<'a>(root: &Path, id: &str, rows: &'a [Value]) -> Option<&'a Value> {
        let mut seen = std::collections::HashSet::new();
        let mut selected = None;
        for row in rows {
            let rid = row["run_id"].as_str()?;
            if !hex(rid, 32)
                || !seen.insert(rid)
                || row["project_id"] != sha(root.to_str()?)
                || row["evidence_name"] != "preflight.json"
                || row["evidence_key"] != sha(&format!(".moru/runs/{rid}/preflight.json"))
            {
                return None;
            }
            if rid == id {
                selected = Some(row);
            } else if !matches!(row["state"].as_str()?, "completed" | "cancelled" | "failed") {
                return None;
            }
        }
        let row = selected?;
        if row["state"] != "running"
            || row["resume_generation"] != 1
            || row["owner"] != Identity::owner()?
        {
            return None;
        }
        Some(row)
    }

    pub(super) fn read(root: &Path, dir: &Path, session: &str, event: &Event) -> Option<Self> {
        super::super::target::direct_edit(event, root, root)?;
        let target = Path::new(event.get("tool_input")?.get("file_path")?.as_str()?);
        let id = dir.file_name()?.to_str()?;
        let state = root.join(".moru");
        State::empty(&state.join("claims"))?;
        let path = dir.join("preflight.json");
        State::safe_path(root, &path)?;
        for folder in [&state, dir.parent()?, dir] {
            absent(&folder.join(".git"))?;
        }
        let registry = state.join("run-registry.json");
        Identity::single(&registry)?;
        let registry: Value = serde_json::from_str(&State::read(&registry, 1048576)?).ok()?;
        let rows = registry["runs"].as_array()?;
        if registry["schema_version"] != 1 || rows.len() > 512 {
            return None;
        }
        let adopted = env::var_os("MORU_SUB_RUN_EVIDENCE").is_some();
        let row = if adopted {
            Self::adopted(root, id, rows)?
        } else {
            Identity::interactive(root, rows, "claude", session)?
        };
        let generation = row["resume_generation"].as_u64()?;
        Identity::single(&path)?;
        let pre = State::read(&path, 1048576)?;
        let e: Value = serde_json::from_str(&pre).ok()?;
        let rules = PathBuf::from(e["rules"].as_str()?);
        if e["project"] != root.to_str()?
            || e["agent_run_id"] != id
            || e.get("sub_run_rebind").is_some()
            || row["run_id"] != id
            || (e["runtime_session"]
                != json!({"runtime":"claude","session_id":session,"resume_generation":generation})
                && (generation != 0
                    || e["runtime_session"] != json!({"runtime":"claude","session_id":session})))
            || (rules != root && env::var_os("MORU_HOME")? != rules.as_os_str())
            || rules.canonicalize().ok()?.as_os_str() != rules.as_os_str()
            || e["execution_mode"]["read_only"] != false
            || e["route"]["command"] != row["command"]
        {
            return None;
        }
        for key in ["request_fingerprint", "route_fingerprint"] {
            if !hex(row[key].as_str()?, 64) || row[key] != e["execution_snapshot"][key] {
                return None;
            }
        }
        absent(&dir.join(".checkpoint-transaction"))?;
        absent(&dir.join("sub-run-rebind.claim"))?;
        let mut receipt = String::new();
        if adopted {
            let marker = dir.join("sub-run-binding.json");
            let owner = dir.join("sub-run-owner.claim");
            Identity::single(&marker)?;
            Identity::single(&owner)?;
            let binding: Value = serde_json::from_str(&State::read(&marker, 4096)?).ok()?;
            receipt = State::read(&owner, 4096)?;
            let stamp: Value = serde_json::from_str(&receipt).ok()?;
            Identity::adopted(root, "claude", session, &binding, &stamp)?;
        }
        let head = Identity::branch(root)?;
        let shared = Identity::branch(&rules)?;
        let mut observed = Vec::new();
        observed.push(Some(Identity::stamp(target)?));
        for folder in [&state, dir.parent()?, dir] {
            let ignore = folder.join(".gitignore");
            observed.push(if absent(&ignore).is_some() {
                None
            } else {
                Some(Identity::stamp(&ignore)?)
            });
        }
        Some(Self {
            row: row.clone(),
            pre,
            rules,
            receipt,
            observed,
            head,
            shared,
        })
    }
}
