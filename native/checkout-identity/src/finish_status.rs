//! owner: FinishStatusReader; allowed imports: read-only path/file and Python JSON helpers;
//! forbidden imports: lifecycle writers, locks, network;
//! callers/tests: agent-finish-status launcher and finish evidence projection test;
//! verification: bounded reads, status and registry precedence.

use crate::{
    discovery_fs::DiscoveryFs,
    python_input_file::{FileRead, PythonInputFile},
    python_json::{Object, ParseOutcome, PythonJson, Value},
    python_text::PythonText,
};
use std::{ffi::OsString, path::Path};

const MAX_EVIDENCE_BYTES: u64 = 512 * 1024;

pub(crate) struct FinishStatusReader;

impl FinishStatusReader {
    pub(crate) fn render(args: &[OsString]) -> Option<String> {
        let mut project = None;
        let mut run_id = None;
        let mut args = args.iter();
        while let Some(flag) = args.next() {
            let raw = flag.to_str()?;
            let (name, inline) = raw
                .split_once('=')
                .map_or((raw, None), |(k, v)| (k, Some(v)));
            let slot = match name {
                "--project" => &mut project,
                "--run-id" => &mut run_id,
                _ => return None,
            };
            // argparse stores the last value. An attached value is literal.
            *slot = Some(match inline {
                Some(value) => value,
                None => {
                    let value = args.next()?.to_str()?;
                    PythonText::ordinary_option_value(value).then_some(value)?
                }
            });
        }
        PythonJson::render(&Self::projection(Path::new(project?), run_id)?, true, false)
    }

    pub(crate) fn projection(project: &Path, run_id: Option<&str>) -> Option<Value> {
        let project = DiscoveryFs::resolve_allow_missing(project)?;
        let state = project.join(".moru");
        let status = if state.is_dir() {
            read(&state, run_id)?
        } else {
            Status::new(run_id, "unavailable")
        };
        Some(status.fields())
    }
}

fn load(path: &Path) -> Option<Value> {
    // An uncertain read (including a concurrent replacement) must defer.
    // An absent registry, unlike an unreadable snapshot, permits a finish alone.
    match PythonInputFile::read(path.as_os_str(), MAX_EVIDENCE_BYTES, true)? {
        FileRead::Bytes(bytes) => {
            let Ok(text) = std::str::from_utf8(&bytes) else {
                return Some(Value::Null);
            };
            match PythonJson::parse_outcome(text) {
                ParseOutcome::Value(value) => Some(value),
                ParseOutcome::Invalid => Some(Value::Null),
                ParseOutcome::Unsupported => None,
            }
        }
        FileRead::Error(_) | FileRead::TooLarge => Some(Value::Null),
    }
}

fn valid_id(value: &str) -> bool {
    (8..=64).contains(&value.len())
        && value
            .bytes()
            .all(|byte| byte.is_ascii_hexdigit() || byte == b'-')
}

fn preflight_id(path: &Value) -> Option<String> {
    let normalized = path.as_str()?.replace('\\', "/");
    let path = normalized.strip_suffix('\n').unwrap_or(&normalized);
    let (parent, file) = path.rsplit_once('/')?;
    if !file.eq_ignore_ascii_case("preflight.json") {
        return None;
    }
    let (prefix, id) = parent.rsplit_once('/')?;
    (prefix.to_ascii_lowercase().ends_with("/.moru/runs") && valid_id(id)).then(|| id.to_owned())
}

fn read(state: &Path, requested: Option<&str>) -> Option<Status> {
    let finish_path = state.join("finish.json");
    let finish = load(&finish_path)?;
    let finish_id = preflight_id(&finish["preflight_evidence"]);
    let Some(target) = requested
        .filter(|id| !id.is_empty())
        .or(finish_id.as_deref())
    else {
        return Some(Status::new(None, "unverified"));
    };
    if !valid_id(target.strip_suffix('\n').unwrap_or(target)) {
        return Some(Status::new(Some(target), "invalid_run_id"));
    }

    let registry_path = state.join("run-registry.json");
    let registry = load(&registry_path)?;
    let entry = registry["runs"].as_array().and_then(|runs| {
        runs.iter()
            .rev()
            .find(|entry| entry["run_id"].as_str() == Some(target))
    });
    let mut status = Status::new(Some(target), "missing");
    if finish_id.as_deref() == Some(target) {
        status.apply_finish(&finish, entry);
        status.evidence_path = string(finish_path.to_str()?);
    } else if let Some(entry) = entry {
        if PythonJson::truthy(&entry["state"]) {
            status.status = PythonJson::string(&entry["state"]);
        } else {
            status.status = "unverified".into();
        }
        status.recorded_at = entry["updated_at"].clone();
        status.evidence_path = string(registry_path.to_str()?);
    } else {
        status.evidence_path = string(finish_path.to_str()?);
    }
    Some(status)
}

