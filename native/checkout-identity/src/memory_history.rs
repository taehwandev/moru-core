//! owner: MemoryHistory; allowed imports: serde_json, std::collections, MemoryTerms;
//! forbidden imports: filesystem, processes, stores, writes, providers, clock, authority;
//! callers/tests: MemoryProcess history dispatch and memory_history_tests;
//! verification: Python _history traversal, duplicate-order, cycle, cap, and schema parity.
use crate::memory_terms::MemoryTerms;
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

const MAX_HISTORY_ITEMS: usize = 20;

struct Row<'a> {
    index: usize,
    following: Option<usize>,
    visited: bool,
    replaces: &'a str,
    replaced_by: &'a str,
}

pub(crate) struct MemoryHistory;

impl MemoryHistory {
    pub(crate) fn evaluate(payload: &Value) -> Option<Value> {
        let object = payload.as_object()?;
        let fields = match object.get("fields") {
            Some(value) => Some(Self::field_names(value)?),
            None => None,
        };
        let sparse = object.contains_key("sparse");
        let shared = object.contains_key("key_refs");
        if object.len()
            != 3 + usize::from(fields.is_some()) + usize::from(sparse) + usize::from(shared)
            || (shared && (!sparse || fields.is_none() || !object.get("key_refs")?.as_bool()?))
            || (sparse && !object.get("sparse")?.as_bool()?)
            || object.get("unicode")?.as_str()? != MemoryTerms::version()
        {
            return None;
        }
        let record_id = object.get("record_id")?.as_str()?;
        let records = object.get("records")?.as_array()?;
        let indices = Self::chain(records, record_id, sparse)?;
        let schema = |index: usize| {
            let names = records.get(index)?.get("keys")?;
            if names.is_array() {
                return Some(index);
            }
            let first = usize::try_from(names.as_u64()?).ok()?;
            (shared && first < index && records[first]["keys"].is_array()).then_some(first)
        };
        // A selected row can reference an unselected or superseded row.
        // Plan only the distinct schemas needed by the bounded chain.
        let mut projection = HashMap::new();
        if fields.is_some() {
            for &index in &indices {
                projection.entry(schema(index)?).or_insert_with(Vec::new);
            }
        }
        let mut keys = HashSet::new();
        for (index, item) in records.iter().enumerate() {
            let row = item.as_object()?;
            // Only explicitly sparse packets inherit store_items link defaults.
            let links = if sparse {
                usize::from(row.contains_key("replaces"))
                    + usize::from(row.contains_key("replaced_by"))
            } else {
                row.get("replaces")?;
                row.get("replaced_by")?;
                2
            };
            if row.len() != 1 + links + usize::from(fields.is_some()) {
                return None;
            }
            if let Some(fields) = &fields {
                if schema(index)? != index {
                    continue;
                }
                let names = row.get("keys")?.as_array()?;
                // Reuse the validation set without keeping an unusually wide
                // schema alive across many narrow rows.
                if keys.capacity() > names.len().saturating_mul(4) {
                    keys = HashSet::with_capacity(names.len());
                } else {
                    keys.clear();
                }
                for name in names {
                    if !keys.insert(name.as_str()?) {
                        return None;
                    }
                }
                if let Some(positions) = projection.get_mut(&index) {
                    for (position, key) in fields.iter().enumerate() {
                        if keys.contains(*key) {
                            positions.push(position);
                        }
                    }
                }
            }
        }
        let mut result = json!({"indices":indices});
        if fields.is_some() {
            let mut rows = Vec::with_capacity(indices.len());
            for index in indices {
                rows.push(json!(projection.get(&schema(index)?)?));
            }
            result["fields"] = Value::Array(rows);
        }
        Some(result)
    }

