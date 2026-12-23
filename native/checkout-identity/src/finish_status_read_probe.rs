//! owner: FinishStatusReadProbe; allowed imports: read-only DiscoveryFs, PythonInputFile, PythonJson, serde_json;
//! forbidden imports: lifecycle writers, locks, network, shells;
//! callers/tests: agent_finish_status.FinishStatusReader.read, test_agent_finish_status;
//! verification: bounded 512 KiB read, run-id validation, finish.json and run-registry.json precedence.

use crate::{
    discovery_fs::DiscoveryFs,
    python_input_file::{FileRead, PythonInputFile},
    python_json::{Object, ParseOutcome, PythonJson, Value as PyValue},
};
use serde_json::Value;
use std::path::Path;

const MAX_EVIDENCE_BYTES: u64 = 512 * 1024;

pub(super) struct FinishStatusReadProbe;

impl FinishStatusReadProbe {
    pub(super) fn read(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let project_str = obj.get("project")?.as_str()?;
        let run_id = match obj.get("run_id") {
            None | Some(Value::Null) => None,
            Some(Value::String(s)) => Some(s.as_str()),
            _ => return None,
        };
        let project = DiscoveryFs::resolve_allow_missing(Path::new(project_str))?;
        let state = project.join(".moru");
        let fields = if state.is_dir() {
            Self::inspect_state(&state, run_id)?
        } else {
            Self::empty_fields(run_id, "unavailable")
        };
        let rendered = PythonJson::render(&PyValue::Object(fields), false, false)?;
        serde_json::from_str(&rendered).ok()
    }

    fn load_json(path: &Path) -> Option<PyValue> {
        // An uncertain read (including a concurrent replacement) must defer.
        // An absent registry, unlike an unreadable snapshot, permits a finish alone.
        match PythonInputFile::read(path.as_os_str(), MAX_EVIDENCE_BYTES, true)? {
            FileRead::Bytes(bytes) => {
                let Ok(text) = std::str::from_utf8(&bytes) else {
                    return Some(PyValue::Null);
                };
                match PythonJson::parse_outcome(text) {
                    ParseOutcome::Value(v @ PyValue::Object(_)) => Some(v),
                    ParseOutcome::Value(_) | ParseOutcome::Invalid => Some(PyValue::Null),
                    ParseOutcome::Unsupported => None,
                }
            }
            FileRead::Error(_) | FileRead::TooLarge => Some(PyValue::Null),
        }
    }

    fn valid_id(value: &str) -> bool {
        (8..=64).contains(&value.len()) && value.bytes().all(|b| b.is_ascii_hexdigit() || b == b'-')
    }

    fn preflight_id(path: &PyValue) -> Option<String> {
        let norm = path.as_str()?.replace('\\', "/");
        let trimmed = norm.strip_suffix('\n').unwrap_or(&norm);
        let (parent, file) = trimmed.rsplit_once('/')?;
        if !file.eq_ignore_ascii_case("preflight.json") {
            return None;
        }
        let (prefix, id) = parent.rsplit_once('/')?;
        (prefix.to_ascii_lowercase().ends_with("/.moru/runs") && Self::valid_id(id))
            .then(|| id.to_owned())
    }

    fn empty_fields(id: Option<&str>, status: &str) -> Object {
        let mut fields = Object::new();
        for (k, v) in [
            (
                "run_id",
                id.map_or(PyValue::Null, |s| PyValue::String(s.to_owned())),
            ),
            ("finish_verified", PyValue::Bool(false)),
            ("finish_status", PyValue::String(status.to_owned())),
            ("vibeguard_overall", PyValue::Null),
            ("remaining_gates", PyValue::Array(Vec::new())),
            ("recorded_at", PyValue::Null),
            ("evidence_path", PyValue::Null),
        ] {
            fields.insert(k.into(), v);
        }
        fields
    }

