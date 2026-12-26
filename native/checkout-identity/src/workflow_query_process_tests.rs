//! owner: workflow query dispatch parity with Python caller fixtures.
//! allowed imports: parent dispatch, serde_json, std and disposable SmokeWorkspace.
//! forbidden imports: real checkout state, subprocesses and network.
//! callers/tests: launcher workflow query tests and the named Python cases below.
//! verification: ordered replies, bounded reads, unsupported input and fallback.
use super::WorkflowQueryProcess;
use crate::smoke_workspace::SmokeWorkspace;
use serde_json::{json, Value};
use std::fs;

fn query(operation: &str, payload: Value) -> Option<Value> {
    WorkflowQueryProcess::dispatch(operation, || Some(payload))
}

#[test]
fn manifest_resolution_prioritizes_missing_over_search_results() {
    let op = "doc-manifest-resolution";
    for (backend, seeded, status) in [
        ("not-run", true, "not_searched"),
        ("owner-lookup", false, "resolved"),
        ("fixed-route", false, "resolved"),
        ("deterministic-route", false, "resolved"),
        ("wikimap", false, "no_matches"),
        ("legacy", true, "resolved"),
    ] {
        let mut input = json!({"backend":backend,"seeded":seeded,"missing":false});
        let result = query(op, input.clone()).unwrap();
        assert_eq!(result["status"], status);
        assert_eq!(result["terminal"], true);
        input["missing"] = json!(true);
        assert_eq!(
            query(op, input),
            Some(json!({"status":"invalid_manifest","terminal":true,
                "reason":"Route references missing document paths."}))
        );
    }
    assert!(query(op, json!({"backend":"legacy","missing":0,"seeded":true})).is_none());
    assert!(query(op, json!({"backend":"new","missing":false,"seeded":true})).is_none());
}

fn scratch() -> SmokeWorkspace {
    SmokeWorkspace::allocate(&std::env::temp_dir().canonicalize().unwrap()).unwrap()
}

#[test]
fn path_inventory_counts_files_without_following_or_counting_directories() {
    let workspace = scratch();
    let root = workspace.path();
    fs::create_dir(root.join("folder.json")).unwrap();
    fs::write(root.join("one.json"), "").unwrap();
    fs::write(root.join("other.rs"), "").unwrap();
    let mut input = json!({"root":root,"patterns":["*.json"],"recursive":false,
                            "exclude":[],"projection":"json_file_count"});
    assert_eq!(
        query("path-inventory", input.clone()),
        Some(json!({"count":1}))
    );
    let mut names = input.clone();
    names["projection"] = json!("regular_files");
    assert_eq!(query("path-inventory", names.clone()), None);
    names["patterns"] = json!(["*"]);
    assert_eq!(
        query("path-inventory", names.clone()),
        Some(json!({"paths":["one.json","other.rs"], "count":2}))
    );
    std::os::unix::fs::symlink("one.json", root.join("link.json")).unwrap();
    assert_eq!(query("path-inventory", input.clone()), None);
    assert_eq!(query("path-inventory", names), None);
    input["recursive"] = json!(true);
    assert_eq!(query("path-inventory", input), None);
}

#[test]
fn path_inventory_groups_hq_markers_only_in_the_selected_queue() {
    let workspace = scratch();
    let root = workspace.path();
    for name in [
        "subreq-z.json",
        "subreq-a.processed.json",
        "subreq-a.json",
        "delreq-b.json",
    ] {
        fs::write(root.join(name), "").unwrap();
    }
    let mut input = json!({"root":root,"patterns":["subreq-*.json"],"recursive":false,
                            "exclude":[],"projection":"request_stems"});
    assert_eq!(
        query("path-inventory", input.clone()),
        Some(json!({"count":2,"stems":["subreq-a","subreq-z"]}))
    );
    input["patterns"] = json!(["*.json"]);
    assert_eq!(query("path-inventory", input), None);
}

