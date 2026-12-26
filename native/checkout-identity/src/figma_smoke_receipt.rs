//! owner: sampled frame receipt admission; allowed imports: figma_smoke_frames, serde_json;
//! forbidden imports: filesystem, network, environment, subprocesses;
//! callers/tests: live_smoke.py, test_figma_live_smoke_policy_native.py;
//! verification: rustfmt and offline live smoke tests.
use super::figma_smoke_frames;
use serde_json::{json, Value};

fn dimensions(sample: &str) -> bool {
    let Some(pair) = sample.strip_prefix('(').and_then(|s| s.strip_suffix(')')) else {
        return false;
    };
    let Some((width, height)) = pair.split_once(", ") else {
        return false;
    };
    [width, height]
        .iter()
        .all(|s| (1..=10).contains(&s.len()) && s.bytes().all(|b| b.is_ascii_digit()))
}

pub(super) fn validate(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 5 {
        return None;
    }
    let quick = payload.get("quick")?.as_bool()?;
    let svg = payload.get("svg_count")?.as_u64().filter(|n| *n <= 32000)?;
    let missing = payload.get("missing_svg_count")?.as_u64()?;
    let sample = payload.get("sample")?.as_str()?;
    let frames = payload.get("frames")?.as_array()?;
    if missing != u64::from(!quick && svg == 0)
        || (sample != "None" && (frames.is_empty() || !dimensions(sample)))
    {
        return Some(json!({"valid": false}));
    }
    figma_smoke_frames::validate(payload)
}
