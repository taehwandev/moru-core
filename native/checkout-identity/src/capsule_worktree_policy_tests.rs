use super::*;
use serde_json::json;

#[test]
fn parses_porcelain_v2_renames_scopes_and_dirty_submodules() {
    let parsed = CapsuleWorktreePolicy::probe(&json!({
        "mode": "parse_porcelain_v2",
        "records": [
            "? src/new.py",
            "? renders/frame.png",
            "2 R. N... 100644 100644 100644 aaa bbb R100 moved.txt",
            "orig.txt",
            "1 MM N... 100644 100644 100644 aaa bbb src/mod.py",
        ],
        "excluded_path": Value::Null,
        "paths": ["src/"],
        "max_files": 5000,
        "is_unborn_head": false,
    }))
    .unwrap();
    assert_eq!(parsed["dirty_submodule"], json!(false));
    let entries = parsed["entries"].as_array().unwrap();
    assert_eq!(entries.len(), 5);
    assert_eq!(entries[0]["in_scope"], json!(true));
    assert_eq!(entries[1]["in_scope"], json!(false));
    assert_eq!(entries[3]["path"], json!("orig.txt"));
    assert_eq!(entries[3]["added_like"], json!(false));
    assert_eq!(entries[4]["partial_status"], json!(true));

    let dirty = CapsuleWorktreePolicy::probe(&json!({
        "mode": "parse_porcelain_v2",
        "records": ["1 .M S.M. 160000 160000 160000 aaa bbb submod"],
        "excluded_path": Value::Null,
        "paths": Value::Null,
        "max_files": 5000,
        "is_unborn_head": false,
    }))
    .unwrap();
    assert_eq!(dirty["dirty_submodule"], json!(true));
}

#[test]
fn detects_initial_staged_budget_on_unborn_head() {
    let parsed = CapsuleWorktreePolicy::probe(&json!({
        "mode": "parse_porcelain_v2",
        "records": [
            "1 A. N... 000000 100644 100644 000 aaa a.txt",
            "1 A. N... 000000 100644 100644 000 bbb b.txt",
        ],
        "excluded_path": Value::Null,
        "paths": Value::Null,
        "max_files": 1,
        "is_unborn_head": true,
    }))
    .unwrap();
    assert_eq!(parsed["initial_staged_budget"], json!(true));
}
