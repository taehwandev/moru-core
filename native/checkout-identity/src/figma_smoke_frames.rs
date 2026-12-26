//! owner: smoke frame receipt admission; allowed imports: serde_json;
//! forbidden imports: filesystem, network, subprocesses, environment;
//! callers/tests: live_smoke.py, test_figma_live_smoke_policy_native.py;
//! verification: rustfmt and offline live smoke tests.
use serde_json::{json, Value};

pub(super) fn validate(payload: &Value) -> Option<Value> {
    let frames = payload.get("frames")?.as_array()?;
    if frames.len() > 32000 {
        return None;
    }
    let mut previous = "";
    for frame in frames {
        let name = frame.as_str()?;
        if name <= previous
            || !name.starts_with("frames/")
            || name.matches('/').count() != 1
            || !name.ends_with(".png")
            || name.contains('\0')
        {
            return Some(json!({"valid": false}));
        }
        previous = name;
    }
    Some(json!({"valid": true}))
}