#[test]
fn path_inventory_keeps_component_order_and_never_follows_links() {
    let workspace = scratch();
    let root = workspace.path();
    for folder in ["a", "a/.git", "folder.md"] {
        fs::create_dir(root.join(folder)).unwrap();
    }
    for name in ["a/z.md", "a.md", ".hidden.md", "a/.git/no.md", "page.tsx"] {
        fs::write(root.join(name), "").unwrap();
    }
    std::os::unix::fs::symlink(root.join("a"), root.join("linked")).unwrap();
    let input = json!({"root":root,"patterns":["*.md","page.tsx","a.md"],
                       "recursive":true,"exclude":[".git"]});
    assert_eq!(
        query("path-inventory", input),
        Some(json!({"count":5,"paths":[".hidden.md","a/z.md","a.md","folder.md","page.tsx"]}))
    );
}

#[test]
fn path_inventory_flat_batch_declines_invalid_patterns_and_missing_roots() {
    let workspace = scratch();
    let root = workspace.path();
    fs::create_dir(root.join("sub")).unwrap();
    for name in ["sub/id-x.json", "id-.json", "id-y.json", "other.json"] {
        fs::write(root.join(name), "").unwrap();
    }
    let op = "path-inventory";
    let mut input = json!({"root":root,"patterns":["id-*.json"],"recursive":false,"exclude":[]});
    assert_eq!(
        query(op, input.clone()),
        Some(json!({"count":2,"paths":["id-.json","id-y.json"]}))
    );
    for pattern in ["../*", "**", "x?y", "a[b]", ""] {
        input["patterns"] = json!([pattern]);
        assert!(query(op, input.clone()).is_none());
    }
    input["patterns"] = json!(["*"]);
    input["root"] = json!(root.join("absent"));
    assert!(query(op, input).is_none());
}

// test_cache_miss_delegates_read_normalization_hash_and_vote_once
#[test]
fn entrypoint_corpus_normalizes_and_votes_once() {
    let workspace = scratch();
    let root = workspace.path();
    let paths: Vec<_> = (0..21)
        .map(|i| format!("common/skills/{i}/SKILL.md"))
        .collect();
    for name in &paths {
        let path = root.join(name);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(
            path,
            format!("---\nname: {name}\n---\n# {name}\n Template "),
        )
        .unwrap();
    }
    let last = root.join(&paths[20]);
    fs::write(&last, "").unwrap();
    let digest = "5cde0f1298f41f7d1c8b907a36992a7a513225a2615bd6e307bf1a9149b06b40";
    let mut rows = vec![json!(digest); 20];
    rows.push(Value::Null);
    let op = "doc-entrypoint-corpus";
    let input = json!({"root":root, "paths":paths, "minimum":20});
    assert_eq!(
        query(op, input.clone()),
        Some(json!({"digests":rows, "winner":digest}))
    );
    fs::write(last, "# Title\n내용").unwrap();
    rows[20] = json!(false);
    assert_eq!(
        query(op, input),
        Some(json!({"digests":rows, "winner":null}))
    );
    assert!(query(op, json!({"root":root, "paths":["skills/../SKILL.md"]})).is_none());
}

// test_offline_scanner_passes_admitted_files_and_reopens_only_declined_rows
#[test]
fn offline_files_keep_declines_in_source_order() {
    let workspace = scratch();
    let root = workspace.path();
    fs::write(root.join("a.md"), "# A\r\nAlpha").unwrap();
    fs::write(root.join("c.md"), "# C\nGamma").unwrap();
    let op = "extract-offline-files";
    let input = json!({"root":root, "paths":["a.md","b.md","c.md"]});
    assert_eq!(
        query(op, input.clone()),
        Some(json!({
            "fields":[["A","","Alpha"], null, ["C","","Gamma"]]
        }))
    );
    fs::write(root.join("b.md"), b"Body\xff").unwrap();
    assert_eq!(query(op, input), Some(json!({"fields":[null,null,null]})));
    assert!(query(op, json!({"root":root, "paths":["../outside.md"]})).is_none());
    assert!(
        WorkflowQueryProcess::dispatch("extract-offline-file", || panic!("read stdin")).is_none()
    );
}

