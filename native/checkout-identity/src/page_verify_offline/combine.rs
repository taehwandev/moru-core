//! owner: screen and code verdict reconciliation; allowed imports: order and verdict rows;
//! forbidden imports: citation acquisition, browser, provider and filesystem access;
//! callers/tests: verify_judging.combine and the offline page-verifier caller fixtures;
//! verification: verdict precedence, reason order, character limits and exact fallback.

use super::{read_rows, verdict, Row};
use serde_json::{json, Value};
use std::cmp::Ordering;
use std::collections::HashMap;

// One recipe for both the full-text path and local-only evidence. Each field
// follows its prefix, with the citation closing bracket at the end.
fn recipe<'a>(visual: &'a str, code: &'a str) -> Option<(&'a str, [&'static str; 4])> {
    Some(match rank(visual)?.cmp(&rank(code)?) {
        Ordering::Greater => (visual, ["screens: ", "", "", ""]),
        Ordering::Less => (code, ["", "code: ", " [", "]"]),
        Ordering::Equal => (visual, ["screens: ", " | code: ", " [", "]"]),
    })
}

fn fragments<T: Default>(
    labels: [&'static str; 4],
    fields: [T; 3],
    literal: impl Fn(&'static str) -> T,
) -> [T; 7] {
    let [screen, code, evidence, end] = labels;
    let [a, b, c] = fields;
    let present = |label: &str, value| {
        if label.is_empty() {
            T::default()
        } else {
            value
        }
    };
    [
        literal(screen),
        present(screen, a),
        literal(code),
        present(code, b),
        literal(evidence),
        present(evidence, c),
        literal(end),
    ]
}

pub(super) fn merge(input: &Row) -> Option<Value> {
    match input.len() {
        1 => plans(input.get("shapes")?.as_array()?),
        2 => {
            let results = read_rows(input.get("results")?)?;
            let code = input.get("code")?.as_object()?;
            Some(json!({"rows": render(&results, code)?}))
        }
        _ => None,
    }
}

fn plans(shapes: &[Value]) -> Option<Value> {
    if !(1..=4096).contains(&shapes.len()) {
        return None;
    }
    let mut slots = HashMap::new();
    let mut groups: Vec<Value> = Vec::new();
    for (index, shape) in shapes.iter().enumerate() {
        let [visual, code, a, b, c] = shape.as_array()?.as_slice() else {
            return None;
        };
        let width = |n: &Value| n.as_u64().filter(|n| *n <= 600).map(|n| n as usize);
        let lengths = [width(a)?, width(b)?, width(c)?];
        let (visual, code) = (visual.as_str()?, code.as_str()?);
        let slot = *slots.entry((visual, code, lengths)).or_insert(groups.len());
        if slot == groups.len() {
            let (winner, labels) = recipe(visual, code)?;
            let mut left = 600;
            let take = fragments(labels, lengths, str::len).map(|size| {
                let used = size.min(left);
                left -= used;
                used
            });
            groups.push(json!({"verdict": winner, "take": take, "indices": []}));
        }
        groups[slot]["indices"].as_array_mut()?.push(json!(index));
    }
    Some(json!({"rows":groups}))
}

fn render(results: &[Row], code: &Row) -> Option<Vec<Row>> {
    results
        .iter()
        .map(|row| {
            let id = row.get("id")?.as_str()?;
            let Some(code_row) = code.get(id).filter(|value| !value.is_null()) else {
                return Some(row.clone());
            };
            let visual = row.get("verdict")?.as_str()?;
            let by_code = code_row.get("verdict")?.as_str()?;
            let visual_reason = row.get("reason")?.as_str()?;
            let code_reason = code_row.get("reason")?.as_str()?;
            let citation = code_row.get("evidence")?.as_str()?;
            let (status, labels) = recipe(visual, by_code)?;
            let parts = fragments(labels, [visual_reason, code_reason, citation], |s| s);
            let reason = parts
                .iter()
                .flat_map(|part| part.chars())
                .take(600)
                .collect();
            Some(verdict(row, status, reason))
        })
        .collect()
}

fn rank(status: &str) -> Option<u8> {
    match status {
        "unobserved" => Some(0),
        "pass" => Some(1),
        "fail" => Some(2),
        _ => None,
    }
}

#[test]
fn length_plans_share_only_equal_decisions_and_cut_inside_separators() {
    let shapes = json!([
        ["fail", "fail", 589, 1, 1],
        ["pass", "fail", 600, 591, 12],
        ["fail", "fail", 589, 1, 1],
        ["pass", "unobserved", 600, 10, 10]
    ]);
    assert_eq!(
        plans(shapes.as_array().unwrap()).unwrap(),
        json!({"rows":[
            {"indices":[0,2],"verdict":"fail","take":[9,589,2,0,0,0,0]},
            {"indices":[1],"verdict":"fail","take":[0,0,6,591,2,1,0]},
            {"indices":[3],"verdict":"pass","take":[9,591,0,0,0,0,0]}
        ]})
    );
    for bad in [
        json!(["pass", "pass", 601, 0, 0]),
        json!(["fail", "bad", 0, 0, 0]),
        json!(["pass", "pass", 0, false, 0]),
        json!(["pass", "pass", 0, 0]),
    ] {
        assert!(plans(&[shapes[0].clone(), bad]).is_none());
    }
    assert!(plans(&vec![shapes[0].clone(); 4097]).is_none());
}
