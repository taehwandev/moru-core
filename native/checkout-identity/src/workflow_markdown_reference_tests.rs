//! owner: graph references attached to the Markdown validation reply.
//! allowed imports: workflow query dispatch and JSON.
//! forbidden imports: filesystem, Git, Python, network and graph resolution.
//! callers/tests: workflow_validate.py and workflow_doc_node_rules.py.
//! verification: reference semantics, original Markdown decisions and bounds.
use super::super::WorkflowQueryProcess;
use serde_json::{json, Value};

fn batch(texts: Value) -> Value {
    WorkflowQueryProcess::dispatch("markdown-validation-batch", || Some(json!({"texts":texts})))
        .unwrap()
}

#[test]
fn invalid_node_selection_preserves_markdown_and_reference_rows() {
    let texts = json!(["plain", "`guide.md`"]);
    let expected = batch(texts.clone());
    for indices in [json!([1]), json!([1, 1]), json!([2])] {
        let reply = WorkflowQueryProcess::dispatch("markdown-validation-batch", || {
            Some(json!({"texts":texts,"nodes":indices}))
        })
        .unwrap();
        assert_eq!(reply["rows"], expected["rows"]);
        assert_eq!(reply["references"], expected["references"]);
        assert_eq!(reply.get("nodes").is_some(), indices == json!([1]));
    }
}

#[test]
fn mixed_documents_match_the_text_only_reference_protocol() {
    let texts = json!([
        "---\nrelated_docs: [guide.md]\n---\n[go](target.md#ref)",
        "문서 `다른.md`",
        "---\nrequires: a.md\n---\n",
    ]);
    let original =
        WorkflowQueryProcess::dispatch("raw-document-refs", || Some(json!({"texts":texts})))
            .unwrap();
    assert_eq!(batch(texts)["references"], original["rows"]);
}

#[test]
fn missing_frontmatter_still_contributes_graph_links() {
    let reply = batch(json!(["[a](a.md)"]));
    assert_eq!(reply["rows"][0], json!([[1, 0, false], null, [], []]));
    assert_eq!(reply["references"][0]["links"], json!(["a.md"]));
}

#[test]
fn aliases_and_list_continuations_keep_source_order() {
    let text = "---\nrequired_docs: x.md\n - y.md\nrefines: z.md\nverified_by: rules.md\n---\n";
    assert_eq!(
        batch(json!([text]))["references"][0]["relations"],
        json!([
            ["frontmatter:requires", "x.md"],
            ["frontmatter:requires", "y.md"],
            ["frontmatter:refines", "z.md"],
            ["frontmatter:verified_by", "rules.md"]
        ])
    );
}

#[test]
fn inline_literals_preserve_repetitions_and_row_boundaries() {
    let reply = batch(json!(["`x.md` `x.md`", "", "`y.md`"]));
    let rows = &reply["references"];
    assert_eq!(rows[0]["inline"], json!(["x.md", "x.md"]));
    assert_eq!(rows[1], json!({"relations":[],"inline":[],"links":[]}));
    assert_eq!(rows[2]["inline"], json!(["y.md"]));
}

#[test]
fn local_targets_with_titles_do_not_create_graph_edges() {
    let reply = batch(json!([
        "---\nstatus: stable\n---\n[x](guide.md title) [y](other.md#part)"
    ]));
    assert_eq!(
        reply["rows"][0][2],
        json!([
            ["guide.md title", "guide.md"],
            ["other.md#part", "other.md"]
        ])
    );
    assert_eq!(reply["references"][0]["links"], json!(["other.md"]));
}

#[test]
fn node_graph_uses_the_unlabelled_link_rule() {
    let reply = batch(json!(["---\nx\n---\n](bare.md) [](empty.md#)"]));
    assert_eq!(reply["rows"][0][2], json!([]));
    assert_eq!(
        reply["references"][0]["links"],
        json!(["bare.md", "empty.md"])
    );
}

#[test]
fn unicode_option_fallback_preserves_graph_tokens() {
    let reply = batch(json!(["---\nsee_also: 한글.md\n---\n--gateé"]));
    assert_eq!(reply["rows"][0][3], Value::Null);
    assert_eq!(
        reply["references"][0]["relations"],
        json!([["frontmatter:related", "한글.md"]])
    );
}

#[test]
fn removed_option_and_heading_checks_are_unmodified() {
    let text = "---\nmoru_card_contract: strict\n---\n## Use When\n--gate\n`x.md`";
    let reply = batch(json!([text]));
    assert_eq!(reply["rows"][0], json!([[0, 7, true], 126, [], [5]]));
    assert_eq!(reply["references"][0]["inline"], json!(["x.md"]));
}

#[test]
fn path_mode_is_never_admitted_through_markdown() {
    for payload in [
        json!({"paths":["guide.md"],"root":"/"}),
        json!({"texts":["a"],"paths":[]}),
        json!({"texts":["ok",false]}),
    ] {
        assert!(
            WorkflowQueryProcess::dispatch("markdown-validation-batch", || Some(payload)).is_none()
        );
    }
}

#[test]
fn large_optional_reference_reply_never_displaces_markdown_rows() {
    let text = format!("---\nverified_by: {}\n---\n", "a.md".repeat(2000));
    let reply = batch(json!(vec![text; 16]));
    assert_eq!(reply["rows"].as_array().unwrap().len(), 16);
    assert!(reply.get("references").is_none());
}
