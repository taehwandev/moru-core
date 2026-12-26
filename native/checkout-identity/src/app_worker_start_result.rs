//! owner: app worker run identifier precedence and start result;
//! allowed imports: app_worker_policy, serde_json;
//! forbidden imports: environment, filesystem, subprocesses;
//! callers/tests: agent_app_worker.py, test_agent_app_worker_policy_native.py;
//! verification: rustfmt and mocked app worker tests.
use super::app_worker_policy::AppWorkerPolicy;
use serde_json::{json, Value};

pub(super) fn project(payload: &Value) -> Option<Value> {
    let selected = AppWorkerPolicy::probe(
        "app-worker-pick-id",
        &json!({
            "kind": "pick", "parsed": payload.get("run")?,
            "keys": ["runId", "moruRunId", "run_id", "id"]
        }),
    )?;
    AppWorkerPolicy::probe(
        "app-worker-pick-id",
        &json!({
            "kind": "start_result", "project_id": payload.get("project_id")?,
            "task_id": payload.get("task_id")?, "runtime": payload.get("runtime")?,
            "run_id": selected.get("id")?
        }),
    )
}
