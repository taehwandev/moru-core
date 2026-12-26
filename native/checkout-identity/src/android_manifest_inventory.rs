//! owner: Android snapshot inventory references and ordering;
//! allowed imports: serde_json, android_manifest_output;
//! forbidden imports: filesystem, environment, subprocesses;
//! callers/tests: completion_process, test_android_external_skill_manifest_policy_native;
//! verification: focused Android manifest tests and rustfmt.

use super::android_manifest_output;
use serde_json::Value;

fn expand(source: &mut Value) -> Option<()> {
    if !source.get("exists")?.as_bool()? {
        return Some(());
    }
    let actual = source.get("actual")?.as_array()?;
    let paths = actual
        .iter()
        .map(Value::as_str)
        .collect::<Option<Vec<_>>>()?;
    if paths.windows(2).any(|pair| pair[0] >= pair[1]) {
        return None;
    }
    let mut listed = Vec::new();
    for entry in source.get("listed")?.as_array()? {
        let path = match entry {
            Value::String(name) if paths.binary_search(&name.as_str()).is_err() => name.as_str(),
            Value::Number(n) => *paths.get(usize::try_from(n.as_u64()?).ok()?)?,
            _ => return None,
        };
        if listed.last().is_some_and(|previous| *previous >= path) {
            return None;
        }
        listed.push(path);
    }
    let expanded = serde_json::to_value(listed).ok()?;
    source["listed"] = expanded;
    Some(())
}

pub(super) fn project(payload: &Value) -> Option<Value> {
    let mut snapshot = payload.clone();
    for source in snapshot.get_mut("sources")?.as_array_mut()? {
        expand(source)?;
    }
    android_manifest_output::project(&snapshot)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn references_are_unique_ordered_and_local() {
        let row = |listed: Value| json!({"exists":true,"actual":["a","c"],"listed":listed});
        let mut valid = row(json!([0, "b", 1]));
        expand(&mut valid).unwrap();
        assert_eq!(valid["listed"], json!(["a", "b", "c"]));
        for invalid in [
            json!([2]),
            json!([true]),
            json!([1, 0]),
            json!([0, 0]),
            json!(["a"]),
        ] {
            assert!(expand(&mut row(invalid)).is_none());
        }
    }
}
