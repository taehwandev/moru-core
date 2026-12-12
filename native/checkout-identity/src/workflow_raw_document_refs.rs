//! owner: unresolved frontmatter relation and inline document tokens.
//! allowed imports: bounded JSON, Markdown and the scoped document reader.
//! forbidden imports: graph path resolution, Git, network and workflow mutation.
//! callers/tests: workflow_doc_node_rules.py, workflow_doc_graph_refs.py, and graph fixtures.
//! verification: legacy delimiters, Unicode whitespace, duplicate and source order.
use crate::doc_transcript::DocTranscript;
use serde_json::{json, Value};
use std::path::Path;

#[path = "workflow_doc_node_validation.rs"]
pub(super) mod node_validation;
#[path = "workflow_doc_graph_walk.rs"]
pub(super) mod walk;

pub(crate) fn extract(input: &Value) -> Option<Value> {
    if input.get("paths").is_some() {
        return graph_rows(input);
    }
    let texts = input.get("texts")?.as_array()?;
    if input.as_object()?.len() != 1 || texts.len() > 16 {
        return None;
    }
    let rows = texts
        .iter()
        .map(|text| {
            let text = text.as_str()?;
            if text.chars().take(8193).count() > 8192 {
                return None;
            }
            Some(row(text, false))
        })
        .collect::<Option<Vec<_>>>()?;
    Some(json!({"rows": rows}))
}

fn graph_rows(input: &Value) -> Option<Value> {
    let paths = input.get("paths")?.as_array()?;
    let root = Path::new(input.get("root")?.as_str()?);
    if input.as_object()?.len() != 2 || paths.len() > 4096 || !root.is_absolute() {
        return None;
    }
    let root = root.canonicalize().ok()?;
    let mut read_bytes = 0;
    let mut output_bytes = 0;
    let mut rows = Vec::with_capacity(paths.len());
    for path in paths {
        let name = path.as_str()?;
        let parsed = DocTranscript::read_documents(&root, &[name])
            .and_then(|texts| {
                let text = texts.get(name)?.as_str()?;
                read_bytes += text.len();
                (text.len() <= 32 * 1024 && read_bytes <= 16 * 1024 * 1024).then(|| row(text, true))
            })
            .unwrap_or(Value::Null);
        output_bytes += serde_json::to_vec(&parsed).ok()?.len() + 1;
        if read_bytes > 16 * 1024 * 1024 || output_bytes > 900 * 1024 {
            return None;
        }
        rows.push(parsed);
    }
    Some(json!({"rows": rows}))
}

fn row(text: &str, graph: bool) -> Value {
    json!({"relations": relations(text), "inline": inline_refs(text), "links": markdown_refs(text, graph)})
}

fn relations(text: &str) -> Vec<(&'static str, &str)> {
    let Some(header) = text
        .strip_prefix("---\n")
        .and_then(|body| body.split_once("\n---"))
        .map(|(head, _)| head)
    else {
        return Vec::new();
    };
    let mut current = None;
    let mut refs = Vec::new();
    for line in header.split([
        '\n', '\r', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}', '\u{2029}',
    ]) {
        let value =
            if let Some((key, value)) = line.split_once(':').filter(|(key, _)| key_name(key)) {
                current = relation_name(key);
                value
            } else if line.trim_start_matches(whitespace).starts_with('-') {
                line
            } else {
                continue;
            };
        if let Some(relation) = current {
            for mut token in
                value.split(|ch| whitespace(ch) || matches!(ch, '\'' | '"' | '[' | ']' | ','))
            {
                while let Some(first) = token.chars().next() {
                    let start = first.len_utf8();
                    let Some(end) = token[start..].find(".md").map(|end| start + end + 3) else {
                        break;
                    };
                    refs.push((relation, &token[..end]));
                    token = &token[end..];
                }
            }
        }
    }
    refs
}

fn key_name(key: &str) -> bool {
    let mut bytes = key.bytes();
    bytes
        .next()
        .is_some_and(|ch| ch.is_ascii_alphabetic() || ch == b'_')
        && bytes.all(|ch| ch.is_ascii_alphanumeric() || matches!(ch, b'_' | b'-'))
}

fn relation_name(key: &str) -> Option<&'static str> {
    Some(match key {
        "requires" | "required_docs" | "requires_docs" => "frontmatter:requires",
        "related_docs" | "see_also" => "frontmatter:related",
        "references" => "frontmatter:reference",
        "refines" => "frontmatter:refines",
        "verified_by" => "frontmatter:verified_by",
        _ => return None,
    })
}

fn whitespace(ch: char) -> bool {
    ch.is_whitespace() || matches!(ch, '\x1c'..='\x1f')
}

fn inline_refs(text: &str) -> Vec<&str> {
    let mut opener = None;
    let mut refs = Vec::new();
    for (index, _) in text.match_indices('`') {
        if let Some(start) = opener {
            let candidate = &text[start..index];
            if candidate.len() > 3 && candidate.ends_with(".md") {
                refs.push(candidate);
                opener = None;
                continue;
            }
        }
        opener = Some(index + 1);
    }
    refs
}

fn markdown_refs(mut text: &str, graph: bool) -> Vec<&str> {
    let mut refs = Vec::new();
    while let Some(start) = text.find("](") {
        let label = text[..start]
            .rsplit(']')
            .next()
            .and_then(|part| part.split_once('['));
        text = &text[start + 2..];
        if graph && label.is_none_or(|(_, value)| value.is_empty()) {
            continue;
        }
        let Some(close) = text.find(')') else {
            break;
        };
        let body = &text[..close];
        let target_end = body.find(whitespace).unwrap_or(body.len());
        let matched = body[..target_end]
            .match_indices(".md")
            .find_map(|(index, suffix)| {
                let end = index + suffix.len();
                let fragment =
                    body.as_bytes().get(end) == Some(&b'#') && (!graph || end + 1 < body.len());
                (index > 0 && (end == body.len() || fragment)).then_some(end)
            });
        if let Some(end) = matched {
            refs.push(&body[..end]);
            text = &text[close + 1..];
        }
    }
    refs
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_legacy_relation_tokens_and_inline_delimiter_reuse() {
        let text = "---\nrequired_docs: ['a.mdextra.md', \"한.md\"]\u{2028} - b.md\n\
            unrelated: c.md\n - ignored.md\nverified_by: check.md\n---\n`bad`good.md` `next.md`";
        assert_eq!(
            extract(&json!({"texts": [text]})),
            Some(json!({"rows": [{
                "relations": [
                    ["frontmatter:requires", "a.md"],
                    ["frontmatter:requires", "extra.md"],
                    ["frontmatter:requires", "한.md"],
                    ["frontmatter:requires", "b.md"],
                    ["frontmatter:verified_by", "check.md"]
                ],
            "inline": ["good.md", "next.md"],
            "links": []
            }]}))
        );
        assert!(extract(&json!({"texts": [true]})).is_none());
    }

    #[test]
    fn graph_links_keep_legacy_fragment_and_title_boundaries() {
        assert_eq!(
            markdown_refs(
                "[one](a.md#any fragment) [two](b.md title) [three](prefix#c.md) ](.md) ](한.md)",
                false
            ),
            ["a.md", "prefix#c.md", "한.md"]
        );
    }

    #[test]
    fn graph_mode_requires_nonempty_labels_and_fragments() {
        assert_eq!(
            markdown_refs(
                "](bare.md) [](empty.md) [x](a.md#) [[x](b.md#heading) [x](한.md)",
                true
            ),
            ["b.md", "한.md"]
        );
    }
}
