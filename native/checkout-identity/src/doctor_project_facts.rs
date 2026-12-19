//! owner: collection of read-only project facts for doctor.
//! allowed imports: existing doctor and status readers, JSON.
//! forbidden imports: writes, installers, providers, permission grants.
//! callers/tests: completion probe and doctor report parity fixtures.
//! verification: combined project and memory results and independent fallback on a declined read.
use super::{
    doctor_memory::DoctorMemory, doctor_permission_count::DoctorPermissionCount,
    doctor_project::DoctorProject,
};
use crate::{cards_process::CardsProcess, cards_store::CardStore, status_process::StatusProcess};
use serde_json::{json, Value};

pub(super) struct DoctorProjectFacts;

impl DoctorProjectFacts {
    pub(super) fn checks(payload: &Value) -> Option<Value> {
        let memory = payload.get("memory")?;
        let statuses = memory.get("statuses")?.as_array()?;
        let repo = payload.get("repo");
        if payload.as_object()?.len() != 2 + usize::from(repo.is_some())
            || !payload.get("project")?.is_string()
            || memory.as_object()?.len() != 4
            || !memory.get("path")?.is_string()
            || !memory.get("today")?.is_string()
            || !memory.get("unicode")?.is_string()
            || !statuses.iter().all(Value::is_string)
        {
            return None;
        }
        // A missing status lock or unsupported memory record declines only its own read.
        let facts = if repo.is_some() {
            Self::available_facts(payload)
        } else {
            Self::collect(payload)
        };
        let memory = DoctorMemory::summarize(memory);
        let mut result = json!({"facts": facts, "memory": memory});
        if let Some(key) = repo {
            result["open_cards"] = json!(Self::open_cards(key.as_str()?));
        }
        Some(result)
    }

    fn open_cards(repo: &str) -> Option<u64> {
        if repo.len() != 24
            || !repo
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        {
            return None;
        }
        let database = CardsProcess::state_home()?.join("work-cards/cards.sqlite3");
        match CardStore::open(&database)? {
            Some(store) => store.count_open(repo),
            None => Some(0),
        }
    }

    pub(super) fn collect(payload: &Value) -> Option<Value> {
        // Standalone probes promise a complete snapshot or a decline.
        let facts = Self::available_facts(payload)?;
        facts["files"].as_object()?;
        facts["permissions"].as_u64()?;
        facts["active_runs"].as_u64()?;
        Some(facts)
    }

    fn available_facts(payload: &Value) -> Option<Value> {
        let project = DoctorProject::project(payload)?;
        let (files, markers) = DoctorProject::observations(project);
        let permissions = markers.and_then(|m| DoctorPermissionCount::from_markers(project, m));
        let runs = StatusProcess::active_runs(payload);
        Some(json!({
            "files": files,
            "permissions": permissions,
            "active_runs": runs.as_ref().and_then(|value| value.get("active_runs")),
        }))
    }
}