    pub(crate) fn store_items(mut payload: Value) -> Option<Value> {
        let checked = match payload.get("require_record") {
            Some(Value::Bool(true)) => true,
            None => false,
            _ => return None,
        };
        if payload.as_object()?.len() != 4 + usize::from(checked)
            || payload.get("unicode")?.as_str()? != MemoryTerms::version()
        {
            return None;
        }
        let mut source = payload.get_mut("records")?.take();
        let records = source.as_array_mut()?;
        let fields = Self::field_names(payload.get("fields")?)?;
        let member = payload.get("record_id")?.as_str()?;
        let (indices, offset) = Self::trace(records, member, false, checked)?;
        // Resolve both directions before moving any links. Each position
        // occurs once even in a cycle, and field_names rejects repeated keys.
        let mut items = Vec::with_capacity(indices.len());
        for index in indices {
            let mut item = serde_json::Map::new();
            for key in &fields {
                if let Some(value) = records[index].get_mut(*key) {
                    item.insert((*key).to_owned(), value.take());
                }
            }
            items.push(Value::Object(item));
        }
        let mut packet = json!({});
        packet["items"] = Value::Array(items);
        // The named file was validated before the scan. Only attest an
        // omitted member if the reverse walk would reach it beyond the cap.
        if let Some(offset) = offset.filter(|&n| n >= MAX_HISTORY_ITEMS) {
            packet["member"] = json!({"id":member, "offset":offset});
        }
        Some(packet)
    }

    fn chain(records: &[Value], record_id: &str, sparse: bool) -> Option<Vec<usize>> {
        Self::trace(records, record_id, sparse, false).map(|(indices, _)| indices)
    }

    fn trace(
        records: &[Value],
        record_id: &str,
        sparse: bool,
        checked: bool,
    ) -> Option<(Vec<usize>, Option<usize>)> {
        let mut ordered: Vec<Row<'_>> = Vec::with_capacity(records.len());
        let mut by_id: HashMap<&str, usize> = HashMap::new();
        for (index, item) in records.iter().enumerate() {
            let id = item.get("id")?.as_str()?;
            let entry = Row {
                index,
                following: None,
                visited: false,
                replaces: Self::link(&item["replaces"])?,
                replaced_by: match &item["replaced_by"] {
                    // A false forward link permits reverse lookup like Python's or.
                    Value::Bool(false) if sparse => "",
                    value => Self::link(value)?,
                },
            };
            if let Some(&slot) = by_id.get(id) {
                ordered[slot] = entry;
            } else {
                by_id.insert(id, ordered.len());
                ordered.push(entry);
            }
        }
        let mut newest = *by_id.get(record_id)?;
        let mut offset = checked.then_some(0usize);
        // Preserve first insertion order with the last value for each id.
        // Later claimants win, and only existing targets can be visited.
        for slot in 0..ordered.len() {
            let target = ordered[slot].replaces;
            if !target.is_empty() {
                if let Some(&prior) = by_id.get(target) {
                    ordered[prior].following = Some(slot);
                }
            }
        }
        loop {
            let row = &mut ordered[newest];
            row.visited = true;
            let later = if row.replaced_by.is_empty() {
                row.following
            } else {
                by_id.get(row.replaced_by).copied()
            };
            let Some(next) = later else {
                break;
            };
            if ordered[next].visited {
                offset = None;
                break;
            }
            // Explicit forward links can be disconnected. Count only
            // reciprocal edges, without walking or returning an unbounded tail.
            if let Some(distance) = offset {
                offset =
                    (by_id.get(ordered[next].replaces) == Some(&newest)).then_some(distance + 1);
            }
            newest = next;
        }
        // The reverse pass has an independent, twenty-item cycle bound.
        let mut indices = Vec::with_capacity(MAX_HISTORY_ITEMS.min(ordered.len()));
        let mut current = Some(newest);
        while let Some(slot) = current {
            let row = &ordered[slot];
            if indices.len() >= MAX_HISTORY_ITEMS || indices.contains(&row.index) {
                break;
            }
            indices.push(row.index);
            current = by_id.get(row.replaces).copied();
        }
        Some((indices, offset))
    }

    fn field_names(value: &Value) -> Option<Vec<&str>> {
        let fields = value
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?;
        (fields.iter().collect::<HashSet<_>>().len() == fields.len()).then_some(fields)
    }

    fn link(value: &Value) -> Option<&str> {
        match value {
            Value::Null => Some(""),
            Value::String(text) => Some(text.as_str()),
            _ => None,
        }
    }
}

#[cfg(test)]
#[path = "memory_history_tests.rs"]
mod tests;
