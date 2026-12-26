//! owner: fallback review packet section priority; allowed imports: serde_json;
//! forbidden imports: filesystem, Git, provider execution;
//! callers/tests: agent_review_packet_assembly.py, test_agent_review_packet_policy_native.py;
//! verification: rustfmt and focused packet assembly tests.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let diffs = payload.get("diffs")?.as_u64()?;
    let sources = payload.get("sources")?.as_u64()?;
    let flags = payload.get("resolved")?.as_array()?;
    let total = diffs
        .checked_add(sources)?
        .checked_add(flags.len() as u64)?;
    if payload.as_object()?.len() != 3 || total > 4096 {
        return None;
    }
    // Input slots are diffs, findings, then context/contract/definition sections.
    let mut order: Vec<u64> = (0..diffs).collect();
    let mut deferred = Vec::new();
    for (index, flag) in flags.iter().enumerate() {
        let slot = diffs + index as u64;
        if flag.as_bool()? {
            deferred.push(slot);
        } else {
            order.push(slot);
        }
    }
    order.extend(total - sources..total);
    order.extend(deferred);
    Some(json!({"order": order, "keep": total.min(128)}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resolved_findings_follow_sources_in_original_order() {
        let mut input = json!({"diffs":1,"sources":1,"resolved":[true,false,true]});
        assert_eq!(plan(&input), Some(json!({"order":[0,2,4,1,3],"keep":5})));
        input["resolved"][0] = json!(1);
        assert!(plan(&input).is_none());
    }
}
