// owner: HQ archive sub-request grouping; allowed imports: std, serde_json;
// forbidden imports: filesystem, environment, subprocess, archive mutation;
// callers/tests: completion_process.rs, test_agent_hq_archive_policy_native.py;
// verification: python3 -m unittest discover -s tests -p 'test_agent_hq_archive*.py'

use serde_json::{json, Value};
use std::collections::{BTreeMap, HashSet};

pub(super) struct SubrequestGroups;

impl SubrequestGroups {
    pub(super) fn plan(payload: &Value) -> Option<Value> {
        let names = payload.get("names")?.as_array()?;
        if payload.as_object()?.len() != 3 || !(1..=4096).contains(&names.len()) {
            return None;
        }
        let keys = |field: &str| {
            let values = payload.get(field)?.as_array()?;
            if values.len() > names.len() {
                return None;
            }
            values
                .iter()
                .map(Value::as_str)
                .collect::<Option<HashSet<_>>>()
        };
        let eligible = keys("eligible")?;
        let shadowed = keys("shadowed")?;
        let mut groups: BTreeMap<&str, Vec<usize>> = BTreeMap::new();
        for (index, name) in names.iter().enumerate() {
            let name = name.as_str()?;
            if !name.starts_with("subreq-") || !name.ends_with(".json") || name.contains('/') {
                return None;
            }
            let (key, _) = name.split_once('.')?;
            if eligible.contains(key) && !shadowed.contains(key) {
                groups.entry(key).or_default().push(index);
            }
        }
        Some(json!({"groups": groups}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn groups_exact_keys_in_input_order() {
        let mut input = json!({
            "names":["subreq-1.detail.json","subreq-10.json","subreq-1.processed.json","subreq-100.json"],
            "eligible":["subreq-1","subreq-10"],"shadowed":["subreq-10"]
        });
        assert_eq!(
            SubrequestGroups::plan(&input),
            Some(json!({"groups":{"subreq-1":[0,2]}}))
        );
        input["names"][0] = json!("subreq-1/other.json");
        assert!(SubrequestGroups::plan(&input).is_none());
    }
}
