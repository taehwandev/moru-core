//! Owner: bounded run-evidence reads and field projection for status trends.
//! Allowed: read-only regular-file access, Python text helpers and JSON.
//! Forbidden: raw prompt/argv transport, state writes, locks, and providers.
//! Callers/tests: completion probe and the Python observability report fixture.
use super::status_trend_route::route_token;
use crate::{
    discovery_fs::DiscoveryFs,
    python_input_file::{FileRead, PythonInputFile},
    python_json::{InputDiagnostic, PythonJson},
    text::Text,
};
use serde_json::{json, Map, Value};
use std::{collections::HashMap, fs, path::Path};

const MAX_ENTRIES: usize = 4096;
const MAX_FILE_BYTES: u64 = 1024 * 1024;
const MAX_SCAN_BYTES: u64 = 32 * MAX_FILE_BYTES;
const MAX_RESULT_BYTES: usize = 512 * 1024;
type Object = Map<String, Value>;

#[path = "status_trend_projection_budget.rs"]
pub(super) mod projection_budget;
use projection_budget::ProjectionBudget;

pub(super) fn read(request: &Value) -> Option<Value> {
    let state = Path::new(request.get("state_dir")?.as_str()?);
    if !state.is_absolute() || state.file_name()?.to_str()? != ".moru" {
        return None;
    }
    let mut remaining = MAX_SCAN_BYTES;
    let registry =
        read_object(&state.join("run-registry.json"), &mut remaining)?.unwrap_or_default();
    let mut by_id = HashMap::new();
    if let Some(rows) = registry.get("runs").and_then(Value::as_array) {
        for item in rows.iter().filter_map(Value::as_object) {
            if let Some(id) = item.get("run_id").filter(|id| truthy(id)) {
                by_id.insert(id.as_str()?, item);
            }
        }
    }

    let runs = state.join("runs");
    if !metadata(&runs)?.is_some_and(|meta| meta.is_dir()) {
        return Some(json!({"runs": []}));
    }
    let entries = fs::read_dir(&runs).ok()?;
    let mut names = Vec::new();
    for entry in entries.take(MAX_ENTRIES + 1) {
        if names.len() == MAX_ENTRIES {
            return None;
        }
        names.push(entry.ok()?.file_name().into_string().ok()?);
    }
    names.sort_unstable();
    let mut rows = Vec::new();
    let mut budget = ProjectionBudget::new(MAX_RESULT_BYTES);
    for name in names {
        let directory = runs.join(&name);
        let Some(preflight) = read_object(&directory.join("preflight.json"), &mut remaining)?
        else {
            continue;
        };
        if preflight.is_empty() {
            continue;
        }
        let empty = Object::new();
        let registry = project(
            by_id.get(name.as_str()).copied().unwrap_or(&empty),
            &[
                "command",
                "started_at",
                "updated_at",
                "state",
                "resume_generation",
            ],
        )?;
        let (preflight, docs) = project_preflight(&preflight)?;
        let gates = read_object(&directory.join("gate-evidence.json"), &mut remaining)?;
        let reused = count_reused(gates.as_ref())?;
        let row = Value::Array(vec![
            Value::String(name),
            Value::Object(registry),
            Value::Object(preflight),
            Value::from(docs),
            Value::from(reused),
        ]);
        budget.reserve_row(&row)?;
        rows.push(row);
    }
    Some(Value::Object(Object::from_iter([(
        "runs".into(),
        Value::Array(rows),
    )])))
}

fn metadata(path: &Path) -> Option<Option<fs::Metadata>> {
    match fs::metadata(path) {
        Ok(meta) => Some(Some(meta)),
        Err(error) if matches!(error.raw_os_error(), Some(libc::ENOENT | libc::ENOTDIR)) => {
            Some(None)
        }
        Err(_) => None,
    }
}

fn read_object(path: &Path, remaining: &mut u64) -> Option<Option<Object>> {
    let Some(meta) = metadata(path)? else {
        return Some(None);
    };
    if !meta.is_file() {
        return None;
    }
    let FileRead::Bytes(bytes) =
        PythonInputFile::read(path.as_os_str(), (*remaining).min(MAX_FILE_BYTES), false)?
    else {
        return None;
    };
    *remaining = remaining.checked_sub(bytes.len().try_into().ok()?)?;
    let source = std::str::from_utf8(&bytes).ok()?;
    // CR and LF are both JSON whitespace. No source positions escape this
    // reader, so parsing the borrowed text preserves syntax classification.
    let invalid = || {
        Some(Some(Map::from_iter([(
            "invalid_json".into(),
            Value::Bool(true),
        )])))
    };
    match serde_json::from_str::<Value>(source) {
        Ok(Value::Object(object)) => Some(Some(object)),
        Ok(_) => invalid(),
        Err(_)
            if matches!(
                PythonJson::parse_with_diagnostic(source, None, None),
                Err(InputDiagnostic::Syntax(_))
            ) =>
        {
            invalid()
        }
        Err(_) => None,
    }
}

