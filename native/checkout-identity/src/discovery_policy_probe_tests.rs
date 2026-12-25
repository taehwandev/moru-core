use super::*;

#[test]
fn normalize_registry_handles_list_object_disabled_and_root_precedence() {
    let list_res = DiscoveryPolicyProbe::probe(
        "project-discover-normalize-registry",
        &json!({"raw": [{"root": "/a"}, {"disabled": true, "root": "/b"}, {"root": "", "path": "/c"}, {"root": 123, "path": "/d"}]}),
    )
    .unwrap();
    assert_eq!(list_res["registry"]["search_roots"], json!([]));
    assert_eq!(list_res["project_roots"], json!(["/a", null, "/c", null]));

    let obj_res = DiscoveryPolicyProbe::probe(
        "project-discover-normalize-registry",
        &json!({"raw": {"projects": "bad", "search_roots": ["/s", 42], "workspace_groups": [{"name": "g"}]}}),
    )
    .unwrap();
    assert_eq!(obj_res["registry"]["projects"], json!([]));
    assert_eq!(obj_res["search_root_strings"], json!(["/s"]));
    assert_eq!(
        obj_res["registry"]["workspace_groups"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
}

#[test]
fn match_name_covers_unicode_generic_slug_and_request_path_tokens() {
    let m1 = DiscoveryPolicyProbe::probe(
        "project-discover-match-name",
        &json!({"kind": "name_match", "name": "한글-앱", "request_lc": "한글 앱 수정", "allow_generic": false}),
    )
    .unwrap();
    assert_eq!(m1["matched"], json!(false)); // non-ascii parts are split out; exact literal differs

    let m2 = DiscoveryPolicyProbe::probe(
        "project-discover-match-name",
        &json!({"kind": "name_match", "name": "한글😀", "request_lc": "한글😀 수정", "allow_generic": false}),
    )
    .unwrap();
    assert_eq!(m2["matched"], json!(true));

    let generic_blocked = DiscoveryPolicyProbe::probe(
        "project-discover-match-name",
        &json!({"kind": "name_match", "name": "web", "request_lc": "web", "allow_generic": false}),
    )
    .unwrap();
    assert_eq!(generic_blocked["matched"], json!(false));

    let slug = DiscoveryPolicyProbe::probe(
        "project-discover-match-name",
        &json!({"kind": "has_slug", "request_lc": "fix moru-core now"}),
    )
    .unwrap();
    assert_eq!(slug["has_slug"], json!(true));

    let tokens = DiscoveryPolicyProbe::probe(
        "project-discover-match-name",
        &json!({"kind": "request_path_tokens", "request": "edit \"/one two\" and ~/three, ./four . .."}),
    )
    .unwrap();
    let list = tokens["tokens"].as_array().unwrap();
    assert!(list.contains(&json!("/one two")));
    assert!(list.contains(&json!("~/three")));
    assert!(!list.contains(&json!(".")));
    assert!(!list.contains(&json!("..")));
}

#[test]
fn rank_candidates_and_format_output_preserve_margins_and_utf16_ascii_json() {
    let ranked = DiscoveryPolicyProbe::probe(
        "project-discover-rank-candidates",
        &json!({
            "request_lc": "work on 한글😀",
            "candidates": [
                {"path": "/work/한글😀", "confidence": 100, "reasons": ["search"], "instruction_files": ["AGENTS.md"], "markers": [".git"], "sources": ["search_root"], "aliases": []},
                {"path": "/work/other", "confidence": 85, "reasons": ["cwd"], "instruction_files": [], "markers": [".git"], "sources": ["cwd"], "aliases": []}
            ]
        }),
    )
    .unwrap();
    assert_eq!(ranked["status"], json!("selected"));
    assert_eq!(ranked["selected_project"]["confidence"], json!(112));

    let formatted_json = DiscoveryPolicyProbe::probe(
        "project-discover-format-output",
        &json!({"result": ranked, "format": "json"}),
    )
    .unwrap();
    assert_eq!(formatted_json["exit_code"], json!(0));
    assert!(formatted_json["output"]
        .as_str()
        .unwrap()
        .contains("\\ud55c\\uae00\\ud83d\\ude00"));

    let formatted_text = DiscoveryPolicyProbe::probe(
        "project-discover-format-output",
        &json!({"result": ranked, "format": "text"}),
    )
    .unwrap();
    assert_eq!(formatted_text["exit_code"], json!(0));
    assert_eq!(
        formatted_text["output"],
        json!("status: selected\nproject: /work/한글😀\ninstruction_files:\n- AGENTS.md")
    );
}