fn string(value: &str) -> Value {
    Value::String(value.to_owned())
}

struct Status {
    run_id: Value,
    verified: bool,
    status: String,
    overall: Value,
    gates: Vec<Value>,
    recorded_at: Value,
    evidence_path: Value,
}

impl Status {
    fn new(id: Option<&str>, status: &str) -> Self {
        Self {
            run_id: id.map_or(Value::Null, string),
            verified: false,
            status: status.into(),
            overall: Value::Null,
            gates: Vec::new(),
            recorded_at: Value::Null,
            evidence_path: Value::Null,
        }
    }

    fn apply_finish(&mut self, finish: &Value, entry: Option<&Value>) {
        if let Some(missed) = finish["missed_gates"].as_array() {
            self.gates = missed
                .iter()
                .map(|gate| Value::String(PythonJson::string(gate)))
                .collect();
        }
        let failures = finish["failures"]
            .as_array()
            .is_some_and(|items| !items.is_empty());
        self.verified = self.gates.is_empty()
            && !failures
            && entry.map_or(true, |entry| entry["state"].as_str() == Some("completed"));
        self.status = if self.verified { "completed" } else { "failed" }.into();
        let overall = &finish["vibeguard"]["overall"]["status"];
        if !matches!(overall, Value::Null) {
            self.overall = Value::String(PythonJson::string(overall));
        }
        self.recorded_at = if PythonJson::truthy(&finish["timestamp"]) {
            finish["timestamp"].clone()
        } else {
            entry.map_or(Value::Null, |entry| entry["updated_at"].clone())
        };
    }

    fn fields(self) -> Value {
        let mut fields = Object::new();
        for (key, value) in [
            ("run_id", self.run_id),
            ("finish_verified", Value::Bool(self.verified)),
            ("finish_status", Value::String(self.status)),
            ("vibeguard_overall", self.overall),
            ("remaining_gates", Value::Array(self.gates)),
            ("recorded_at", self.recorded_at),
            ("evidence_path", self.evidence_path),
        ] {
            fields.insert(key.into(), value);
        }
        Value::Object(fields)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn attached_and_repeated_options_keep_argparse_precedence() {
        let path = Path::new(env!("CARGO_MANIFEST_DIR")).join("Cargo.toml");
        let attached = OsString::from(format!("--project={}", path.display()));
        let args = [
            "--run-id=deadbeef".into(),
            "--project".into(),
            "unused".into(),
            attached.clone(),
            "--run-id=-x=y".into(),
        ];
        let result: serde_json::Value =
            serde_json::from_str(&FinishStatusReader::render(&args).unwrap()).unwrap();
        assert_eq!(result["run_id"], "-x=y");
        assert_eq!(result["finish_status"], "unavailable");
        for (suffix, expected) in [(vec!["--run-id="], ""), (vec!["--run-id", "-1"], "-1")] {
            let mut args = vec![attached.clone()];
            args.extend(suffix.into_iter().map(OsString::from));
            let result: serde_json::Value =
                serde_json::from_str(&FinishStatusReader::render(&args).unwrap()).unwrap();
            assert_eq!(result["run_id"], expected);
        }
        assert!(FinishStatusReader::render(&["--run-id".into(), attached.clone()]).is_none());
        assert!(FinishStatusReader::render(&[attached.clone(), "--help".into()]).is_none());
        assert!(FinishStatusReader::render(&[attached, "--project".into()]).is_none());
    }

    #[test]
    fn native_cli_renders_unavailable_and_failed_finish_projection() {
        // A regular file cannot contain a .moru directory.
        let args = [
            "--project".into(),
            Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("Cargo.toml")
                .into_os_string(),
            "--run-id".into(),
            "abcd1234".into(),
        ];
        let output = FinishStatusReader::render(&args).unwrap();
        assert!(output.contains(r#""finish_status": "unavailable""#));

        let mut status = Status::new(Some("abcd1234"), "missing");
        status.apply_finish(
            &PythonJson::parse(
                r#"{"missed_gates":["tests",true],"vibeguard":{"overall":{"status":"Ready"}}}"#,
            )
            .unwrap(),
            Some(&PythonJson::parse(r#"{"state":"completed","updated_at":"now"}"#).unwrap()),
        );
        let text = PythonJson::render(&status.fields(), true, false).unwrap();
        let output: serde_json::Value = serde_json::from_str(&text).unwrap();
        assert_eq!(output["finish_status"], "failed");
        assert_eq!(
            output["remaining_gates"],
            serde_json::json!(["tests", "True"])
        );
        assert_eq!(output["recorded_at"], "now");
        assert_eq!(output["vibeguard_overall"], "Ready");
    }
}
