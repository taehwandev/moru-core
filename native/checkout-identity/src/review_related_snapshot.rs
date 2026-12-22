//! owner: bounded review response for an already guarded related source;
//! allowed imports: parent reply budget and serde_json;
//! forbidden imports: filesystem, Git, subprocess and admission decisions;
//! callers/tests: ReviewPacketGuardLoad and AssemblyTests;
//! verification: pinned head, role projection, fallback and reply size.
use super::MAX_REPLY_BYTES;
use serde_json::{json, Value};

/// Secondary sources are never diffed. Never return the baseline body,
/// or either body for findings, even if both fit the reply budget.
pub(super) fn related(label: &str, head: Option<&str>, mut item: Value) -> Option<Value> {
    if !item.get("reason")?.is_null()
        || !matches!(
            item.get("entry")?.get("status")?.as_str()?,
            "modified" | "unchanged" | "added"
        )
    {
        return None;
    }
    let mut reply = json!({"entry": item["entry"].take(), "head": head});
    match label {
        "local contract" => reply["current"] = item["current"].take(),
        "finding" => (),
        _ => return None,
    }
    (serde_json::to_vec(&reply).ok()?.len() <= MAX_REPLY_BYTES).then_some(reply)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn related_sources_apply_the_budget_after_discarding_unused_bodies() {
        let entry = json!({"path":"a.py","status":"added"});
        let mut item = json!({"entry":entry,"reason":null,"previous":"old","current":"new"});
        assert_eq!(
            related("local contract", None, item.clone()),
            Some(json!({"entry":entry,"current":"new","head":null}))
        );
        item["current"] = json!("\u{1}".repeat(MAX_REPLY_BYTES / 6));
        assert!(related("local contract", None, item.clone()).is_none());
        assert_eq!(
            related("finding", Some("base"), item.clone()),
            Some(json!({"entry":entry,"head":"base"}))
        );
        item["reason"] = json!("source_line_budget");
        assert!(related("local contract", None, item).is_none());
    }
}
