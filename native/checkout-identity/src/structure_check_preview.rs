//! owner: standalone structural preview field and count validation.
//! allowed imports: serde_json and the shared structure report renderer.
//! forbidden imports: Git, source reads, review approval and lifecycle writes.
//! callers/tests: completion_process, agent-structure-check, test_agent_structure_check_policy_native.
//! verification: focused CLI parity tests and rustfmt --check --edition 2021.

use super::structure_report::StructureReport;
use serde_json::Value;

pub(super) fn project(input: &Value) -> Option<Value> {
    if input.as_object()?.len() != 3 || input.get("mode")?.as_str()? != "cli" {
        return None;
    }
    let fields = input.get("fields")?.as_object()?;
    let paths = fields.get("checked_paths")?.as_array()?;
    if fields.len() != 5 || input.get("checked_path_count")?.as_u64()? != paths.len() as u64 {
        return None;
    }
    for key in ["checked_paths", "failures", "warnings"] {
        if !fields.get(key)?.as_array()?.iter().all(Value::is_string) {
            return None;
        }
    }
    for key in ["boundary_note_requirements", "net_deletions"] {
        if !fields.get(key)?.as_array()?.iter().all(Value::is_object) {
            return None;
        }
    }
    StructureReport::render(input)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn only_failures_block_a_consistent_preview() {
        let mut input = json!({"mode":"cli", "checked_path_count":1, "fields":{
            "checked_paths":["src/a.py"], "warnings":["large"], "failures":[],
            "boundary_note_requirements":[], "net_deletions":[]
        }});
        assert_eq!(project(&input).unwrap()["exit_code"], 0);
        input["fields"]["failures"] = json!(["blocked"]);
        assert_eq!(project(&input).unwrap()["exit_code"], 1);
        input["checked_path_count"] = json!(0);
        assert_eq!(project(&input), None);
        input["checked_path_count"] = json!(1);
        input["fields"]["approval"] = json!(true);
        assert_eq!(project(&input), None);
    }
}
