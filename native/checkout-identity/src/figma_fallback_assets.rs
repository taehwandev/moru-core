//! owner: first eligible fallback asset per ancestor and image format;
//! allowed imports: serde_json, std collections; forbidden imports: network, filesystem, process;
//! callers/tests: figma_render.py and test_figma_handoff_policy_native.py;
//! verification: rustfmt and offline asset rendering tests.
use serde_json::{json, Value};
use std::collections::HashSet;

pub(super) fn select(payload: &Value) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(2..=16384).contains(&rows.len()) {
        return None;
    }
    let mut seen = HashSet::new();
    let mut indices = Vec::new();
    for (index, row) in rows.iter().enumerate() {
        let [slot, png, admitted] = row.as_array()?.as_slice() else {
            return None;
        };
        let slot = usize::try_from(slot.as_u64()?).ok()?;
        if slot > index {
            return None;
        }
        let key = (slot, png.as_bool()?);
        if admitted.as_bool()? && seen.insert(key) {
            indices.push(index);
        }
    }
    Some(json!({"indices": indices}))
}
