//! owner: collection of read-only project facts for doctor.
//! allowed imports: existing doctor and status readers, JSON.
//! forbidden imports: writes, installers, providers, permission grants.
//! callers/tests: completion probe and doctor report parity fixtures.
//! verification: combined project and memory results and independent fallback on a declined read.
use super::{
    doctor_memory::DoctorMemory, doctor_permission_count::DoctorPermissionCount,
    doctor_project::DoctorProject,
};
use crate::status_process::StatusProcess;
use serde_json::{json, Value};

pub(super) struct DoctorProjectFacts;

impl DoctorProjectFacts {
    pub(super) fn checks(payload: &Value) -> Option<Value> {
        let memory = payload.get("memory")?;
        let statuses = memory.get("statuses")?.as_array()?;
        if payload.as_object()?.len() != 2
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
        let facts = Self::collect(payload);
        let memory = DoctorMemory::summarize(memory);
        Some(json!({"facts": facts, "memory": memory}))
    }

    pub(super) fn collect(payload: &Value) -> Option<Value> {
        let project = DoctorProject::project(payload)?;
        let files = DoctorProject::inspect_path(project)?;
        let permissions = DoctorPermissionCount::count(project)?;
        let runs = StatusProcess::active_runs(payload)?;
        Some(json!({
            "files": files,
            "permissions": permissions,
            "active_runs": runs.get("active_runs")?,
        }))
    }
}
