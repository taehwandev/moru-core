//! owner: guidance-node dependency cycle detection with reference traversal order.
//! allowed imports: bounded JSON and in-memory graph data.
//! forbidden imports: filesystem, Git, network.
//! callers/tests: workflow_doc_node_rules and guidance node validation tests.
//! verification: sorted roots, stable edge order, cycle rotation and deduplication.
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap, HashSet};

pub(crate) fn validate(input: &Value) -> Option<Value> {
    let rows = input.get("edges")?.as_object()?;
    if input.as_object()?.len() != 1 || rows.len() > 256 {
        return None;
    }
    let mut edges = BTreeMap::new();
    let mut edge_count = 0;
    for (source, targets) in rows {
        let targets = targets.as_array()?;
        edge_count += targets.len();
        if edge_count > 4096 {
            return None;
        }
        edges.insert(
            source.as_str(),
            targets
                .iter()
                .map(Value::as_str)
                .collect::<Option<Vec<_>>>()?,
        );
    }
    let mut walk = Walk::default();
    for node in edges.keys().copied() {
        if !walk.state.contains_key(node) {
            walk.visit(node, &edges);
        }
    }
    if walk.cycles.is_empty() {
        return Some(json!({"cycles": [], "postorder": walk.postorder}));
    }
    Some(json!({"cycles": walk.cycles}))
}

#[derive(Default)]
struct Walk<'a> {
    state: HashMap<&'a str, bool>,
    stack: Vec<&'a str>,
    reported: HashSet<Vec<&'a str>>,
    cycles: Vec<Vec<&'a str>>,
    postorder: Vec<&'a str>,
}

impl<'a> Walk<'a> {
    fn visit(&mut self, node: &'a str, edges: &BTreeMap<&'a str, Vec<&'a str>>) {
        self.state.insert(node, true);
        self.stack.push(node);
        if let Some(targets) = edges.get(node) {
            for &target in targets {
                match self.state.get(target).copied() {
                    Some(true) => self.record(target),
                    Some(false) => {}
                    None => self.visit(target, edges),
                }
            }
        }
        if edges.contains_key(node) {
            self.postorder.push(node);
        }
        self.stack.pop();
        self.state.insert(node, false);
    }

    fn record(&mut self, target: &str) {
        let Some(start) = self.stack.iter().position(|node| *node == target) else {
            return;
        };
        let mut cycle = self.stack[start..].to_vec();
        let mut key = cycle.clone();
        key.sort_unstable();
        let smallest = key[0];
        if self.reported.insert(key) {
            if let Some(first) = cycle.iter().position(|node| *node == smallest) {
                cycle.rotate_left(first);
            }
            self.cycles.push(cycle);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sources_follow_dependencies_once_and_exclude_leaf_only_targets() {
        let graph = json!({"edges":{"a":["b","b","leaf"],"b":["c"],"c":[]}});
        assert_eq!(
            validate(&graph),
            Some(json!({"cycles":[],"postorder":["c","b","a"]}))
        );
        assert_eq!(
            validate(&json!({"edges":{"a":["a"]}})),
            Some(json!({"cycles":[["a"]]}))
        );
    }
}
