//! owner: FinishStatusReadProbe; allowed imports: read-only finish_status, PythonJson, serde_json;
//! forbidden imports: lifecycle writers, locks, network, shells;
//! callers/tests: agent_finish_status.FinishStatusReader.read, test_agent_finish_status;
//! verification: shared finish projection, lossless response or fallback.

use crate::{
    finish_status::FinishStatusReader,
    python_json::{Number, Value as PyValue},
};
use serde_json::Value;
use std::path::Path;

pub(super) struct FinishStatusReadProbe;

impl FinishStatusReadProbe {
    pub(super) fn read(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let project = Path::new(obj.get("project")?.as_str()?);
        let run_id = match obj.get("run_id") {
            None | Some(Value::Null) => None,
            Some(Value::String(s)) => Some(s.as_str()),
            _ => return None,
        };
        Self::to_wire(&FinishStatusReader::projection(project, run_id)?)
    }

    /// Convert without rendering and reparsing. The probe protocol cannot
    /// represent unbounded Python integers or nonfinite floating-point values.
    fn to_wire(value: &PyValue) -> Option<serde_json::Value> {
        use serde_json::Value as Wire;
        Some(match value {
            PyValue::Null => Wire::Null,
            PyValue::Bool(flag) => Wire::Bool(*flag),
            PyValue::String(text) => Wire::String(text.clone()),
            PyValue::Number(Number::Integer(digits)) => digits
                .parse::<i64>()
                .map(Wire::from)
                .or_else(|_| digits.parse::<u64>().map(Wire::from))
                .ok()?,
            PyValue::Number(Number::Float(n)) => Wire::Number(serde_json::Number::from_f64(*n)?),
            PyValue::Array(items) => {
                Wire::Array(items.iter().map(Self::to_wire).collect::<Option<_>>()?)
            }
            PyValue::Object(obj) => Wire::Object(
                obj.iter()
                    .map(|(key, value)| Some((key.clone(), Self::to_wire(value)?)))
                    .collect::<Option<_>>()?,
            ),
        })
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
    let cli = || FinishStatusReader::render(&["--project".into(), root.clone().into_os_string()]);
    assert_eq!(probe().unwrap()["finish_verified"], true);
    assert!(cli().unwrap().contains(r#""finish_verified": true"#));
    fs::write(
        &registry,
        r#"{"runs":[{"run_id":"abcd1234","state":"completed"},{"run_id":"abcd1234","state":"running"}]}"#,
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

#[test]
fn probe_preserves_wire_numbers_and_declines_unrepresentable_timestamps() {
    use std::fs;
    let root = std::env::temp_dir().join(format!("moru-finish-wire-{}", std::process::id()));
    let state = root.join(".moru");
    fs::create_dir_all(&state).unwrap();
    let probe = || FinishStatusReadProbe::read(&serde_json::json!({"project":root}));
    let cli = || FinishStatusReader::render(&["--project".into(), root.clone().into_os_string()]);
    for number in [
        "18446744073709551615",
        "-1",
        "1.25",
        "18446744073709551616",
        "NaN",
    ] {
        let source = r#"{"preflight_evidence":"/.moru/runs/abcd1234/preflight.json","timestamp":{"시각":[NUMBER]}}"#;
        fs::write(state.join("finish.json"), source.replace("NUMBER", number)).unwrap();
        let text = cli().unwrap();
        assert!(text.contains(number));
        if matches!(number, "18446744073709551616" | "NaN") {
            assert!(probe().is_none());
        } else {
            assert_eq!(
                probe().unwrap(),
                serde_json::from_str::<Value>(&text).unwrap()
            );
        }
    }
    fs::remove_dir_all(root).unwrap();
}
