// owner: finish status output projection; allowed imports: serde_json;
// forbidden imports: filesystem, process, environment, network;
// callers/tests: completion_process.rs, test_agent_finish_status_policy_native.py;
// verification: python3 -m unittest discover -s tests -p 'test_agent_finish_status*.py'

use serde_json::{json, Value};

pub(super) struct FinishStatusProjection;

impl FinishStatusProjection {
    pub(super) fn project(payload: &Value) -> Option<Value> {
        let run_id = payload.get("run_id")?.as_str()?;
        let evidence = payload.get("classified")?;
        let verified = evidence.get("finish_verified")?.as_bool()?;
        let status = evidence.get("finish_status")?.as_str()?;
        let gates = evidence.get("remaining_gates")?.as_array()?;
        let path = evidence.get("evidence_path")?.as_str()?;
        let overall = evidence.get("vibeguard_overall")?;
        let finish = payload.get("timestamp")?;
        let registry = payload.get("updated_at")?;
        if payload.as_object()?.len() != 4
            || evidence.as_object()?.len() != 7
            || !gates.iter().all(Value::is_string)
            || ![overall, finish, registry]
                .iter()
                .all(|v| v.is_null() || v.is_string())
            || (verified
                && (status != "completed" || !gates.is_empty() || !path.ends_with("/finish.json")))
        {
            return None;
        }
        let recorded = match evidence.get("recorded_at_source")?.as_str()? {
            "finish" if !finish.as_str()?.is_empty() => finish,
            "registry" if evidence.get("matched_registry_index")?.is_u64() => registry,
            "none" => &Value::Null,
            _ => return None,
        };
        Some(json!({
            "run_id":run_id, "finish_verified":verified, "finish_status":status,
            "vibeguard_overall":overall, "remaining_gates":gates,
            "recorded_at":recorded, "evidence_path":path
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn registry_timestamp_does_not_verify_completed_registry() {
        let mut input = json!({"run_id":"abcd1234","timestamp":"stale","updated_at":"new",
            "classified":{"finish_verified":false,"finish_status":"completed","remaining_gates":[],
            "vibeguard_overall":null,"matched_registry_index":0,"recorded_at_source":"registry",
            "evidence_path":"/repo/.moru/run-registry.json"}});
        let result = FinishStatusProjection::project(&input).unwrap();
        assert_eq!(result["recorded_at"], "new");
        assert_eq!(result["finish_verified"], false);
        input["classified"]["finish_verified"] = json!(true);
        assert!(FinishStatusProjection::project(&input).is_none());
    }
}
