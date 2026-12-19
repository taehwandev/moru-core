//! owner: guidance graph reference and body facts for mixed validation batches.
//! allowed imports: serde_json and sibling token and anatomy rules.
//! forbidden imports: filesystem, Git, network, path decisions and diagnostics.
//! callers/tests: workflow_doc_node_rules.py and workflow query tests below.
//! verification: bounded indices, body-only literal references and source order.
use super::super::node_anatomy_batch;
use serde_json::{json, Value};

pub(crate) fn validate(input: &Value) -> Option<Value> {
    let field = if input.get("long_texts").is_some() {
        "long_texts"
    } else {
        "texts"
    };
    let texts = input.get(field)?.as_array()?;
    let indices = input.get("nodes")?.as_array()?;
    if input.as_object()?.len() != 2
        || texts.len() > 16
        || indices.is_empty()
        || indices.len() > texts.len()
    {
        return None;
    }
    let mut selected = Vec::new();
    let mut next = 0;
    for index in indices {
        let index = usize::try_from(index.as_u64()?).ok()?;
        if index < next {
            return None;
        }
        selected.push(texts.get(index)?.as_str()?);
        next = index + 1;
    }
    let anatomy = node_anatomy_batch::validate(&json!({"nodes":selected,"unicode":true}))?;
    let refs = super::text_rows(input)?;
    let mut nodes = Vec::new();
    for (text, facts) in selected.iter().zip(anatomy["rows"].as_array()?) {
        let start = usize::try_from(facts[0].as_u64()?).ok()?;
        // Preserve Python character offsets on the wire. Slice Rust strings at UTF-8 boundaries.
        let byte = if start == 0 || text.is_ascii() {
            start
        } else {
            text.char_indices()
                .map(|(index, _)| index)
                .chain(std::iter::once(text.len()))
                .nth(start)?
        };
        let literals: Vec<_> = super::inline_refs(text.get(byte..)?)
            .into_iter()
            .filter(|raw| !raw.contains('<') && !raw.contains('*'))
            .collect();
        nodes.push(json!([start, facts[1], literals]));
    }
    let mut result = json!({});
    result["rows"] = refs;
    result["nodes"] = Value::Array(nodes);
    Some(result)
}

#[cfg(test)]
mod tests {
    use super::super::super::WorkflowQueryProcess;
    use serde_json::{json, Value};

    fn batch(texts: Value, indices: Value) -> Option<Value> {
        WorkflowQueryProcess::dispatch("guidance-node-validation", || {
            Some(json!({"texts":texts, "nodes":indices}))
        })
    }

    fn node(text: &str) -> Value {
        batch(json!([text]), json!([0])).unwrap()["nodes"][0].take()
    }

    #[test]
    fn mixed_lengths_only_project_short_selected_nodes() {
        let probe = |slot| {
            WorkflowQueryProcess::dispatch("markdown-validation-batch", || {
                Some(json!({"long_texts":["x".repeat(8193), "한글🙂 `guide.md`"], "nodes":[slot]}))
            })
            .unwrap()
        };
        assert_eq!(probe(1)["nodes"][0][2], json!(["guide.md"]));
        let declined = probe(0);
        assert!(declined.get("nodes").is_none());
        assert_eq!(declined["references"].as_array().unwrap().len(), 2);
    }

    #[test]
    fn unselected_text_still_obeys_the_reference_limits() {
        let valid = batch(json!(["node", "한".repeat(8192)]), json!([0])).unwrap();
        assert_eq!(valid["rows"].as_array().unwrap().len(), 2);
        assert!(batch(json!(["node", "한".repeat(8193)]), json!([0])).is_none());
        assert!(batch(json!(["node", false]), json!([0])).is_none());
    }

    #[test]
    fn sparse_node_projection_keeps_non_node_reachability() {
        let result = batch(
            json!(["`a.md`", "한글 [a](b.md#x)", "`b.md`"]),
            json!([0, 2]),
        )
        .unwrap();
        assert_eq!(result["rows"][1]["links"], json!(["b.md"]));
        assert_eq!(result["nodes"][0][2], json!(["a.md"]));
        assert_eq!(result["nodes"][1][2], json!(["b.md"]));
    }

    #[test]
    fn header_literals_are_reachable_but_excluded_from_body_diagnostics() {
        let text = "---\nnotes: `header.md`\n---\n\n`body.md`";
        let result = batch(json!([text]), json!([0])).unwrap();
        assert_eq!(result["rows"][0]["inline"], json!(["header.md", "body.md"]));
        assert_eq!(result["nodes"][0][2], json!(["body.md"]));
    }

    #[test]
    fn placeholders_and_wildcards_do_not_report_missing_documents() {
        let row = node("`<area>/node.md` `docs/*.md` `actual.md`");
        assert_eq!(row[2], json!(["actual.md"]));
    }

    #[test]
    fn repeated_literals_and_reused_backticks_keep_diagnostic_order() {
        let row = node("`bad`z.md` `a.md` `z.md`");
        assert_eq!(row[2], json!(["z.md", "a.md", "z.md"]));
    }

    #[test]
    fn unterminated_header_is_checked_as_body() {
        let row = node("---\nuse_when: `missing.md`\n## Verification");
        assert_eq!(row[0], 0);
        assert_eq!(row[1]["use_when"], false);
        assert_eq!(row[1]["verification"], true);
        assert_eq!(row[2], json!(["missing.md"]));
    }

    #[test]
    fn relation_aliases_preserve_dangling_and_verification_edges() {
        let source = "---\nrequires_docs: gone.mdmore.md\nverified_by: check.md\n---";
        let result = batch(json!([source, "# Node"]), json!([1])).unwrap();
        assert_eq!(
            result["rows"][0]["relations"],
            json!([
                ["frontmatter:requires", "gone.md"],
                ["frontmatter:requires", "more.md"],
                ["frontmatter:verified_by", "check.md"]
            ])
        );
    }

    #[test]
    fn body_limit_evidence_excludes_header_and_leading_newlines() {
        let source = format!(
            "---\nstatus: ok\n---\n\n## Verification\n{}",
            "rule\n".repeat(120)
        );
        let row = node(&source);
        assert_eq!(row[1]["body_lines"], 121);
        assert_eq!(row[0], source.find("##").unwrap());
    }

    #[test]
    fn unicode_headers_keep_body_literals_and_character_offsets() {
        assert!(batch(json!(["문서", "node"]), json!([1])).is_some());
        let header = "---\nuse_when: 문서🙂 `ignored.md`\n---\n";
        let row = node(&format!("{header}`guide.md`"));
        assert_eq!(row[0], header.chars().count());
        assert_eq!(row[2], json!(["guide.md"]));
        assert_eq!(node(header)[2], json!([]));
    }

    #[test]
    fn invalid_indices_cannot_reassign_facts_to_another_document() {
        for indices in [
            json!([]),
            json!([true]),
            json!([2]),
            json!([-1]),
            json!([1, 0]),
            json!([0, 0]),
        ] {
            assert!(batch(json!(["a", "b"]), indices).is_none());
        }
    }

    #[test]
    fn oversized_or_invalid_rows_decline_the_entire_batch() {
        assert!(batch(json!(vec!["a".repeat(8192); 16]), json!([15])).is_some());
        for texts in [
            json!(vec!["x"; 17]),
            json!(["a", null]),
            json!(["a", "x".repeat(8193)]),
        ] {
            assert!(batch(texts, json!([0])).is_none());
        }
    }
}