    fn inspect_state(state: &Path, requested: Option<&str>) -> Option<Object> {
        let finish_path = state.join("finish.json");
        let finish = Self::load_json(&finish_path)?;
        let finish_id = Self::preflight_id(&finish["preflight_evidence"]);
        let Some(target) = requested
            .filter(|id| !id.is_empty())
            .or(finish_id.as_deref())
        else {
            return Some(Self::empty_fields(None, "unverified"));
        };
        if !Self::valid_id(target.strip_suffix('\n').unwrap_or(target)) {
            return Some(Self::empty_fields(Some(target), "invalid_run_id"));
        }
        let registry_path = state.join("run-registry.json");
        let registry = Self::load_json(&registry_path)?;
        let entry = registry["runs"].as_array().and_then(|runs| {
            runs.iter()
                .rev()
                .find(|e| e["run_id"].as_str() == Some(target))
        });
        let mut fields = Self::empty_fields(Some(target), "missing");
        if finish_id.as_deref() == Some(target) {
            let gates: Vec<PyValue> =
                finish["missed_gates"]
                    .as_array()
                    .map_or_else(Vec::new, |items| {
                        items
                            .iter()
                            .map(|g| PyValue::String(PythonJson::string(g)))
                            .collect()
                    });
            let has_failures = finish["failures"]
                .as_array()
                .is_some_and(|items| !items.is_empty());
            let reg_ok = entry.map_or(true, |e| e["state"].as_str() == Some("completed"));
            let verified = gates.is_empty() && !has_failures && reg_ok;
            fields.insert("finish_verified".into(), PyValue::Bool(verified));
            fields.insert(
                "finish_status".into(),
                PyValue::String(if verified { "completed" } else { "failed" }.into()),
            );
            let overall = &finish["vibeguard"]["overall"]["status"];
            if !matches!(overall, PyValue::Null) {
                fields.insert(
                    "vibeguard_overall".into(),
                    PyValue::String(PythonJson::string(overall)),
                );
            }
            fields.insert("remaining_gates".into(), PyValue::Array(gates));
            let recorded = if PythonJson::truthy(&finish["timestamp"]) {
                finish["timestamp"].clone()
            } else {
                entry.map_or(PyValue::Null, |e| e["updated_at"].clone())
            };
            fields.insert("recorded_at".into(), recorded);
            fields.insert(
                "evidence_path".into(),
                PyValue::String(finish_path.to_str()?.to_owned()),
            );
        } else if let Some(entry) = entry {
            let st = if PythonJson::truthy(&entry["state"]) {
                PythonJson::string(&entry["state"])
            } else {
                "unverified".into()
            };
            fields.insert("finish_status".into(), PyValue::String(st));
            fields.insert("recorded_at".into(), entry["updated_at"].clone());
            fields.insert(
                "evidence_path".into(),
                PyValue::String(registry_path.to_str()?.to_owned()),
            );
        } else {
            fields.insert(
                "evidence_path".into(),
                PyValue::String(finish_path.to_str()?.to_owned()),
            );
        }
        Some(fields)
    }
}

#[test]
fn uncertain_registry_defers_cli_and_probe_instead_of_proving_completion() {
    use std::{fs, os::unix::fs::symlink};
    let root = std::env::temp_dir().join(format!("moru-finish-uncertain-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let state = root.join(".moru");
    fs::create_dir(&state).unwrap();
    fs::write(
        state.join("finish.json"),
        r#"{"preflight_evidence":"/.moru/runs/abcd1234/preflight.json","missed_gates":[]}"#,
    )
    .unwrap();
    let registry = state.join("run-registry.json");
    let probe = || FinishStatusReadProbe::read(&serde_json::json!({"project":root}));
    let cli = || crate::finish_status::render(&["--project".into(), root.clone().into_os_string()]);
    assert_eq!(probe().unwrap()["finish_verified"], true);
    assert!(cli().unwrap().contains(r#""finish_verified": true"#));
    fs::write(
        &registry,
        r#"{"runs":[{"run_id":"abcd1234","state":"running"}]}"#,
    )
    .unwrap();
    assert_eq!(probe().unwrap()["finish_verified"], false);
    assert!(cli().unwrap().contains(r#""finish_verified": false"#));
    fs::remove_file(&registry).unwrap();
    symlink("/dev/null", &registry).unwrap();
    assert!(probe().is_none());
    assert!(cli().is_none());
    fs::remove_dir_all(root).unwrap();
}
