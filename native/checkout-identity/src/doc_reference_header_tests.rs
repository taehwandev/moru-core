//! owner: selected Markdown header spans on bounded review reads.
//! allowed imports: parent reader, JSON and private temporary fixtures.
//! forbidden imports: gates, Git, providers and private review state.
//! callers/tests: doc_reference_summary and agent_review_doc_references.
//! verification: exact offsets, parse exceptions, masks, confinement and limits.
use super::{header_spans, project, MAX_BYTES};
use serde_json::json;
use std::{fs, os::unix::fs::symlink, path::PathBuf};

const DOC: &str = "---\nstatus: stable\n---\n";

struct Fixture(PathBuf);

impl Fixture {
    fn new() -> Self {
        let path = std::env::temp_dir().join(format!(
            "moru-doc-{}-{:?}",
            std::process::id(),
            std::thread::current().id()
        ));
        fs::create_dir(&path).unwrap();
        let fixture = Self(path);
        fs::write(fixture.0.join("a.md"), DOC).unwrap();
        fixture
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn fields(text: &str) -> [Option<&str>; 3] {
    let offsets: Vec<_> = text
        .char_indices()
        .map(|(i, _)| i)
        .chain([text.len()])
        .collect();
    header_spans(text)
        .unwrap()
        .map(|v| v.map(|(a, b)| &text[offsets[a]..offsets[b]]))
}

#[test]
fn field_order_is_fixed_and_last_matching_line_wins() {
    let text =
        "---\ntype: planning\nstatus: draft\nkeyflow_id: ab\nstatus: stable\n---\nstatus: review";
    assert_eq!(fields(text), [Some("ab"), Some("stable"), Some("planning")]);
}

#[test]
fn trims_quotes_after_spaces_and_preserves_inner_colons() {
    let text = "---\nstatus \t:  ' review ' \ntype: \"a:b\"\nkeyflow_id:\t''abc''\n---\n";
    assert_eq!(fields(text), [Some("abc"), Some(" review "), Some("a:b")]);
}

#[test]
fn empty_and_missing_fields_are_distinct_from_nested_keys() {
    let text = "---\n keyflow_id: ignored\nSTATUS: ignored\nstatus: ''\ntype:\t\n---\n";
    assert_eq!(fields(text), [None, Some(""), Some("")]);
}

#[test]
fn only_an_anchored_and_newline_terminated_envelope_counts() {
    for text in [
        "# text\n---\nstatus: stable\n---\n",
        "---\nx\n---",
        "---\nx\n---more\n",
    ] {
        assert_eq!(header_spans(text), None);
    }
}

#[test]
fn offsets_follow_python_characters_and_unicode_line_boundaries() {
    for sep in [
        '\n', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}', '\u{2029}',
    ] {
        let text = format!("---\ntitle: 🧪한글e\u{301}\nstatus: stable{sep}status\u{2003}:\x1f'검토중'\u{a0}\nkeyflow_id: sys_x\ntype: planning\n---\n");
        assert_eq!(
            fields(&text),
            [Some("sys_x"), Some("검토중"), Some("planning")]
        );
    }
    assert_eq!(header_spans(&format!("{DOC}한글")), header_spans(DOC));
}

#[test]
fn batch_character_offsets_follow_normalization_and_header_mask() {
    let f = Fixture::new();
    fs::write(
        f.0.join("a.md"),
        "---\r\ntitle: 가🧪\rstatus: stable\r\n---\r",
    )
    .unwrap();
    let request = json!({"root":f.0, "paths":["a.md","a.md"],"headers":[true,false]});
    let result = project(request, true).unwrap();
    assert_eq!(result["headers"], json!([[null, [22, 28], null], null]));
}

#[test]
fn single_read_offsets_apply_after_universal_newline_conversion() {
    let f = Fixture::new();
    fs::write(f.0.join("a.md"), "---\rstatus: stable\r\n---\r").unwrap();
    let mut request = json!({"root":f.0, "relative":"a.md"});
    assert_eq!(project(request.clone(), false), Some(json!({"text":DOC})));
    request["headers"] = json!([true]);
    let reply = project(request, false).unwrap();
    assert_eq!(reply, json!({"text":DOC,"headers":[[null,[12,18],null]]}));
}

#[test]
fn duplicates_vendor_exclusions_and_missing_reads_keep_their_positions() {
    let f = Fixture::new();
    let mut request = json!({"root":f.0, "paths":["a.md","gone.md","a.md"]});
    let texts = json!([DOC, null, DOC]);
    assert_eq!(project(request.clone(), true), Some(json!({"texts":texts})));
    request["headers"] = json!([false, true, true]);
    let result = project(request, true).unwrap();
    assert_eq!(result["texts"], texts);
    assert_eq!(
        result["headers"],
        json!([null, null, [null, [12, 18], null]])
    );
}

#[test]
fn rejects_wrong_selection_types_lengths_and_path_count() {
    let f = Fixture::new();
    for mask in [json!(false), json!([1]), json!([]), json!([true, false])] {
        let request = json!({"root":f.0,"paths":["a.md"],"headers":mask});
        assert_eq!(project(request, true), None);
    }
    assert_eq!(
        project(json!({"root":f.0,"paths":vec!["a.md";65]}), true),
        None
    );
}

#[test]
fn traversal_and_symlinks_are_declined_but_invalid_utf8_is_decoded() {
    let f = Fixture::new();
    symlink("a.md", f.0.join("link.md")).unwrap();
    fs::write(f.0.join("raw.md"), [0xff]).unwrap();
    let result = project(
        json!({
            "root":f.0,"paths":["../a.md","link.md","raw.md","a.md"],
            "headers":[true,true,true,true]
        }),
        true,
    )
    .unwrap();
    assert_eq!(result["texts"], json!([null, null, "�", DOC]));
    assert_eq!(
        result["headers"],
        json!([null, null, null, [null, [12, 18], null]])
    );
}

#[test]
fn replacement_characters_count_once_in_spans_after_newline_conversion() {
    let f = Fixture::new();
    fs::write(
        f.0.join("a.md"),
        b"---\r\nstatus: bad\xe2\x82\r---\r\n[broken](missing-\xed\xa0\x80.md)\r\xf0\x9f",
    )
    .unwrap();
    let request = json!({"root":f.0, "relative":"a.md", "headers":[true]});
    let reply = project(request, false).unwrap();
    assert_eq!(
        reply["text"],
        "---\nstatus: bad�\n---\n[broken](missing-���.md)\n�"
    );
    assert_eq!(reply["headers"], json!([[null, [12, 16], null]]));
}

#[test]
fn replacement_expansion_cannot_exceed_or_underflow_the_batch_budget() {
    let f = Fixture::new();
    fs::write(f.0.join("raw.md"), [0xff]).unwrap();
    let request = json!({"root":f.0, "paths":["large.md","raw.md","tail.md"]});
    fs::write(f.0.join("tail.md"), "ok").unwrap();
    for remaining in [2, 3] {
        let large = "x".repeat(MAX_BYTES as usize - remaining);
        fs::write(f.0.join("large.md"), &large).unwrap();
        let reply = project(request.clone(), true).unwrap();
        let expected = if remaining == 2 {
            json!([large, null, "ok"])
        } else {
            json!([large, "�", null])
        };
        assert_eq!(reply["texts"], expected);
    }
}

#[test]
fn headers_share_the_link_read_budget() {
    let f = Fixture::new();
    let large = format!("{DOC}{}", "x".repeat(MAX_BYTES as usize - DOC.len()));
    fs::write(f.0.join("large.md"), &large).unwrap();
    let request = json!({"root":f.0,"paths":["large.md","a.md"],"headers":[true,true]});
    let result = project(request, true).unwrap();
    assert_eq!(result["texts"], json!([large, null]));
    assert_eq!(result["headers"], json!([[null, [12, 18], null], null]));
}
