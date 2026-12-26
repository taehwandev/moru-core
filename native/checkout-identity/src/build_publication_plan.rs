//! owner: ordered runtime artifact pairs; allowed imports: serde_json;
//! forbidden imports: filesystem, process, environment;
//! callers/tests: completion_process, test_build_native_runtime_policy_native;
//! verification: mocked policy tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 4 {
        return None;
    }
    let path = |key: &str| {
        payload
            .get(key)?
            .as_str()
            .filter(|s| s.starts_with('/') && !s.contains('\0'))
    };
    Some(json!({"pairs": [
        [path("checkout_source")?, path("checkout_dest")?],
        [path("launcher_source")?, path("launcher_dest")?]
    ]}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn checkout_precedes_launcher() {
        let mut input = json!({"checkout_source":"/a","checkout_dest":"/b",
                               "launcher_source":"/c","launcher_dest":"/d"});
        assert_eq!(
            plan(&input),
            Some(json!({"pairs":[["/a","/b"],["/c","/d"]]}))
        );
        input["launcher_dest"] = json!("relative");
        assert_eq!(plan(&input), None);
    }
}
