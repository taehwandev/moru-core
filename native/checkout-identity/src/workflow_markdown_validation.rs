//! owner: bounded, ordered document validation facts for workflow validate.
//! allowed imports: serde_json and sibling Markdown, reference and removed-option rules.
//! forbidden imports: filesystem, network, Python, diagnostics and policy mutation.
//! callers/tests: workflow_validate.py and workflow query dispatch tests below.
//! verification: Python link delimiters, conditional checks, order and fallback.
use super::{
    doc_removed_option, markdown_frontmatter::document::Document, markdown_local_targets,
    raw_document_refs,
};
use serde_json::{json, Value};

#[path = "workflow_response_budget.rs"]
pub(super) mod response_budget;

pub(super) fn validate(input: &Value) -> Option<Value> {
    let long = input.get("long_texts").is_some();
    let wide = long && input.get("wide") == Some(&Value::Bool(true));
    let partial = long || input.get("partial") == Some(&Value::Bool(true));
    let expected = 1
        + usize::from(wide)
        + usize::from(!long && partial)
        + usize::from(input.get("nodes").is_some());
    let field = if long { "long_texts" } else { "texts" };
    let texts = input.get(field)?.as_array()?;
    if input.as_object()?.len() != expected || texts.is_empty() || texts.len() > 16 {
        return None;
    }
    let mut rows = Vec::with_capacity(texts.len());
    let mut total = 0;
    let mut short_count = 0;
    let limit = if wide { 163_840 } else { 81_920 };
    for text in texts {
        let text = text.as_str()?;
        let doc = Document::new(text, long)?;
        total += doc.size;
        short_count += usize::from(doc.size <= 8192);
        // Wide mode reserves six JSON bytes per character, excluding surrogate pairs.
        if (long && total > limit) || (wide && text.chars().any(|c| c > '\u{ffff}')) {
            return None;
        }
        let envelope = doc.frontmatter();
        let headings = if envelope.2 {
            Value::from(doc.missing_headings())
        } else {
            Value::Null
        };
        let links = if envelope.0 == 0 {
            match links(text) {
                Some(pairs) => pairs,
                None if partial => {
                    rows.push(Value::Null);
                    continue;
                }
                None => return None,
            }
        } else {
            Vec::new()
        };
        // Removed options are checked even for documents without a valid header.
        let removed = if !text.contains("--gate") {
            json!([])
        } else {
            doc_removed_option::option_lines::scan(text).unwrap_or(Value::Null)
        };
        rows.push(Value::Array(vec![
            json!(envelope),
            headings,
            Value::Array(links),
            removed,
        ]));
    }
    if wide && (total <= 81_920 || short_count == 0 || short_count == texts.len()) {
        return None;
    }
    let mut result = json!({});
    result["rows"] = Value::Array(rows);
    // The graph recognizes references even where local Markdown checks skip
    // a link. Reuse its text-only parser after the envelope rejected path DTOs.
    if let Some(mut refs) = raw_document_refs::projection::project(input, false) {
        if let Some(facts) = refs.get_mut("nodes") {
            result["nodes"] = facts.take();
        }
        result["references"] = refs["rows"].take();
        // An optional projection must not crowd out the original 1 MiB reply.
        if !response_budget::Budget::new(1024 * 1024 - 128).accepts(&result, 0) {
            result.as_object_mut()?.remove("references");
            result.as_object_mut()?.remove("nodes");
        }
    }
    Some(result)
}

#[cfg(test)]
#[path = "workflow_markdown_reference_tests.rs"]
mod reference_tests;

// MARKDOWN_LINK_RE stops at the first closing delimiter in each nonempty field.
// A failed label consumes only through ']', leaving subsequent labels eligible.
fn links(mut text: &str) -> Option<Vec<Value>> {
    let mut links = Vec::new();
    while let Some((label, tail)) = text.split_once(']') {
        text = tail;
        if !label
            .split_once('[')
            .is_some_and(|(_, value)| !value.is_empty())
        {
            continue;
        }
        let Some(target) = tail.strip_prefix('(') else {
            continue;
        };
        let Some((raw, rest)) = target.split_once(')') else {
            break;
        };
        if !raw.is_empty() {
            links.push(raw);
            text = rest;
        }
    }
    markdown_local_targets::group::project(links.into_iter().map(Some), |raw, target| {
        json!([raw, target])
    })
}

#[cfg(test)]
mod tests {
    use super::super::WorkflowQueryProcess;
    use serde_json::{json, Value};

