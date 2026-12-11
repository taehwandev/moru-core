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
    Some(json!({"actions": actions}))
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
