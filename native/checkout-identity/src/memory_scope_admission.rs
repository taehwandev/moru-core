//! owner: project memory role/domain admission; allowed imports: serde_json;
//! forbidden imports: filesystem, environment, processes;
//! callers/tests: agent_project_memory.py, test_agent_project_memory_policy_native.py;
//! verification: rustfmt and focused project memory tests.
use serde_json::{json, Value};

fn slug(name: &str) -> bool {
    (1..=18).contains(&name.len())
        && name.as_bytes()[0].is_ascii_lowercase()
        && name
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
}

pub(super) fn evaluate(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 6 {
        return None;
    }
    let role = payload.get("role")?.as_str()?;
    let domain = payload.get("domain")?.as_str()?;
    let conflict = payload.get("conflict")?.as_bool()?;
    let capture = payload.get("capture")?.as_bool()?;
    let path = payload.get("has_path")?.as_bool()?;
    let source = payload.get("has_source")?.as_bool()?;
    let error = if conflict {
        "conflict"
    } else if !slug(role) || !slug(domain) {
        "slug"
    } else if capture && !(path && source) {
        "source"
    } else {
        return Some(json!({"scope":format!("rd_{role}_{domain}"),"error":null}));
    };
    Some(json!({"scope":null,"error":error}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn conflict_precedes_slug_and_evidence() {
        let mut row = json!({"role":"A","domain":"a-2","conflict":true,
            "capture":true,"has_path":true,"has_source":false});
        assert_eq!(evaluate(&row).unwrap()["error"], "conflict");
        row["conflict"] = json!(false);
        assert_eq!(evaluate(&row).unwrap()["error"], "slug");
        row["role"] = json!("dev");
        assert_eq!(evaluate(&row).unwrap()["error"], "source");
        row["capture"] = json!(false);
        assert_eq!(evaluate(&row).unwrap()["scope"], "rd_dev_a-2");
    }
}
