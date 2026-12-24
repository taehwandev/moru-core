//! owner: collection of read-only project facts for doctor.
//! allowed imports: existing doctor and status readers, JSON.
//! forbidden imports: writes, installers, providers, permission grants.
//! callers/tests: completion probe and doctor report parity fixtures.
//! verification: combined project and memory results and independent fallback on a declined read.
use super::{
    doctor_memory::DoctorMemory, doctor_permission_count::DoctorPermissionCount,
    doctor_project::DoctorProject, doctor_report::DoctorReport,
};
use crate::{cards_process::CardsProcess, cards_store::CardStore, status_process::StatusProcess};
use serde_json::{json, Value};

pub(super) struct DoctorProjectFacts;

impl DoctorProjectFacts {
    pub(super) fn checks(payload: &Value) -> Option<Value> {
        let memory = payload.get("memory")?;
        let statuses = memory.get("statuses")?.as_array()?;
        let repo = payload.get("repo");
        let output = payload.get("output");
        if payload.as_object()?.len()
            != 2 + usize::from(repo.is_some()) + usize::from(output.is_some())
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
            if let Some(preview) = output.and_then(|spec| Self::preview(payload, spec, &result)) {
                result["preview"] = preview;
            }
        }
        Some(result)
    }

    // Never substitute zero for a declined read. Return the individual results
    // unchanged so the caller can recover only the missing observations.
    fn preview(payload: &Value, output: &Value, result: &Value) -> Option<Value> {
        let facts = &result["facts"];
        let files = &facts["files"];
        let launchers = &output["launchers"];
        if output.as_object()?.len() != 5 || launchers.as_object()?.len() != 3 {
            return None;
        }
        launchers.get("moru_launcher")?.as_str()?;
        launchers.get("moru_root_pointer")?.as_str()?;
        launchers.get("launcher_issue")?.as_str()?;
        DoctorReport::build(&json!({
            "routing_template": output.get("routing_template")?.as_str()?,
            "format": output.get("format")?,
            "facts": {
                "project": payload.get("project")?.as_str()?,
                "rules": output.get("rules")?.as_str()?,
                "stacks": files.get("stacks")?.as_array()?,
                "detected_permission_count": facts.get("permissions")?.as_u64()?,
                "instructions": files.get("instructions")?.as_object()?,
                "state": {
                    "active_state_dir": output.get("active_state_dir")?.as_str()?,
                    "active_runs": facts.get("active_runs")?.as_u64()?,
                    "open_work_cards": result.get("open_cards")?.as_u64()?,
                    "project_memory": result.get("memory")?.as_object()?,
                },
                "launchers": launchers,
            }
        }))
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

#[test]
fn preview_needs_all_observations_and_renders_the_bound_project() {
    let payload = json!({"project": "/tmp/한글"});
    let output = json!({
        "active_state_dir": "/state", "rules": "/rules", "routing_template": "template",
        "launchers": {"moru_launcher": "hook", "moru_root_pointer": "root", "launcher_issue": ""},
        "format": "json",
    });
    let result = json!({
        "facts": {
            "files": {"stacks": ["rust"], "instructions": {
                "agents_md_present": true, "managed_routing_block": false,
            }},
            "permissions": 2, "active_runs": 0,
        },
        "open_cards": 1,
        "memory": {"active_records": 2, "expired_or_due": 1, "unreadable": 0},
    });
    let render = |data: &Value| DoctorProjectFacts::preview(&payload, &output, data);
    let preview = render(&result).unwrap();
    let report: Value = serde_json::from_str(preview["rendered"].as_str().unwrap()).unwrap();
    assert_eq!(report, preview["report"]);
    assert_eq!(report["project"], payload["project"]);
    assert_eq!(report["state"]["open_work_cards"], 1);
    assert_eq!(report["state"]["project_memory"], result["memory"]);
    for pointer in [
        "/open_cards",
        "/memory",
        "/facts/files",
        "/facts/permissions",
        "/facts/active_runs",
    ] {
        let mut partial = result.clone();
        *partial.pointer_mut(pointer).unwrap() = Value::Null;
        assert!(render(&partial).is_none());
    }
}
