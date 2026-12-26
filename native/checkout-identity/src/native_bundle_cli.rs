//! owner: offline bundle argument selection; allowed imports: serde_json;
//! forbidden imports: filesystem, subprocesses, environment, network;
//! callers/tests: native-runtime-bundle.py, test_native_runtime_bundle_policy.py;
//! verification: rustfmt and mocked CLI tests.
use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let mut args = payload.get("argv")?.as_array()?.iter();
    let mut command = None;
    let mut root = payload.get("default_root")?.as_str()?;
    let mut bundle = None;
    while let Some(arg) = args.next() {
        let token = arg.as_str()?;
        if matches!(token, "pack" | "install") && command.is_none() {
            command = Some(token);
            continue;
        }
        let (flag, value) = match token.split_once('=') {
            Some(pair) => pair,
            None => (token, args.next()?.as_str()?),
        };
        match flag {
            "--root" => root = value,
            "--bundle" => bundle = Some(value),
            _ => return None,
        }
    }
    Some(json!({"command": command?, "root": root, "bundle": bundle?}))
}
