//! owner: guidance entrypoint contract selection for admitted references.
//! allowed imports: DocTranscript, serde_json, std paths.
//! forbidden imports: writes, route policy, providers, process control.
//! callers/tests: workflow_doc_resolution.py and test_workflow_doc_resolution_native.py.
//! verification: contract vectors, offline selection fixtures and Rust format check.

use crate::doc_transcript::DocTranscript;
use serde_json::{json, Value};
use std::path::Path;

const MAX_ROWS: usize = 4096;
const MAX_BYTES: u64 = 4 * 1024 * 1024;

pub(super) fn resolve(payload: &Value) -> Option<Value> {
    let root = Path::new(payload.get("root")?.as_str()?);
    let rows = payload.get("paths")?.as_array()?;
    if !root.is_absolute() || rows.is_empty() || rows.len() > MAX_ROWS {
        return None;
    }
    let mut paths = Vec::new();
    for row in rows {
        if row.is_null() {
            continue;
        }
        let path = row.as_str()?;
        if !path.ends_with("/SKILL.md") || path.split('/').any(|p| matches!(p, "" | "." | "..")) {
            return None;
        }
        paths.push(path);
    }
    let texts = DocTranscript::read_document_texts(root, &paths, MAX_BYTES)?;
    let mut actions = Vec::with_capacity(rows.len());
    for row in rows {
        // A null row represents a known pointer. Never open it to look for a
        // core contract, since the pointer replacement has priority.
        let action = match row.as_str() {
            None => "reference",
            Some(path) if core_contract(texts.get(path)?.as_str()?) => "entrypoint",
            Some(_) => "both",
        };
        actions.push(action);
    }
    let mut result = json!({"actions": actions});
    if let Some(order) = payload.get("order") {
        result["slots"] = json!(first_slots(order, &actions)?);
    } else if let Some(rows) = payload.get("mixed") {
        result["slots"] = json!(mixed_slots(rows, &actions)?);
    }
    Some(result)
}

// Deduplicate by opaque path after applying the action. A plain path
// may name a reference that was already expanded from another skill.
fn mixed_slots(rows: &Value, actions: &[&str]) -> Option<Vec<usize>> {
    let rows = rows.as_array()?;
    if rows.len() > MAX_ROWS / 2 {
        return None;
    }
    let mut seen = vec![false; rows.len() * 2];
    let mut slots = Vec::new();
    for (index, row) in rows.iter().enumerate() {
        let [skill, doc, reference] = row.as_array()?.as_slice() else {
            return None;
        };
        let action = if skill.is_null() && reference.is_null() {
            "entrypoint"
        } else {
            *actions.get(usize::try_from(skill.as_u64()?).ok()?)?
        };
        for (side, path) in [doc, reference].into_iter().enumerate() {
            if (side == 0 && action == "reference") || (side == 1 && action == "entrypoint") {
                continue;
            }
            let used = seen.get_mut(usize::try_from(path.as_u64()?).ok()?)?;
            if !*used {
                *used = true;
                slots.push(index * 2 + side);
            }
        }
    }
    Some(slots)
}

// Each distinct admitted skill has one action. Preserve the offsets of its
// first occurrence in the original selection, before removing duplicates.
fn first_slots(order: &Value, actions: &[&str]) -> Option<Vec<usize>> {
    let rows = order.as_array()?;
    if actions.len() < 2 || rows.len() <= actions.len() || rows.len() > MAX_ROWS / 2 {
        return None;
    }
    let mut next = 0;
    let mut slots = Vec::new();
    for (i, row) in rows.iter().enumerate() {
        let skill = usize::try_from(row.as_u64()?).ok()?;
        if skill < next {
            continue;
        }
        if skill != next {
            return None;
        }
        match *actions.get(skill)? {
            "reference" => slots.push(i * 2 + 1),
            "entrypoint" => slots.push(i * 2),
            "both" => slots.extend([i * 2, i * 2 + 1]),
            _ => return None,
        }
        next += 1;
    }
    (next == actions.len()).then_some(slots)
}

fn python_space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\x1c'..='\x1f')
}

fn core_contract(text: &str) -> bool {
    let Some((fields, _)) = text
        .strip_prefix("---\n")
        .and_then(|rest| rest.split_once("\n---\n"))
    else {
        return false;
    };
    // Match Python's multiline ^required_contract:\s*core\s*$, including a
    // value on the next line, without treating an indented key as top-level.
    const KEY: &str = "required_contract:";
    fields.match_indices(KEY).any(|(offset, _)| {
        (offset == 0 || fields.as_bytes()[offset - 1] == b'\n')
            && fields[offset + KEY.len()..]
                .trim_start_matches(python_space)
                .split('\n')
                .next()
                .is_some_and(|value| value.trim_end_matches(python_space) == "core")
    })
}

#[cfg(test)]
#[path = "workflow_guidance_order_tests.rs"]
mod order_tests;

#[cfg(test)]
mod tests {
    use super::core_contract;

    #[test]
    fn only_top_level_initial_contract_counts() {
        assert!(core_contract("---\nrequired_contract: core\n---\n"));
        assert!(core_contract(
            "---\nfoo: bar\nrequired_contract:\n\u{2003}core\x1c\n---\n"
        ));
        for text in [
            "---\n required_contract: core\n---\n",
            "---\nrequired_contract: core # extra\n---\n",
            "---\nrequired_contract: core\n---",
            "---\nfoo: bar\n---\nrequired_contract: core\n",
        ] {
            assert!(!core_contract(text));
        }
    }
}
