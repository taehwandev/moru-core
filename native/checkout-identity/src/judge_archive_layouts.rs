//! owner: recurring judge archive layouts; allowed imports: serde_json, page_verify_output;
//! forbidden imports: filesystem, network, process and judge state;
//! callers/tests: judge_service.py, test_judge_service_policy_native.py;
//! verification: offline archive parity and rustfmt.
use super::page_verify_output;
use serde_json::{json, Value};

pub(super) fn project(payload: &Value) -> Option<Value> {
    let shapes = payload.get("shapes")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(2..=8).contains(&shapes.len()) {
        return None;
    }
    let mut layouts = Vec::with_capacity(shapes.len());
    for (index, shape) in shapes.iter().enumerate() {
        if shapes[..index].contains(shape) {
            return None;
        }
        let row = page_verify_output::probe(&json!({"mode": "archive_row", "shape": shape}))?;
        layouts.push(row.get("row")?.clone());
    }
    Some(json!({"layouts": layouts}))
}
