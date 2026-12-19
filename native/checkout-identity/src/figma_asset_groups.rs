//! owner: group parsed asset rows in deterministic usage order; allowed imports: parent grouping helpers, Python JSON, std;
//! forbidden imports: filesystem, network; callers/tests: candidate and inventory probes, inventory fixtures;
//! verification: compare standalone and enriched inventory rows and empty grouping keys.
use super::{present, Group, PythonJson, Value};
use std::collections::HashMap;

pub(in super::super) fn inventory(rows: &[Value]) -> Option<String> {
    let mut groups = HashMap::new();
    for candidate in rows {
        candidate.as_object()?;
        let key = match present(candidate, "dedupKey").or_else(|| present(candidate, "id")) {
            Some(value) => value.as_str()?,
            None => "",
        };
        groups
            .entry(key)
            .or_insert_with(|| Group::new(candidate))
            .add(candidate)?;
    }
    let mut ordered: Vec<_> = groups.into_iter().collect();
    ordered.sort_by(|(ka, a), (kb, b)| b.ids.len().cmp(&a.ids.len()).then_with(|| ka.cmp(kb)));
    let inventory = Value::Array(
        ordered
            .into_iter()
            .map(|(key, group)| group.finish(key))
            .collect(),
    );
    PythonJson::render(&inventory, false, false)
}
