//! owner: status adapter catalog projection; allowed imports: serde_json, os_status_cli_policy;
//! forbidden imports: filesystem, network, subprocesses;
//! callers/tests: agent_os_api.py, test_agent_os_status_phase2_native.py;
//! verification: rustfmt and offline status API tests.

use super::os_status_cli_policy::OsStatusCliPolicy;
use serde_json::{json, Value};

pub(super) fn project(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 1 {
        return None;
    }
    let runtimes = payload.get("runtimes")?.as_array()?;
    let mut catalog = Vec::with_capacity(runtimes.len());
    for runtime in runtimes {
        let request = json!({
            "kind": "build_adapter_contract",
            "runtime": runtime.as_str()?,
            "capabilities": {"read_only": true, "workspace_write": true, "isolated_write": true},
            "enforcement": "bridge-contract",
        });
        let mut reply = OsStatusCliPolicy::probe("os-status-cli-policy", &request)?;
        let mut contract = reply.get_mut("contract")?.take();
        contract["integration_status"] = json!("bridge-contract");
        catalog.push(contract);
    }
    Some(json!({"catalog": catalog}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_order_and_declines_malformed_rows() {
        let result = project(&json!({"runtimes":["z","a"]})).unwrap();
        assert_eq!(result["catalog"][0]["runtime"], "z");
        assert_eq!(
            result["catalog"][1]["integration_status"],
            "bridge-contract"
        );
        assert!(project(&json!({"runtimes":["z",null]})).is_none());
    }
}
