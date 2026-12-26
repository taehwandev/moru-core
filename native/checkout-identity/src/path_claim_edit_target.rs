//! owner: path claim edit hook target selection; allowed imports: std and serde_json;
//! forbidden imports: filesystem, process and environment;
//! callers/tests: completion_process and test_path_claims_policy_native;
//! verification: focused path claim tests and rustfmt.
use serde_json::{json, Value};

pub(super) fn select(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 3 {
        return None;
    }
    let tool = payload.get("tool")?.as_str()?;
    let file = payload.get("file")?.as_bool()?;
    let notebook = payload.get("notebook")?.as_bool()?;
    let field = match tool {
        "Edit" | "Write" | "MultiEdit" | "NotebookEdit" => match (file, notebook) {
            (true, _) => Some("file_path"),
            (false, true) => Some("notebook_path"),
            _ => None,
        },
        _ => None,
    };
    Some(json!({"field": field}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn file_wins_even_for_notebook_edits() {
        let mut data = json!({"tool":"NotebookEdit","file":true,"notebook":true});
        assert_eq!(select(&data), Some(json!({"field":"file_path"})));
        data["tool"] = json!("Read");
        assert_eq!(select(&data), Some(json!({"field":null})));
        data["file"] = json!(1);
        assert_eq!(select(&data), None);
    }
}
