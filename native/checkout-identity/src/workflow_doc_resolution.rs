//! owner: prepared workflow document resolution decisions.
//! allowed imports: JSON and standard collections.
//! forbidden imports: filesystem, document content, route policy and permissions.
//! callers/tests: workflow_doc_resolution.py via the workflow query probe.
//! verification: Python DTO fixtures and Rust format/parser checks.

use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

const MAX_ROWS: usize = 4096;

pub(super) fn resolve(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "doc-modal-digest" => modal_digest(payload),
        "doc-first-seen" => first_seen(payload),
        _ => None,
    }
}

fn modal_digest(payload: &Value) -> Option<Value> {
    let rows = payload.get("digests")?.as_array()?;
    let minimum = payload.get("minimum")?.as_u64()?;
    if rows.len() > MAX_ROWS || minimum == 0 {
        return None;
    }
    let mut counts = HashMap::new();
    for row in rows {
        let digest = row.as_str()?;
        if digest.len() != 64
            || !digest
                .bytes()
                .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
        {
            return None;
        }
        *counts.entry(digest).or_insert(0u64) += 1;
    }
    let mut winner = "";
    let mut best = minimum - 1;
    // Iterating the input gives the first digest precedence on a tie.
    for row in rows {
        let digest = row.as_str()?;
        let count = counts[digest];
        if count > best {
            winner = digest;
            best = count;
        }
    }
    Some(json!({"winner": winner}))
}

fn first_seen(payload: &Value) -> Option<Value> {
    let rows = payload.get("ids")?.as_array()?;
    if rows.len() > MAX_ROWS {
        return None;
    }
    let mut seen = HashSet::new();
    let mut ids = Vec::new();
    for row in rows {
        let id = row.as_u64()?;
        if id >= rows.len() as u64 {
            return None;
        }
        if seen.insert(id) {
            ids.push(id);
        }
    }
    Some(json!({"ids": ids}))
}