// test_mixed_decode_prefix_only_reopens_declined_rows
#[test]
fn offline_decode_failure_reserves_bytes_and_keeps_neighbor_scores() {
    let workspace = scratch();
    let root = workspace.path();
    let first = "# X\r\n## X";
    let last = "# Y\rx";
    fs::write(root.join("a.md"), first).unwrap();
    fs::write(
        root.join("b.md"),
        vec![0xff; 128 * 1024 - first.len() - last.len()],
    )
    .unwrap();
    fs::write(root.join("c.md"), last).unwrap();
    fs::write(root.join("d.md"), "# X").unwrap();
    std::os::unix::fs::symlink("a.md", root.join("link.md")).unwrap();
    let mut input = json!({
        "root":root, "allow_prefix":true,
        "paths":["a.md","b.md","link.md","c.md","d.md"],
        "scoring":{"raw":[["x"],2], "expanded":[[],1],
                   "metadata":[["",1],["",2],["",3],["",4],["",5]]}
    });
    let op = "extract-offline-files";
    assert_eq!(
        query(op, input.clone()),
        Some(json!({"scored":[["X",11],null,null,["Y",6]],"consumed":4}))
    );
    input.as_object_mut().unwrap().remove("allow_prefix");
    assert_eq!(
        query(op, input),
        Some(json!({"scored":[null,null,null,null,null]}))
    );
}

// test_file_score_prefix_consumes_only_confirmed_paths_and_rebuilds_metadata
#[test]
fn offline_scoring_splits_on_raw_bytes_and_isolates_unreadable_positions() {
    let workspace = scratch();
    let root = workspace.path();
    let budget = 128 * 1024;
    fs::write(root.join("huge.md"), vec![b'x'; budget + 1]).unwrap();
    fs::write(root.join("full.md"), "\r\n".repeat(budget / 2)).unwrap();
    fs::write(root.join("next.md"), "# X").unwrap();
    let op = "extract-offline-files";
    let mut input = json!({
        "root": root, "allow_prefix": true,
        "paths": ["huge.md", "missing.md", "full.md", "next.md"],
        "scoring": {"raw": [["x"], 2], "expanded": [[], 1],
                    "metadata": [["", 0], ["", 0], ["", 4], ["", 5]]}
    });
    assert_eq!(
        query(op, input.clone()),
        Some(json!({"scored": [null, null, ["", 4]], "consumed": 3}))
    );
    input["paths"] = json!(["next.md"]);
    input["scoring"]["metadata"] = json!([["", 5]]);
    assert_eq!(
        query(op, input.clone()),
        Some(json!({"scored": [["X", 11]]}))
    );
    input["allow_prefix"] = json!(1);
    assert!(query(op, input.clone()).is_none());
    input["allow_prefix"] = json!(true);
    input["paths"] = json!(["../escape.md"]);
    assert!(query(op, input).is_none());
}

// test_decline_or_invalid_candidates_preserve_scan_order_and_boundaries
#[test]
fn project_candidates_skip_nested_repos_dependencies_and_deep_files() {
    let workspace = scratch();
    let root = workspace.path();
    for name in [
        "z.js",
        "src/z.js",
        "src/a.js",
        "project/.git",
        "project/nested.js",
        ".cache/a.js",
        "node_modules/a.js",
        "src/1/2/3/4/too-deep.js",
    ] {
        let path = root.join(name);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, "three").unwrap();
    }
    let op = "project-signal-candidates";
    let mut input = json!({"root":root, "patterns":["*.js"], "skip_dirs":["node_modules"],
        "max_depth":4, "max_files":80});
    assert_eq!(
        query(op, input.clone()),
        Some(json!({"paths":["z.js","src/a.js","src/z.js"]}))
    );
    input["patterns"] = json!(["**/*.js"]);
    assert!(query(op, input).is_none());
}