    fn batch(texts: Value) -> Option<Value> {
        let result = WorkflowQueryProcess::dispatch("markdown-validation-batch", || {
            Some(json!({"texts": texts}))
        })?;
        Some(result.get("rows")?.clone())
    }

    fn targets(body: &str) -> Value {
        let rows = batch(json!([format!("---\nstatus: draft\n---\n{body}")])).unwrap();
        rows[0][2].clone()
    }

    #[test]
    fn invalid_headers_skip_links_but_keep_option_lines() {
        assert_eq!(
            batch(json!(["[a](gone.md)\n--gate", "---\n[b](gone.md)"])),
            Some(json!([
                [[1, 0, false], null, [], [2]],
                [[2, 0, false], null, [], []]
            ]))
        );
    }

    #[test]
    fn strict_marker_enables_heading_checks_only_in_the_header() {
        let marker = "moru_card_contract: strict";
        let rows = batch(json!([
            format!("---\nstatus: draft\n{marker}\n---\n## Use When\u{a0}ok\n## VerificationExtra"),
            format!("---\nstatus: draft\n---\n{marker}")
        ]))
        .unwrap();
        assert_eq!(
            rows,
            json!([[[0, 5, true], 126, [], []], [[0, 5, false], null, [], []]])
        );
    }

    #[test]
    fn link_diagnostics_retain_titles_and_fragments() {
        assert_eq!(
            targets("[x](guide.md#part) [y](<missing.md> title)"),
            json!([
                ["guide.md#part", "guide.md"],
                ["<missing.md> title", "missing.md"]
            ])
        );
    }

    #[test]
    fn uri_schemes_and_anchors_do_not_become_paths() {
        assert_eq!(
            targets("[x](#part) [y](git+ssh://host) [z](a/b:c)"),
            json!([
                ["#part", null],
                ["git+ssh://host", null],
                ["a/b:c", "a/b:c"]
            ])
        );
    }

    #[test]
    fn empty_or_interrupted_labels_do_not_hide_later_matches() {
        assert_eq!(
            targets("](bare) [](empty) [x]() [a] (space) [[b](keep) [c](unfinished"),
            json!([["keep", "keep"]])
        );
    }

    #[test]
    fn multiline_and_unicode_whitespace_preserve_raw_spelling() {
        assert_eq!(
            targets("[one\ntwo](\u{2003}문서.md\n)"),
            json!([["\u{2003}문서.md\n", "문서.md"]])
        );
    }

    #[test]
    fn first_closing_parenthesis_ends_each_nonoverlapping_match() {
        assert_eq!(
            targets("[x](a[b](c)) [y](a) [z](a)"),
            json!([["a[b](c", "a[b](c"], ["a", "a"], ["a", "a"]])
        );
    }

    #[test]
    fn option_lines_use_python_boundaries_and_defer_unicode() {
        let rows = batch(json!([
            "--gate-batch\r\n--gate_name\r--gate.\x0b--gate9\x1c--gate",
            "--gateé\n--gate",
            "문서",
            "안내\u{85}--gate\u{2028}--gate-batch\u{2029}--gate."
        ]))
        .unwrap();
        assert_eq!(rows[0][3], json!([3, 5]));
        assert_eq!(rows[1][3], Value::Null);
        assert_eq!(rows[2][3], json!([]));
        assert_eq!(rows[3][3], json!([2, 4]));
    }

    #[test]
    fn link_limit_never_truncates_a_document() {
        let text = format!("---\nstatus: draft\n---\n{}", "[x](a)".repeat(256));
        assert_eq!(
            batch(json!([text])).unwrap()[0][2]
                .as_array()
                .unwrap()
                .len(),
            256
        );
        assert!(batch(json!([format!("{text}[x](a)")])).is_none());
    }

    #[test]
    fn partial_mode_declines_only_the_overflowing_document() {
        let text = format!("---\nstatus: draft\n---\n{}", "[x](a)".repeat(257));
        let result = super::validate(&json!({"texts":[text, "plain"], "partial":true})).unwrap();
        assert_eq!(result["rows"], json!([null, [[1, 0, false], null, [], []]]));
        assert!(super::validate(&json!({"texts":["plain"], "partial":true,"extra":1})).is_none());
    }

    #[test]
    fn invalid_node_indices_leave_text_references_available_without_path_access() {
        let mut payload = json!({"texts":["`a.md`"],"nodes":[2],"partial":true});
        let reply = super::validate(&payload).unwrap();
        assert!(reply.get("nodes").is_none());
        assert_eq!(reply["references"][0]["inline"], json!(["a.md"]));
        payload["paths"] = json!(["guide.md"]);
        assert!(super::validate(&payload).is_none());
    }

