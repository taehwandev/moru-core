//! owner: admitted review excerpt grouping; allowed imports: serde, serde_json and std;
//! forbidden imports: source, paths, secrets and verification policy;
//! callers/tests: local review packet and contract grouping fixtures;
//! verification: stable groups containing each admitted row exactly once.

use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

#[derive(Clone, Copy, Deserialize, Eq, Hash, PartialEq)]
#[serde(rename_all = "snake_case")]
enum Role {
    CallContract,
    ConstantDeclaration,
}

#[derive(Clone, Copy, Deserialize, Eq, Hash, PartialEq)]
struct Excerpt(u16, u32, u32, Role);

fn group_indices(rows: impl ExactSizeIterator<Item = Option<Excerpt>>) -> Option<Vec<Vec<usize>>> {
    if rows.len() > 512 {
        return None;
    }
    let mut groups: Vec<Vec<usize>> = Vec::new();
    let mut indices = HashMap::new();
    for (index, key) in rows.enumerate() {
        let key = key?;
        if usize::from(key.0) > index || key.1 == 0 || key.2 < key.1 {
            return None;
        }
        let group = *indices.entry(key).or_insert_with(|| {
            groups.push(Vec::new());
            groups.len() - 1
        });
        groups[group].push(index);
    }
    Some(groups)
}

pub(super) struct ContractGroups;

impl ContractGroups {
    pub(super) fn project(request: &Value) -> Option<Value> {
        if request.as_object()?.len() != 1 {
            return None;
        }
        let rows = request.get("rows")?.as_array()?;
        if rows.is_empty() {
            return None;
        }
        let groups = group_indices(
            rows.iter()
                .map(|row| serde_json::from_value(row.clone()).ok()),
        )?;
        Some(json!({"groups": groups}))
    }

    // Assembly already receives admitted, redacted excerpts. Keep the first rendering
    // and the first occurrence of each symbol within that span, before budgeting.
    pub(super) fn assemble(rows: &[Value]) -> Option<Vec<Value>> {
        let mut paths = HashMap::new();
        let groups = group_indices(rows.iter().enumerate().map(|(i, row)| {
            let path = row.get("path")?.as_str()?;
            if row.get("symbol")?.as_str()?.is_empty() || row.get("symbols").is_some() {
                return None;
            }
            Some(Excerpt(
                *paths.entry(path).or_insert(u16::try_from(i).ok()?),
                u32::try_from(row.get("start_line")?.as_u64()?).ok()?,
                u32::try_from(row.get("end_line")?.as_u64()?).ok()?,
                serde_json::from_value(row.get("role")?.clone()).ok()?,
            ))
        }))?;
        let mut result = Vec::with_capacity(groups.len());
        for group in groups {
            let mut body = rows[group[0]].clone();
            let mut seen = HashSet::new();
            let mut symbols = Vec::new();
            for i in group {
                let symbol = rows[i]["symbol"].as_str()?;
                if seen.insert(symbol) {
                    symbols.push(symbol);
                }
            }
            body["symbols"] = json!(symbols);
            let omission = json!({"kind": "contract", "path": body["path"],
            "reason": "exceeds_max_bytes", "symbol": body["symbol"]});
            result.push(json!(["contracts", body, omission]));
        }
        Some(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn assembles_ordered_unique_symbols_and_preserves_first_omission_identity() {
        let row = |path: &str, symbol: &str| {
            json!({"path":path, "symbol":symbol, "start_line":2,
            "end_line":3, "role":"constant_declaration", "lines":["a,b=1,2"]})
        };
        let a = row("a.py", "a");
        let b = row("a.py", "b");
        let other = row("b.py", "a");
        let result = ContractGroups::assemble(&[b.clone(), other, a.clone(), b.clone()]).unwrap();
        assert_eq!(result.len(), 2);
        assert_eq!(result[0][1]["symbols"], json!(["b", "a"]));
        assert_eq!(result[0][1]["lines"], b["lines"]);
        assert_eq!(
            result[0][2],
            json!({"kind":"contract", "path":"a.py",
            "symbol":"b", "reason":"exceeds_max_bytes"})
        );
        assert_eq!(result[1][1]["symbols"], json!(["a"]));
        assert!(ContractGroups::assemble(&vec![a; 513]).is_none());
        assert!(ContractGroups::assemble(&[result[0][1].clone()]).is_none());
        assert!(ContractGroups::assemble(&[row("a.py", "")]).is_none());
    }

    #[test]
    fn groups_interleaved_spans_by_first_occurrence_and_distinguishes_roles() {
        assert_eq!(
            ContractGroups::project(&json!({"rows": [
                [0, 2, 3, "call_contract"],
                [1, 2, 3, "call_contract"],
                [0, 2, 3, "constant_declaration"],
                [0, 2, 3, "call_contract"],
            ]})),
            Some(json!({"groups": [[0, 3], [1], [2]]}))
        );
    }

    #[test]
    fn declines_invalid_spans_and_types() {
        for row in [
            json!([0, 3, 2, "call_contract"]),
            json!([false, 2, 3, "call_contract"]),
            json!([0, 2, 3, "other"]),
        ] {
            assert!(ContractGroups::project(&json!({"rows": [row]})).is_none());
        }
    }
}
