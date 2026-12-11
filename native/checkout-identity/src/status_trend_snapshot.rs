//! Owner: batch the Python efficiency snapshot through the CLI's read-only pipeline.
//! Allowed imports: status_trend_pipeline, JSON and paths.
//! Forbidden imports: direct state or database access, writes, subprocesses and providers.
//! Callers/tests: completion_process, agent_observability and test_agent_observability.
//! Verification: EfficiencySnapshotBatchTests and rustfmt.
use super::status_trend_pipeline;
use serde_json::Value;
use std::path::Path;

fn absolute(value: &Value) -> Option<&Path> {
    let raw = value.as_str()?;
    let path = Path::new(raw);
    (path.is_absolute() && !raw.starts_with("//") && !raw.contains('\0')).then_some(path)
}

pub(super) fn snapshot(request: &Value) -> Option<Value> {
    let projects = request.get("projects")?.as_array()?;
    // Keep the discovery bound and preserve distinct ordered aliases of one project.
    if request.as_object()?.len() != 4 || projects.len() > 4096 {
        return None;
    }
    let projects = projects
        .iter()
        .map(|value| Some(absolute(value)?.to_owned()))
        .collect::<Option<Vec<_>>>()?;
    status_trend_pipeline::report(
        &projects,
        absolute(request.get("spill_db")?)?,
        absolute(request.get("codex_db")?)?,
        request.get("month")?.as_str()?,
    )
}
