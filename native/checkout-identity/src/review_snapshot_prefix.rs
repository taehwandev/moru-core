//! owner: bounded ordered replies for already guarded review snapshots;
//! allowed imports: parent reply budget, serde_json and a supplied snapshot reader;
//! forbidden imports: Git, filesystem, process execution and disclosure policy;
//! callers/tests: ReviewPacketGuardLoad and AssemblyTests;
//! verification: repeated paths, exact reply limit, explicit decline and pinned baseline.
use super::MAX_REPLY_BYTES;
use serde_json::{json, Map, Value};

pub(super) fn collect(
    targets: &[(&str, &str)],
    head: Option<&str>,
    allow_prefix: bool,
    mut read: impl FnMut(&str) -> Result<Value, String>,
) -> Option<Value> {
    let mut loaded = Map::new();
    let mut remaining = MAX_REPLY_BYTES;
    for &(_, rel) in targets {
        if loaded.contains_key(rel) {
            continue;
        }
        let item = match read(rel) {
            Ok(item) => item,
            Err(error) => return Some(json!({"error":error})),
        };
        let size = serde_json::to_vec(&item).ok()?.len();
        let Some(next) = remaining.checked_sub(size) else {
            // Never return zero progress. The caller retries only the
            // unreported suffix, including this first overflowing file.
            if !allow_prefix || loaded.is_empty() {
                return None;
            }
            return Some(json!({"head":head, "consumed":loaded.len(), "loaded":loaded}));
        };
        remaining = next;
        loaded.insert(rel.to_owned(), item);
    }
    Some(json!({"head":head, "loaded":loaded}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn prefixes_count_unique_paths_and_stop_before_reading_the_tail() {
        let targets = [
            ("paths[0]", "a"),
            ("paths[1]", "b"),
            ("contexts[0]", "a"),
            ("contexts[1]", "c"),
            ("contexts[2]", "d"),
        ];
        let item = json!("x".repeat(MAX_REPLY_BYTES / 2 - 2));
        assert_eq!(
            serde_json::to_vec(&item).unwrap().len(),
            MAX_REPLY_BYTES / 2
        );
        let mut visits = Vec::new();
        let page = collect(&targets, Some("base"), true, |path| {
            visits.push(path.to_owned());
            Ok(item.clone())
        })
        .unwrap();
        assert_eq!(visits, ["a", "b", "c"]);
        assert_eq!(page["head"], "base");
        assert_eq!(page["consumed"], 2);
        assert_eq!(page["loaded"], json!({"a":item, "b":item}));
        assert!(collect(&targets, Some("base"), false, |_| Ok(item.clone())).is_none());
        let end = collect(&targets[3..], None, true, |_| Ok(item.clone())).unwrap();
        assert_eq!(end, json!({"head":null,"loaded":{"c":item,"d":item}}));
    }

    #[test]
    fn neither_a_read_refusal_nor_an_oversized_first_item_returns_progress() {
        let targets = [("paths[0]", "a"), ("paths[1]", "b")];
        assert!(collect(&targets, None, true, |_| Ok(json!(
            "x".repeat(MAX_REPLY_BYTES)
        )))
        .is_none());
        let result = collect(&targets, None, true, |path| {
            if path == "a" {
                Ok(json!({}))
            } else {
                Err("refused".to_string())
            }
        });
        assert_eq!(result, Some(json!({"error":"refused"})));
    }
}
