//! owner: bounded skill entrypoint corpus normalization and digest voting.
//! allowed imports: guarded document reader, serde_json, sha2, and sibling digest vote.
//! forbidden imports: writes, guide selection, process execution, and authority.
//! callers/tests: workflow_doc_resolution.py through the workflow query probe.
//! verification: corpus caller fixtures, normalization vectors, and Rust format check.

use crate::doc_transcript::DocTranscript;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::path::Path;

const MAX_ROWS: usize = 4096;
const MAX_CORPUS_BYTES: u64 = 4 * 1024 * 1024;

pub(super) fn digests(payload: &Value) -> Option<Value> {
    let root = Path::new(payload.get("root")?.as_str()?);
    let rows = payload.get("paths")?.as_array()?;
    if !root.is_absolute() || rows.is_empty() || rows.len() > MAX_ROWS {
        return None;
    }
    let paths = rows
        .iter()
        .map(entrypoint_path)
        .collect::<Option<Vec<_>>>()?;
    let texts = DocTranscript::read_document_texts(root, &paths, MAX_CORPUS_BYTES)?;
    let digests = paths
        .into_iter()
        .map(|path| match texts.get(path).and_then(Value::as_str) {
            None => Value::Null,
            Some(body) => match normalize(body, path) {
                None => Value::Bool(false),
                Some(body) if body.is_empty() => Value::Null,
                Some(body) => json!(format!("{:x}", Sha256::digest(body.as_bytes()))),
            },
        })
        .collect::<Vec<_>>();
    let winner = (!digests.contains(&Value::Bool(false)))
        .then(|| {
            super::doc_resolution::resolve(
                "doc-modal-digest",
                &json!({
                    "digests": digests.iter().filter_map(Value::as_str).collect::<Vec<_>>(),
                    "minimum": payload.get("minimum")?,
                }),
            )
        })
        .flatten()
        .and_then(|winner| winner.get("winner").cloned());
    Some(json!({"digests": digests, "winner": winner}))
}

fn entrypoint_path(value: &Value) -> Option<&str> {
    let path = value.as_str()?;
    let mut components = path.rsplit('/');
    if components.next()? != "SKILL.md"
        || components.next()?.is_empty()
        || components.next()? != "skills"
        || path.split('/').any(|part| matches!(part, "" | "." | ".."))
    {
        return None;
    }
    Some(path)
}

fn python_space(character: char) -> bool {
    matches!(character, '\t'..='\r' | '\x1c'..='\x20')
}

fn normalize(source: &str, path: &str) -> Option<String> {
    if !source.is_ascii() {
        return None;
    }
    let body = source
        .strip_prefix("---\n")
        .and_then(|rest| rest.split_once("\n---\n"))
        .map_or(source, |(_, rest)| rest);
    let mut start = 0;
    let mut body_without_heading = None;
    for line in body.split_inclusive('\n') {
        if let Some(after_hash) = body[start..].strip_prefix('#') {
            let heading = after_hash.trim_start_matches(python_space);
            if heading.len() < after_hash.len() {
                let rest = heading.find('\n').map_or("", |end| &heading[end..]);
                body_without_heading = Some(format!("{}{rest}", &body[..start]));
                break;
            }
        }
        start += line.len();
    }
    let normalized = body_without_heading.as_deref().unwrap_or(body);
    Some(
        normalized
            .replace(path, "@SKILL_PATH@")
            .split(python_space)
            .filter(|word| !word.is_empty())
            .collect::<Vec<_>>()
            .join(" ")
            .to_ascii_lowercase(),
    )
}

#[cfg(test)]
mod tests {
    use super::normalize;

    #[test]
    fn strips_only_initial_frontmatter_and_first_heading() {
        let path = "common/skills/fixture/SKILL.md";
        let source = format!("---\nname: Test\n---\n#\n\nTitle\nUse\x1c{path}\n# Kept");
        assert_eq!(
            normalize(&source, path).as_deref(),
            Some("use @skill_path@ # kept")
        );
        assert_eq!(
            normalize("---\n---\n# Title", path).as_deref(),
            Some("--- ---")
        );
        assert_eq!(normalize("# UTF-8\n한글", path), None);
    }
}
