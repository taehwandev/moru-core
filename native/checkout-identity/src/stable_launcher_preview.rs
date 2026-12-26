//! owner: stable launcher dry-run readiness from local observations;
//! allowed imports: serde_json, stable_launcher_policy;
//! forbidden imports: filesystem, environment, subprocesses, installer;
//! callers/tests: stable_launcher.py, test_stable_launcher_policy_native.py;
//! verification: rustfmt and mocked dry-run tests.
use super::stable_launcher_policy::StableLauncherPolicy;
use serde_json::{json, Value};

pub(super) fn preview(payload: &Value) -> Option<Value> {
    let exists = payload.get("exists")?.as_bool()?;
    let matches = payload.get("text_matches")?.as_bool()?;
    let executable = payload.get("executable")?.as_bool()?;
    let has_native = payload.get("has_native")?.as_bool()?;
    let native_ok = payload.get("native_ok")?.as_bool()?;
    let pointer_exists = payload.get("pointer_exists")?.as_bool()?;
    let pointer_matches = payload.get("pointer_matches")?.as_bool()?;
    if payload.as_object()?.len() != 7 || (!has_native && !native_ok) {
        return None;
    }
    StableLauncherPolicy::probe(
        "stable-launcher-install-plan",
        &json!({
            "mode": "install_plan", "dry_run": true, "downgrades": false, "detail": null,
            "launcher_ok": exists && matches && executable && native_ok,
            "pointer_ok": pointer_exists && pointer_matches,
            "has_native": has_native, "native_ok": native_ok,
            "launcher_path": "launcher", "pointer_path": "pointer"
        }),
    )
}
