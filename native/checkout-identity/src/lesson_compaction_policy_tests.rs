use super::*;

#[test]
fn validate_report_enforces_safe_names_and_removed_count() {
    let ok = LessonCompactionPolicy::probe(
        "lesson-compaction-validate-report",
        &json!({
            "mode": "apply_report",
            "native": {
                "output": "inbox: /tmp/lessons/inbox\n",
                "folds": [["abc", ["1-abc.json", "2-abc.json"]]],
                "stale": ["abc"],
                "removed": 1,
            }
        }),
    )
    .unwrap();
    assert_eq!(ok["valid"], json!(true));
    assert_eq!(ok["removed"], json!(1));

    for bad_native in [
        json!({
            "output": "x\n",
            "folds": [["abc", ["../outside.json"]]],
            "stale": [],
            "removed": 0,
        }),
        json!({
            "output": "x\n",
            "folds": [["abc", ["1-abc.json", "2-abc.json"]]],
            "stale": [],
            "removed": 2,
        }),
        json!({
            "output": "x\n",
            "folds": [["abc", []]],
            "stale": [],
            "removed": 0,
        }),
        json!({
            "output": "x\n",
            "folds": [],
            "stale": [123],
            "removed": 0,
        }),
        json!({
            "output": "x\n",
            "folds": [],
            "stale": [],
            "removed": true,
        }),
    ] {
        let reply = LessonCompactionPolicy::probe(
            "lesson-compaction-validate-report",
            &json!({"mode": "apply_report", "native": bad_native}),
        )
        .unwrap();
        assert_eq!(reply["valid"], json!(false), "{bad_native}");
    }
}

#[test]
fn validate_resume_guards_inbox_suffix_counts_and_fold_paths() {
    let ok = LessonCompactionPolicy::probe(
        "lesson-compaction-validate-resume",
        &json!({
            "job": {
                "inbox": "/tmp/state/lessons/inbox",
                "folds": [["b", ["old-b.json"]]],
                "stale": ["a"],
                "written": 1,
                "marked": 0,
                "removed": 1,
                "micros": 1_700_000_000_000_000i64,
            }
        }),
    )
    .unwrap();
    assert_eq!(ok, json!({"valid": true, "has_folds": true}));

    let bad_inbox = LessonCompactionPolicy::probe(
        "lesson-compaction-validate-resume",
        &json!({
            "job": {
                "inbox": "relative/lessons/inbox",
                "folds": null,
                "stale": [],
                "written": 0,
                "marked": 0,
                "removed": 0,
                "micros": 0,
            }
        }),
    )
    .unwrap();
    assert_eq!(bad_inbox["valid"], json!(false));
    assert_eq!(bad_inbox["error"], json!("invalid compaction continuation"));

    let bad_paths = LessonCompactionPolicy::probe(
        "lesson-compaction-validate-resume",
        &json!({
            "job": {
                "inbox": "/tmp/state/lessons/inbox/",
                "folds": [["b", ["sub/old-b.json"]]],
                "stale": [],
                "written": 0,
                "marked": 0,
                "removed": 0,
                "micros": 0,
            }
        }),
    )
    .unwrap();
    assert_eq!(bad_paths["valid"], json!(false));
    assert_eq!(
        bad_paths["error"],
        json!("invalid compaction continuation paths")
    );
}

#[test]
fn format_report_and_write_receipt_preserve_order_caps_and_bounds() {
    let report = LessonCompactionPolicy::probe(
        "lesson-compaction-format-report",
        &json!({
            "inbox": "/tmp/lessons/inbox",
            "records": 8,
            "lessons": 3,
            "unreadable_names": ["b0.json", "b1.json", "b2.json", "b3.json", "b4.json", "b5.json"],
            "folds": [
                {"lesson_id": "a", "file_count": 2, "occurrence_count": "2"},
                {"lesson_id": "b", "file_count": 3, "occurrence_count": "1000000000000000000000"},
            ],
            "stale_count": 1,
            "apply": false,
        }),
    )
    .unwrap();
    assert_eq!(report["removed"], json!(3));
    let out = report["output"].as_str().unwrap();
    assert!(out.contains("unreadable, left untouched: 6\n"));
    assert!(!out.contains("b5.json"));
    assert!(out.contains("    b: 3 files -> 1, occurrences 1000000000000000000000\n"));
    assert!(out.ends_with("nothing written; pass --apply to fold\n"));

    let batch_bad = LessonCompactionPolicy::probe(
        "lesson-compaction-write-receipt",
        &json!({
            "kind": "batch",
            "receipt": {"processed": 2, "changed": 3},
            "chunk_len": 2,
        }),
    )
    .unwrap();
    assert_eq!(batch_bad["valid"], json!(false));

    let single_bool_err = LessonCompactionPolicy::probe(
        "lesson-compaction-write-receipt",
        &json!({
            "kind": "single",
            "receipt": {"written": 1},
            "field": "written",
        }),
    )
    .unwrap();
    assert_eq!(single_bool_err["valid"], json!(false));
}
