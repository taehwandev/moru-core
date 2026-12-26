//! owner: Android manifest CLI emission order; allowed imports: android_manifest_policy, serde_json;
//! forbidden imports: filesystem, network, subprocesses, environment;
//! callers/tests: completion_process.rs, test_android_external_skill_manifest_policy_native.py;
//! verification: rustfmt and Android manifest CLI parity tests.
use super::android_manifest_policy::AndroidManifestPolicy;
use serde_json::{json, Value};

pub(super) fn project(payload: &Value) -> Option<Value> {
    let report = AndroidManifestPolicy::probe("android-manifest-drift-report", payload)?;
    let mut lines = Vec::new();
    for (stream, key) in [("stderr", "stderr_lines"), ("stdout", "stdout_lines")] {
        for line in report.get(key)?.as_array()? {
            lines.push(json!([stream, line.as_str()?]));
        }
    }
    Some(json!({"lines": lines, "exit_code": report.get("exit_code")?.as_i64()?}))
}