// test_nested_kmp_uses_rust_result_and_falls_back_on_decline
#[test]
fn kmp_layout_observes_only_bounded_nested_modules() {
    let workspace = scratch();
    let root = workspace.path();
    let op = "kmp-project-nested-layout";
    let input = json!({"root":root});
    fs::create_dir_all(root.join("shared/a/b/c/d/e/src/commonMain")).unwrap();
    assert_eq!(query(op, input.clone()), Some(json!({"found":false})));
    fs::create_dir_all(root.join("shared/feature/core/src/commonMain")).unwrap();
    assert_eq!(query(op, input), Some(json!({"found":true})));
    assert!(query(op, json!({"root":"relative"})).is_none());
}

// test_node_validator_uses_guarded_probe_contracts_with_fallback
#[test]
fn anatomy_batch_preserves_body_offsets_and_contracts() {
    let op = "guidance-node-anatomy-batch";
    let header = "---\nuse_when: editing\nskip_when: no target\n---\n\n";
    let body = "# Node\n\n## Rules\n\n- One rule.\n\n## Verification\n\n- Run a check.\n";
    let input = json!({"nodes":["# Node\n", format!("{header}{body}")]});
    assert_eq!(
        query(op, input),
        Some(json!({"rows":[
            [0, {"use_when":false,"skip_when":false,"verification":false,"body_lines":1}],
            [header.len(), {"use_when":true,"skip_when":true,"verification":true,"body_lines":9}]
        ]}))
    );
    assert!(query(op, json!({"nodes":[body,"한글"]})).is_none());
}

// test_requires_and_refines_cycle_is_reported_once
#[test]
fn dependency_cycle_is_rotated_and_reported_once() {
    let op = "guidance-node-cycles";
    let input = json!({"edges":{"a":["c"], "b":["c","c"], "c":["b"]}});
    assert_eq!(query(op, input), Some(json!({"cycles":[["b","c"]]})));
    assert!(query(op, json!({"edges":{"a":["b",false]}})).is_none());
}

// test_required_projection_sends_only_admitted_relation_flags
#[test]
fn required_rows_retain_promoting_ordinals() {
    let op = "doc-graph-required-rows";
    let input = json!({"promoting":[true,false,true,true]});
    assert_eq!(query(op, input), Some(json!({"rows":[0,2,3]})));
    assert!(query(op, json!({"promoting":[true,1]})).is_none());
}

// test_expanded_docs_keep_first_occurrence_with_exact_fallback
#[test]
fn expanded_docs_keep_first_encounter_order() {
    let op = "doc-first-seen";
    let input = json!({"ids":[1,0,0,1,0]});
    assert_eq!(query(op, input), Some(json!({"ids":[1,0]})));
    assert!(query(op, json!({"ids":[0,2]})).is_none());
}

// test_surface_doc_set_transport_preserves_unknown_order_and_document_order
#[test]
fn missing_doc_sets_retain_duplicate_positions() {
    let op = "surface-doc-set-refs";
    let input = json!({"defined":["known"], "references":["missing","known","missing"]});
    assert_eq!(query(op, input), Some(json!({"unknown":[0,2]})));
    assert!(query(op, json!({"defined":[], "references":["missing",null]})).is_none());
}

// test_reading_budget_transport_preserves_boundary_and_order
#[test]
fn reading_budget_reports_stable_ties_at_the_limit() {
    let op = "doc-reading-budget";
    assert_eq!(
        query(op, json!({"sizes":[99999]})),
        Some(json!({"total":99999,"order":[]}))
    );
    assert_eq!(
        query(op, json!({"sizes":[25000,50000,25000]})),
        Some(json!({"total":100000,"order":[1,0,2]}))
    );
    assert!(query(op, json!({"sizes":[50000,-1]})).is_none());
}