fn project(source: &Object, keys: &[&str]) -> Option<Object> {
    let mut fields = Object::new();
    for &key in keys {
        let Some(value) = source.get(key) else {
            continue;
        };
        // Route selection ignores non-strings, including argv arrays.
        if matches!(key, "command" | "workflow_command")
            && value.as_str().and_then(route_token).is_none()
        {
            continue;
        }
        // Only resume_generation has Python int() semantics. Preserve the
        // original float until after registry/session truthiness selection.
        let numeric_generation = key == "resume_generation"
            && value.is_f64()
            && value
                .as_f64()
                .is_some_and(|n| n >= i64::MIN as f64 && n < -(i64::MIN as f64));
        // Empty collections and signed zero carry no nested content and
        // take the same fallback branch as null during metadata selection.
        if truthy(value)
            && !value.is_boolean()
            && !value.is_string()
            && value.as_i64().is_none()
            && value.as_u64().is_none()
            && !numeric_generation
        {
            return None;
        }
        fields.insert(key.to_owned(), value.clone());
    }
    Some(fields)
}

fn project_preflight(source: &Object) -> Option<(Object, usize)> {
    let mut result = project(source, &["timestamp"])?;
    for (section, keys) in [
        (
            "runtime_session",
            &[
                "runtime",
                "session_id",
                "resume_generation",
                "model",
                "reasoning_effort",
            ][..],
        ),
        ("work", &["previous_action", "id"][..]),
        ("route", &["command", "workflow_command"][..]),
    ] {
        if let Some(data) = source.get(section).and_then(Value::as_object) {
            result.insert(section.into(), Value::Object(project(data, keys)?));
        }
    }
    let docs = source
        .get("route")
        .and_then(|route| route.get("required_docs"))
        .and_then(Value::as_array)
        .map_or(0, Vec::len);
    if let Some(argv) = source
        .get("route_command")
        .and_then(|data| data.get("command"))
        .and_then(Value::as_array)
    {
        if argv.get(2).and_then(Value::as_str) == Some("route") {
            if let Some(token) = argv.get(3).and_then(Value::as_str).and_then(route_token) {
                result.insert(
                    "route_command".into(),
                    json!({"command": [null, null, "route", token]}),
                );
            }
        }
    }
    Some((result, docs))
}

fn count_reused(file: Option<&Object>) -> Option<usize> {
    let Some(entries) = file
        .and_then(|file| file.get("entries"))
        .and_then(Value::as_array)
    else {
        return Some(0);
    };
    let mut total = 0;
    for entry in entries.iter().filter_map(Value::as_object) {
        let reused = entry.get("reused").is_some_and(truthy);
        let provenance = entry.get("reuse_provenance").is_some_and(Value::is_object);
        if reused || provenance {
            total += 1;
        } else if let Some(source) = entry.get("source").and_then(Value::as_str) {
            if matches!(
                DiscoveryFs::lower(Text::py_strip(source))?.as_str(),
                "reuse" | "reused"
            ) {
                total += 1;
            }
        }
    }
    Some(total)
}

fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(value) => *value,
        Value::Number(value) => value.as_f64().is_some_and(|value| value != 0.0),
        Value::String(value) => !value.is_empty(),
        Value::Array(value) => !value.is_empty(),
        Value::Object(value) => !value.is_empty(),
    }
}

#[cfg(test)]
mod tests {
    use super::{json, project, project_preflight, ProjectionBudget};

    #[test]
    fn row_limit_includes_utf8_escapes_and_each_separator() {
        let row = json!(["한글", {}, {"timestamp": "a\n\"b"}, 3, 4]);
        let size = serde_json::to_vec(&row).unwrap().len() + 1;
        let mut exact = ProjectionBudget::new(size * 2);
        assert!(exact.reserve_row(&row).is_some());
        assert!(exact.reserve_row(&row).is_some());
        assert!(exact.reserve_row(&json!(null)).is_none());
        assert!(ProjectionBudget::new(size - 1).reserve_row(&row).is_none());
    }

    #[test]
    fn empty_metadata_preserves_source_shape_without_admitting_nested_content() {
        let value = json!({"state":{}, "started_at":[], "updated_at":-0.0});
        let fields = project(
            value.as_object().unwrap(),
            &["state", "started_at", "updated_at"],
        )
        .unwrap();
        assert_eq!(json!(fields), value);
        for rejected in [json!(["private"]), json!({"nested":1}), json!(0.1)] {
            let raw = json!({"state":rejected});
            assert!(project(raw.as_object().unwrap(), &["state"]).is_none());
        }
    }

    #[test]
    fn generation_is_not_truncated_before_source_selection() {
        let raw = json!({"resume_generation":0.5, "state":0.5,
            "runtime_session":{"resume_generation":-0.0}});
        let source = raw.as_object().unwrap();
        assert_eq!(
            project(source, &["resume_generation"]).unwrap()["resume_generation"],
            json!(0.5)
        );
        assert!(project(source, &["state"]).is_none());
        let (fields, _) = project_preflight(source).unwrap();
        assert_eq!(fields["runtime_session"]["resume_generation"], json!(-0.0));
        let large = json!({"resume_generation":1e30});
        assert!(project(large.as_object().unwrap(), &["resume_generation"]).is_none());
    }

    #[test]
    fn discard_compound_commands_without_exposing_argv() {
        let raw = json!({
            "command": ["ignored"],
            "route": {"command": {"ignored": true}, "workflow_command": "review"},
            "route_command": {"command": ["ignored", "ignored", "route", "test", "ignored"]},
            "state": ["invalid"]
        });
        let source = raw.as_object().unwrap();
        assert!(project(source, &["command"]).unwrap().is_empty());
        assert!(project(source, &["state"]).is_none());
        let (fields, _) = project_preflight(source).unwrap();
        assert_eq!(fields["route"], json!({"workflow_command": "review"}));
        assert_eq!(
            fields["route_command"],
            json!({"command": [null, null, "route", "test"]})
        );
    }
}
