//! owner: loop owned and verifier path enrollment; allowed imports: serde_json and std collections;
//! forbidden imports: filesystem, environment, execution and writes;
//! callers/tests: completion_process, agent_loop_inputs and test_agent_loop_inputs;
//! verification: lexical rejection, stable ordering, disjointness and fallback tests.
use serde_json::{json, Value};
use std::collections::BTreeSet;

// Lexical admission only. Python still checks the worktree root and each inode.
pub(super) fn input_paths(payload: &Value) -> Option<Value> {
    let obj = payload.as_object().filter(|obj| obj.len() == 2)?;
    let owned = literal_paths(obj.get("owned")?)?;
    let verifiers = literal_paths(obj.get("verifiers")?)?;
    if !owned.is_disjoint(&verifiers) {
        return None;
    }
    Some(json!({"owned": owned, "verifiers": verifiers}))
}

fn literal_paths(value: &Value) -> Option<BTreeSet<&str>> {
    let values = value.as_array()?;
    if !(1..=64).contains(&values.len()) {
        return None;
    }
    let mut paths = BTreeSet::new();
    for value in values {
        let path = value.as_str()?;
        if path.chars().count() > 4096
            || path
                .split('/')
                .any(|part| matches!(part, "" | "." | ".." | ".git" | ".moru"))
            || path.contains(['*', '?', '[', ']', '\\', '\0'])
            || !paths.insert(path)
        {
            return None;
        }
    }
    Some(paths)
}

#[test]
fn enrollment_sorts_and_declines_unsafe_scopes() {
    let mut packet = json!({"owned": ["한글", "a/b"], "verifiers": ["check"]});
    assert_eq!(
        input_paths(&packet),
        Some(json!({"owned": ["a/b", "한글"], "verifiers": ["check"]}))
    );
    for bad in [
        "", ".", "/x", "a//b", "./a", "a/", "../a", "x/.git/y", ".moru/x", "x*", "a\\b", "a\0b",
        "check", "a/b",
    ] {
        packet["owned"][0] = json!(bad);
        assert!(input_paths(&packet).is_none());
    }
    packet["owned"] = json!(["한".repeat(4096)]);
    assert!(input_paths(&packet).is_some());
    packet["owned"] = json!(["한".repeat(4097)]);
    assert!(input_paths(&packet).is_none());
}
