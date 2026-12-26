//! owner: managed hook retention indexes; allowed imports: std and serde_json;
//! forbidden imports: filesystem, environment and processes;
//! callers/tests: completion_process and test_setup_hooks_policy_native;
//! verification: setup reconciliation tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let groups = payload.get("managed")?.as_array()?;
    if payload.as_object()?.len() != 1 || groups.len() > 1024 {
        return None;
    }
    let mut keep = Vec::new();
    let mut remaining = 4096usize;
    for group in groups {
        if group.is_null() {
            keep.push(None);
            continue;
        }
        let flags = group.as_array()?;
        remaining = remaining.checked_sub(flags.len())?;
        let mut indexes = Vec::new();
        for (index, flag) in flags.iter().enumerate() {
            if !flag.as_bool()? {
                indexes.push(index);
            }
        }
        keep.push(Some(indexes));
    }
    Some(json!({"keep":keep}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn opaque_groups_and_foreign_hooks_keep_order() {
        assert_eq!(
            plan(&json!({"managed":[null,[false,true,false],[true],[]]})),
            Some(json!({"keep":[null,[0,2],[],[]]}))
        );
        assert_eq!(plan(&json!({"managed":[[1]]})), None);
    }
}
