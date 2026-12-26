//! owner: standalone AGY evidence reuse; allowed imports: serde_json;
//! forbidden imports: filesystem, environment, subprocesses;
//! callers/tests: agy_required_docs_hook.py, test_agy_required_docs_hook.py;
//! verification: rustfmt and required-docs tests.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(2..=8).contains(&rows.len()) {
        return None;
    }
    let mut reuse = Vec::new();
    for row in rows {
        if row.as_object()?.len() != 3 {
            return None;
        }
        let proven = row.get("proven")?.as_bool()?;
        let bound = row.get("bound")?.as_bool()?;
        let registered = row.get("registered")?.as_bool()?;
        reuse.push(proven && (bound || !registered));
    }
    Some(json!({"reuse": reuse}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn registered_without_claim_requires_resolution() {
        let mut batch = json!({"rows":[
            {"proven":true,"bound":false,"registered":true},
            {"proven":true,"bound":false,"registered":false},
            {"proven":false,"bound":true,"registered":true},
            {"proven":true,"bound":true,"registered":true}
        ]});
        assert_eq!(plan(&batch), Some(json!({"reuse":[false,true,false,true]})));
        batch["rows"][2]["bound"] = json!(1);
        assert!(plan(&batch).is_none());
    }
}
