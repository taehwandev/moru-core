//! owner: review context projection from finalized finding states.
//! allowed imports: bounded JSON and in-memory indices.
//! Path groups are opaque row indices assigned by Python.
//! forbidden imports: source, paths, receipts, providers and resolution authority.
//! callers/tests: collect_packet_findings and Python/native context parity fixtures.
//! verification: counts, order, stale/reopened overlap and changed-path indices.
use std::collections::HashSet;

use serde_json::{json, Value};

pub(crate) fn project(request: &Value) -> Option<Value> {
    if request.as_object()?.len() != 1 {
        return None;
    }
    if request.get("summary_rows").is_some() {
        return summary(request);
    }
    let rows = request["rows"].as_array()?;
    if rows.len() > 50 {
        return None;
    }
    project_rows(rows)
}

fn summary(request: &Value) -> Option<Value> {
    let items = request.get("summary_rows")?.as_array()?;
    if items.len() > 50 {
        return None;
    }
    let mut rows = Vec::with_capacity(items.len());
    for item in items {
        let [state, status, group, touched] = item.as_array()?.as_slice() else {
            return None;
        };
        let changed = matches!(status.as_str()?, "changed" | "missing_source");
        let include = (touched.as_bool()? || changed) && state.as_str()? != "resolved";
        let path = if include { group.clone() } else { Value::Null };
        rows.push(json!([state, changed, path]));
    }
    project_rows(&rows)
}

fn project_rows(rows: &[Value]) -> Option<Value> {
    let mut counts = [0; 4];
    let (mut unresolved, mut reopened, mut stale, mut paths) =
        (Vec::new(), Vec::new(), Vec::new(), Vec::new());
    let mut seen_paths = HashSet::new();
    for (index, row) in rows.iter().enumerate() {
        let [state, changed, path_group] = row.as_array()?.as_slice() else {
            return None;
        };
        let state = match state.as_str()? {
            "open" => 0,
            "reopened" => 1,
            "stale" => 2,
            "resolved" => 3,
            _ => return None,
        };
        let changed = changed.as_bool()?;
        let path_group = if path_group.is_null() {
            None
        } else {
            let group = usize::try_from(path_group.as_u64()?).ok()?;
            if group > index || state == 3 {
                return None;
            }
            Some(group)
        };
        counts[state] += 1;
        if state == 3 {
            continue;
        }
        unresolved.push(index);
        if state == 1 {
            reopened.push(index);
        }
        if changed || state == 2 {
            stale.push(index);
        }
        if path_group.is_some_and(|group| seen_paths.insert(group)) {
            paths.push(index);
        }
    }
    Some(json!({
        "counts": counts,
        "unresolved_ids": unresolved,
        "reopened_ids": reopened,
        "stale_ids": stale,
        "changed_paths": paths,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn projects_overlap_and_deduplicates_paths_in_input_order() {
        assert_eq!(
            project(&json!({"rows": [
                ["open", false, 0], ["reopened", true, 0],
                ["resolved", true, null], ["stale", false, 3]
            ]})),
            Some(json!({
                "counts": [1, 1, 1, 1], "unresolved_ids": [0, 1, 3],
                "reopened_ids": [1], "stale_ids": [1, 3], "changed_paths": [0, 3]
            }))
        );
    }

    #[test]
    fn summary_retains_first_unresolved_changed_path_and_stale_overlap() {
        let reply = project(&json!({"summary_rows": [
            ["resolved", "changed", 0, true],
            ["reopened", "missing_source", 0, false],
            ["open", "current", 0, true],
            ["stale", "current", null, false]
        ]}))
        .unwrap();
        assert_eq!(reply["changed_paths"], json!([1]));
        assert_eq!(reply["stale_ids"], json!([1, 3]));
        assert!(project(&json!({"summary_rows": vec![Value::Null;51]})).is_none());
    }

    #[test]
    fn rejects_invalid_or_oversized_rows() {
        for row in [
            json!(["failed", false, null]),
            json!(["open", 0, null]),
            json!(["open", false, false]),
            json!(["open", false, 1]),
            json!(["resolved", true, 0]),
            json!(["open", false]),
        ] {
            assert!(project(&json!({"rows": [row]})).is_none());
        }
        assert!(project(&json!({"rows": vec![json!(["open", false, null]); 51]})).is_none());
        assert!(project(&json!({"rows": [], "receipt": null})).is_none());
    }
}
