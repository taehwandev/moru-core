//! owner: prepared workflow document resolution decisions.
//! allowed imports: JSON and standard collections.
//! forbidden imports: filesystem, document content, route policy and permissions.
//! callers/tests: workflow_doc_resolution.py and workflow_route.py via the workflow query probe.
//! verification: Python DTO fixtures and Rust format/parser checks.

use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

const MAX_ROWS: usize = 4096;

pub(super) fn resolve(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "doc-modal-digest" => modal_digest(payload),
        "doc-first-seen" => first_seen(payload),
        "doc-manifest-resolution" => manifest_resolution(payload),
        _ => None,
    }
}

fn manifest_resolution(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    let backend = fields.get("backend")?.as_str()?;
    let missing = fields.get("missing")?.as_bool()?;
    let seeded = fields.get("seeded")?.as_bool()?;
    if fields.len() != 3 {
        return None;
    }
    let (status, reason) = match backend {
        _ if missing => ("invalid_manifest", "Route references missing document paths."),
        "fixed-route" => ("resolved", "The fixed cleanup route uses its deterministic safety contract."),
        "owner-lookup" => ("resolved", "A verified lookup owner makes broad document search unnecessary; required guidance is preserved."),
        "not-run" => ("not_searched", "No request text was given, so natural-language document search did not run."),
        "deterministic-route" => ("resolved", "Deterministic command, concern, and owner/action surface rules selected documents without natural-language search."),
        "wikimap" | "legacy" if seeded => ("resolved", "Natural-language document discovery returned candidate documents."),
        "wikimap" => ("no_matches", "Wikimap completed without matching project documents."),
        "legacy" => ("no_matches", "local recovery search completed without matching project documents."),
        _ => return None,
    };
    Some(json!({"status":status,"terminal":true,"reason":reason}))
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
