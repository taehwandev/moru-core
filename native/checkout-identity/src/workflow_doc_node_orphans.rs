//! owner: orphan guidance nodes against resolved inbound references.
//! allowed imports: bounded JSON, sibling cycle validation and in-memory document identities.
//! forbidden imports: path resolution, filesystem, Git, network.
//! callers/tests: workflow_doc_node_rules.py and node graph validation tests.
//! verification: stable node order, exact identities, and missing reachability.
use serde_json::{json, Value};
use std::collections::HashSet;

pub(crate) fn validate(input: &Value) -> Option<Value> {
    let nodes = input.get("nodes")?.as_array()?;
    let referenced = input.get("referenced")?.as_array()?;
    if nodes.len() > 1024 || referenced.len() > 2048 {
        return None;
    }
    let reached = referenced
        .iter()
        .map(Value::as_str)
        .collect::<Option<HashSet<_>>>()?;
    let mut orphans = Vec::new();
    for (index, node) in nodes.iter().enumerate() {
        if !reached.contains(node.as_str()?) {
            orphans.push(index);
        }
    }
    if input.as_object()?.len() == 2 {
        return Some(json!({"orphans": orphans}));
    }
    let contracts = input.get("contracts")?.as_array()?;
    let limit = input.get("line_limit")?.as_u64()?;
    let edges = input.get("edges");
    if contracts.len() != nodes.len() || input.as_object()?.len() != 4 + (edges.is_some() as usize)
    {
        return None;
    }
    let mut masks = Vec::with_capacity(nodes.len());
    for row in contracts {
        let mask = u8::from(!row["use_when"].as_bool()?)
            | (u8::from(!row["skip_when"].as_bool()?) << 1)
            | (u8::from(row["body_lines"].as_u64()? > limit) << 2)
            | (u8::from(!row["verification"].as_bool()?) << 3);
        masks.push(mask);
    }
    let mut result = json!({"orphans":orphans, "masks":masks});
    if let Some(edges) = edges {
        if let Some(mut cycles) = super::doc_node_cycles::validate(&json!({"edges":edges})) {
            result["cycles"] = cycles["cycles"].take();
            if let Some(order) = cycles.get_mut("postorder") {
                result["postorder"] = order.take();
            }
        }
    }
    Some(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn contract_limit_and_cycles_share_one_batch() {
        let input = json!({"nodes":["a","b","c"],"referenced":["b","a"],"line_limit":120,
            "contracts":[
                {"use_when":true,"skip_when":true,"verification":true,"body_lines":120},
                {"use_when":true,"skip_when":false,"verification":true,"body_lines":121},
                {"use_when":false,"skip_when":true,"verification":false,"body_lines":121}
            ],"edges":{"a":["b"],"b":["a"]}});
        assert_eq!(
            validate(&input),
            Some(json!({"orphans":[2],"masks":[0,6,13],"cycles":[["a","b"]]}))
        );
    }
}
