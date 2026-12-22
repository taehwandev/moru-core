//! owner: offline pointer occlusion detection; allowed imports: typed JSON;
//! forbidden imports: browser, provider, filesystem/network I/O and user-facing repr;
//! callers/tests: floor_results and settle_input_items through invisible_blockers;
//! verification: six ordered probe groups, default reaches and fail-closed booleans.

use serde_json::{json, Value};

pub(super) fn project(input: &super::Row) -> Option<Value> {
    if let Some(report) = input.get("report") {
        return report_prefix(report.as_array()?);
    }
    indices(input.get("groups")?.as_array()?)
}

fn report_prefix(groups: &[Value]) -> Option<Value> {
    if groups.len() != 6 {
        return None;
    }
    let mut remaining = 16_384usize;
    let mut count = 0;
    let mut minimum = 0;
    let mut prefix = Vec::new();
    for (group, masks) in groups.iter().enumerate() {
        let masks = masks.as_str()?;
        remaining = remaining.checked_sub(masks.len())?;
        if !masks.bytes().all(|b| matches!(b, b'0'..=b'3')) {
            return None;
        }
        let viewport = if group < 3 { "desktop" } else { "mobile" };
        let name = ["primary", "canvasInitial", "canvasRunning"][group % 3];
        let target = if name == "primary" {
            "the main action"
        } else {
            "the scene"
        };
        let line =
            format!("{viewport} {name}: input at (\0,\0) for {target} lands on invisible <\0> \0");
        for (index, _) in masks.match_indices('2') {
            count += 1;
            if minimum < 400 {
                // Fixed ASCII plus separators alone must cover the verdict.
                // The four local values can only increase its character count.
                minimum += line.len() - 4 + if prefix.is_empty() { 0 } else { 2 };
                prefix.push(json!([group, index, line]));
            }
        }
    }
    Some(json!({"count":count,"prefix":prefix}))
}

fn indices(groups: &[Value]) -> Option<Value> {
    if groups.len() != 6 {
        return None;
    }
    let mut matches = Vec::new();
    let compact = groups.first()?.is_string();
    let mut remaining = 16_384usize;
    for group in groups {
        if compact {
            // Low bit is reachability (true by default), high bit is invisibility.
            let masks = group.as_str()?;
            remaining = remaining.checked_sub(masks.len())?;
            if !masks.bytes().all(|b| matches!(b, b'0'..=b'3')) {
                return None;
            }
            matches.push(masks.match_indices('2').map(|(i, _)| i).collect::<Vec<_>>());
            continue;
        }
        let mut found = Vec::new();
        for (index, point) in group.as_array()?.iter().enumerate() {
            let row = point.as_object()?;
            if row
                .keys()
                .any(|key| !matches!(key.as_str(), "reaches" | "invisible"))
            {
                return None;
            }
            let reaches = truth(row.get("reaches").unwrap_or(&Value::Bool(true)))?;
            let invisible = truth(row.get("invisible").unwrap_or(&Value::Null))?;
            if !reaches && invisible {
                found.push(index);
            }
        }
        matches.push(found);
    }
    Some(json!({"indices": matches}))
}

fn truth(value: &Value) -> Option<bool> {
    match value {
        Value::Null => Some(false),
        Value::Bool(value) => Some(*value),
        _ => None,
    }
}

#[test]
fn report_counts_every_hit_but_retains_only_the_visible_prefix() {
    let mut input = json!(["21", "", "2", "", "2".repeat(16381), ""]);
    let result = report_prefix(input.as_array().unwrap()).unwrap();
    assert_eq!(result["count"], 16383);
    assert_eq!(result["prefix"].as_array().unwrap().len(), 6);
    assert_eq!(
        result["prefix"][5],
        json!([
            4,
            3,
            "mobile canvasInitial: input at (\0,\0) for the scene lands on invisible <\0> \0"
        ])
    );
    for last in [json!("2"), json!([]), json!("4")] {
        input[5] = last;
        assert!(report_prefix(input.as_array().unwrap()).is_none());
    }
}

#[test]
fn compact_probe_groups_reject_mixed_shapes_and_unknown_bits() {
    let mut groups = json!(["01232", "", "2", "", "", "02"]);
    assert_eq!(
        indices(groups.as_array().unwrap()),
        Some(json!({"indices":[[2,4],[],[0],[],[],[1]]}))
    );
    for bad in [json!("4"), json!("٢"), json!([]), json!("1".repeat(16384))] {
        groups[1] = bad;
        assert_eq!(indices(groups.as_array().unwrap()), None);
    }
}

#[test]
fn sparse_points_distinguish_missing_reach_from_null() {
    let groups = json!([[{}, {"invisible":true}, {"reaches":null,"invisible":true},
        {"reaches":false}],[],[],[],[],[{"reaches":false,"invisible":true}]]);
    assert_eq!(
        indices(groups.as_array().unwrap()),
        Some(json!({"indices":[[2],[],[],[],[],[0]]}))
    );
    for invalid in [
        json!({"extra":false}),
        json!({"invisible":1}),
        json!({"reaches":"false"}),
    ] {
        let bad = json!([[invalid], [], [], [], [], []]);
        assert!(indices(bad.as_array().unwrap()).is_none());
    }
}
