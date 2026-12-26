//! owner: mutation spec field validation and first error selection;
//! allowed imports: serde_json; forbidden imports: filesystem, process and environment;
//! callers/tests: completion_process and test_mutation_check_policy_native;
//! verification: focused mutation spec tests and rustfmt.
use serde_json::{json, Value};

pub(super) fn validate(payload: &Value) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    if payload.as_object()?.len() != 1 || rows.len() > 4096 {
        return None;
    }
    let fields = ["label", "file", "old", "new"];
    for (index, row) in rows.iter().enumerate() {
        if row.is_null() {
            return Some(json!({"error": format!("mutant {index} is not an object")}));
        }
        let flags = row.as_array()?;
        if flags.len() != fields.len() {
            return None;
        }
        for (field, flag) in fields.iter().zip(flags) {
            if !flag.as_bool()? {
                return Some(json!({"error": format!("mutant {index} is missing {field}")}));
            }
        }
    }
    Some(json!({"error": null}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn first_invalid_field_wins() {
        let payload = json!({"rows":[[true,true,true,true],[true,false,false,true],null]});
        assert_eq!(
            validate(&payload),
            Some(json!({"error":"mutant 1 is missing file"}))
        );
        assert_eq!(validate(&json!({"rows":[[1,true,true,true]]})), None);
    }
}
