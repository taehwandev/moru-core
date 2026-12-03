//! Owner: read-only unittest discovery directory and pattern admission.
//! Allowed imports: std filesystem metadata and serde_json.
//! Forbidden: source reads, test execution, state writes or authority.
//! Callers/tests: unittest_command and test_verification_admission_native_callers.
//! Verification: canonical project containment and the Python filename-glob rule.
use serde_json::{json, Value};
use std::path::Path;

pub(crate) fn validate(payload: &Value) -> Option<Value> {
    let project = Path::new(payload.get("project")?.as_str()?);
    let directory = Path::new(payload.get("directory")?.as_str()?);
    let pattern = payload.get("pattern")?.as_str()?;
    if !project.is_absolute()
        || !directory.starts_with(project)
        || project.canonicalize().ok()? != project
        || directory.canonicalize().ok()? != directory
        || !directory.is_dir()
        || !pattern.ends_with(".py")
        || pattern.contains(['/', '\\', '\n'])
    {
        return None;
    }
    Some(json!({"valid": true}))
}
