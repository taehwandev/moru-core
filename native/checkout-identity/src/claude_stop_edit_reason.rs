//! owner: Claude Stop unverified edit guidance; allowed imports: std and serde_json;
//! forbidden imports: filesystem, environment and processes;
//! callers/tests: completion_process and test_claude_stop_gate;
//! verification: focused Stop gate tests and rustfmt.
use serde_json::{json, Value};

fn quote(word: &str) -> Option<String> {
    if word.is_empty() || word.len() > 4096 || word.contains('\0') {
        return None;
    }
    // Match shlex.quote's ASCII safe set, including for non-ASCII paths.
    if word
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || b"_@%+=:,./-".contains(&b))
    {
        return Some(word.to_owned());
    }
    Some(format!("'{}'", word.replace('\'', "'\"'\"'")))
}

pub(super) fn project(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 2 {
        return None;
    }
    let launcher = quote(payload.get("launcher")?.as_str()?)?;
    let root = quote(payload.get("root")?.as_str()?)?;
    let reason = format!(
        "Moru Core: unverified edits. Record tests and review, then run `{launcher} finish --project {root}`. \
         If blocked, begin your final answer with `NOT FINISHED:` and list the unverified checks."
    );
    Some(json!({"reason": reason}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shell_words() {
        assert_eq!(quote("/a_b-1").as_deref(), Some("/a_b-1"));
        assert_eq!(quote("a'b").as_deref(), Some("'a'\"'\"'b'"));
        assert_eq!(quote("한 $x").as_deref(), Some("'한 $x'"));
        assert_eq!(quote("a\0b"), None);
    }
}