    #[test]
    fn partial_links_do_not_discard_neighboring_node_facts() {
        let overflow = format!("---\nstatus: draft\n---\n{}", "[x](a)".repeat(257));
        let mut payload = json!({"texts":[overflow,"node"],"partial":true,"nodes":[1]});
        let reply = super::validate(&payload).unwrap();
        assert!(reply["rows"][0].is_null());
        assert_eq!(reply["rows"][1][0][0], 1);
        assert_eq!(reply["nodes"].as_array().unwrap().len(), 1);
        payload["extra"] = json!(true);
        assert!(super::validate(&payload).is_none());
    }

    #[test]
    fn short_node_projection_preserves_header_and_body_scope() {
        let node = "---\nnotes: `header.md`\n---\n`body.md`";
        let result = super::validate(&json!({"texts":["plain",node],"nodes":[1]})).unwrap();
        assert_eq!(result["nodes"][0][2], json!(["body.md"]));
        assert_eq!(
            result["references"][1]["inline"],
            json!(["header.md", "body.md"])
        );
    }

    #[test]
    fn mixed_lengths_keep_original_order_and_decline_only_link_overflow() {
        let long = "문".repeat(8193);
        let overflow = format!("---\nstatus: draft\n---\n{}", "[x](a)".repeat(257));
        let reply = super::validate(&json!({"long_texts":["---\n",long,overflow]})).unwrap();
        assert_eq!(reply["rows"][0][0][0], 2);
        assert_eq!(reply["rows"][1][0][0], 1);
        assert!(reply["rows"][2].is_null());
    }

    #[test]
    fn long_document_references_include_the_tail() {
        let text = format!("{} `guide.md` [go](next.md#end)", "문".repeat(8193));
        let reply = super::validate(&json!({"long_texts":[text]})).unwrap();
        assert_eq!(reply["references"][0]["inline"], json!(["guide.md"]));
        assert_eq!(reply["references"][0]["links"], json!(["next.md"]));
    }

    #[test]
    fn long_documents_check_final_heading_and_keep_legacy_limits() {
        let text = format!(
            "---\nmoru_card_contract: strict\n---\n{}\n## Verification",
            "문".repeat(8193)
        );
        let result = super::validate(&json!({"long_texts":[text]})).unwrap();
        assert_eq!(result["rows"][0][1], 63);
        assert!(super::validate(&json!({"long_texts":["x".repeat(65537)]})).is_none());
        assert!(
            super::validate(&json!({"long_texts":["x".repeat(50000),"x".repeat(40000)]})).is_none()
        );
    }

    #[test]
    fn wide_mixed_batches_preserve_references_and_bound_the_opt_in() {
        let tail = format!("{} `guide.md`", "가".repeat(65_525));
        let texts = json!([tail, "node", "한".repeat(65_536), "나".repeat(32_764)]);
        let input = json!({"long_texts":texts, "wide":true, "nodes":[1]});
        let result = super::validate(&input).unwrap();
        assert_eq!(result["rows"].as_array().unwrap().len(), 4);
        assert_eq!(result["references"][0]["inline"], json!(["guide.md"]));
        assert_eq!(result["nodes"][0][1]["body_lines"], 1);
        for bad in [
            json!({"long_texts":texts}),
            json!({"long_texts":texts, "wide":1}),
            json!({"long_texts":texts, "wide":true, "partial":true}),
            json!({"texts":["short"], "wide":true}),
            json!({"long_texts":["x".repeat(50_000), "x".repeat(40_000)], "wide":true}),
            json!({"long_texts":["x".repeat(65_537), "x".repeat(40_000), "a"], "wide":true}),
            json!({"long_texts":["x".repeat(65_536), "y".repeat(65_536), "z".repeat(32_768), "a"], "wide":true}),
            json!({"long_texts":["x".repeat(50_000), "y".repeat(40_000), "🌱"], "wide":true}),
        ] {
            assert!(super::validate(&bad).is_none());
        }
    }

    #[test]
    fn character_and_batch_bounds_decline_atomically() {
        assert!(batch(json!(vec!["문".repeat(8192); 16])).is_some());
        for bad in [
            json!([]),
            json!(vec!["a"; 17]),
            json!(["ok", false]),
            json!(["ok", "문".repeat(8193)]),
        ] {
            assert!(batch(bad).is_none());
        }
    }
}
