//! owner: Organization inventory report text; allowed imports: serde JSON;
//! forbidden imports: filesystem, network, subprocess and binding resolution;
//! callers/tests: completion probe; verification: inventory report fixtures.
use serde_json::{json, Value};

pub(super) fn org_status(input: &Value) -> Option<Value> {
    let rows = input.get("rows")?.as_array()?;
    let mut lines = Vec::new();
    if rows.is_empty() {
        let registry = input["registry"].as_str()?;
        lines.push(format!("No organization guides registered ({registry})."));
    }
    for row in rows {
        let id = row["id"].as_str()?;
        let root = row["root"].as_str()?;
        let head = row["head"].as_str()?;
        let commit = if head.is_empty() {
            "unreadable".to_owned()
        } else {
            head.chars().take(12).collect()
        };
        let state = if row["clean"].as_bool()? {
            "clean"
        } else {
            "uncommitted changes"
        };
        let patterns = row["match"].as_str()?;
        lines.push(format!(
            "- {id}: {root} commit {commit} ({state}); match {patterns}"
        ));
    }
    if let Some(project) = input["project"].as_object() {
        let path = project["path"].as_str()?;
        let binding = match project["binding"].as_object() {
            Some(binding) => format!(
                "bound to `{}` by {}",
                binding["id"].as_str()?,
                binding["source"].as_str()?
            ),
            None => "no organization guide".to_owned(),
        };
        lines.push(format!("Project {path}: {binding}"));
    }
    Some(json!({"text": lines.join("\n")}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn org_inventory_keeps_order_and_binding() {
        let input = json!({
            "rows": [
                {"id": "b", "root": "/B", "head": "", "clean": false, "match": "pin only"},
                {"id": "a", "root": "/A", "head": "123456789abcde", "clean": true, "match": "['host/*']"}
            ],
            "project": {"path": ".", "binding": {"id": "a", "source": "pin"}}
        });
        assert_eq!(
            org_status(&input).unwrap()["text"],
            "- b: /B commit unreadable (uncommitted changes); match pin only\n\
             - a: /A commit 123456789abc (clean); match ['host/*']\n\
             Project .: bound to `a` by pin"
        );
        assert_eq!(
            org_status(&json!({"rows": [], "registry": "/orgs.json"})).unwrap()["text"],
            "No organization guides registered (/orgs.json)."
        );
    }
}
