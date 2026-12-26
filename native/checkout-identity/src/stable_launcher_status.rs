//! owner: stable launcher status from local observations; allowed imports: serde_json, stable_launcher_policy;
//! forbidden imports: filesystem, environment, subprocesses, network;
//! callers/tests: stable_launcher.py, test_stable_launcher_policy_native.py;
//! verification: rustfmt and offline launcher policy tests.
use super::stable_launcher_policy::StableLauncherPolicy;
use serde_json::{json, Value};

pub(super) fn evaluate(payload: &Value) -> Option<Value> {
    let exists = payload.get("exists")?.as_bool()?;
    let matches = payload.get("text_matches")?.as_bool()?;
    let executable = payload.get("executable")?.as_bool()?;
    let artifact_ok = payload.get("artifact_ok")?.as_bool()?;
    StableLauncherPolicy::probe(
        "stable-launcher-install-plan",
        &json!({
            "mode": "issue_classify",
            "launcher_ok": exists && matches && executable && artifact_ok,
            "pointer_ok": payload.get("pointer_ok")?.as_bool()?,
            "setup_script_path": payload.get("setup_script_path")?.as_str()?,
        }),
    )
}
