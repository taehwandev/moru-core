//! owner: MemoryStatus; allowed imports: std/JSON/MemorySource/MemoryTerms;
//! forbidden imports: writes, providers, lifecycle authority; callers/tests:
//! memory status probe; verification: cache/error ordering and source oracles.
use crate::{memory_source::MemorySource, memory_terms::MemoryTerms};
use serde_json::{json, Map, Value};
use std::collections::HashSet;

pub(crate) struct MemoryStatus;
impl MemoryStatus {
    pub(crate) fn evaluate(payload: &Value) -> Option<Value> {
        let sizes = payload.get("sizes");
        let unchanged_only = payload.get("unchanged_only");
        if payload.as_object()?.len()
            != 6 + usize::from(sizes.is_some()) + usize::from(unchanged_only.is_some())
            || unchanged_only.is_some_and(|v| sizes.is_none() || v.as_bool() != Some(true))
            || payload.get("unicode")?.as_str()? != MemoryTerms::version()
            || payload.get("stdin_eof")?.as_bool()? != true
            || payload.get("encoding")?.as_str()? != "utf-8"
        {
            return None;
        }
        let root = payload.get("root")?.as_str()?;
        let files = payload.get("files")?.as_array()?;
        let cache = payload.get("blobs")?.as_object()?;
        if !(1..=16).contains(&files.len())
            || !files.iter().all(|item| {
                item.as_object().is_some_and(|m| m.len() == 2)
                    && item.get("path").is_some_and(Value::is_string)
                    && item.get("blob").is_some_and(Value::is_string)
            })
            || !cache.iter().all(|(path, blob)| {
                blob.is_string() && files.iter().any(|f| f["path"].as_str() == Some(path))
            })
        {
            return None;
        }
        let groups = if let Some(sizes) = sizes {
            // Bound the full batch to the original probe's four Git reads.
            let pending: HashSet<_> = files
                .iter()
                .filter_map(|file| file["path"].as_str())
                .filter(|path| !cache.contains_key(*path))
                .collect();
            if pending.len() > 4 {
                return None;
            }
            Some(Self::groups(files, sizes)?)
        } else if files.len() <= 4 {
            None
        } else {
            return None;
        };
        let mut added = Map::new();
        for file in files {
            let path = file["path"].as_str()?;
            if cache.contains_key(path) || added.contains_key(path) {
                continue;
            }
            let request = json!({"unicode":payload["unicode"],"root":root,"path":path,
                "tracked":false,"stdin_eof":true,"encoding":"utf-8"});
            let Some(result) = MemorySource::evaluate(&request) else {
                // The original loop resumes after completed hashes, preserving
                // its prefix cache and never replaying an earlier file query.
                return Some(json!({"blobs":added,"result":null}));
            };
            if let Some(error) = result.get("decode_error") {
                return Some(json!({"blobs":added,"decode_error":error}));
            }
            let blob = result.get("blob")?.as_str()?;
            added.insert(path.to_owned(), json!(blob));
        }
        let result = match groups {
            Some(rows) => Value::Array(
                rows.into_iter()
                    .map(|row| Self::aggregate(row, cache, &added, unchanged_only.is_some()))
                    .collect::<Option<_>>()?,
            ),
            None => Self::aggregate(files, cache, &added, false)?,
        };
        Some(json!({"blobs":added,"result":result}))
    }

    fn groups<'a>(mut files: &'a [Value], sizes: &Value) -> Option<Vec<&'a [Value]>> {
        let sizes = sizes.as_array()?;
        if !(2..=4).contains(&sizes.len()) {
            return None;
        }
        let mut groups = Vec::new();
        for size in sizes {
            let len = usize::try_from(size.as_u64()?).ok()?;
            if !(1..=4).contains(&len) || len > files.len() {
                return None;
            }
            let (row, rest) = files.split_at(len);
            groups.push(row);
            files = rest;
        }
        files.is_empty().then_some(groups)
    }

    fn aggregate(
        files: &[Value],
        cache: &Map<String, Value>,
        added: &Map<String, Value>,
        unchanged_only: bool,
    ) -> Option<Value> {
        let mut unavailable = false;
        let mut changed = false;
        let mut unverified = Vec::new();
        for file in files {
            let path = file["path"].as_str()?;
            let blob = cache.get(path).or_else(|| added.get(path))?.as_str()?;
            if blob.is_empty() || blob != file["blob"].as_str()? {
                // Analysis needs every hash in the cache but no warning payload.
                if unchanged_only {
                    return Some(Value::Bool(false));
                }
                unavailable |= blob.is_empty();
                changed |= !blob.is_empty();
                unverified.push(path);
            }
        }
        if unchanged_only {
            return Some(Value::Bool(true));
        }
        let status = if changed {
            "changed"
        } else if unavailable {
            "unavailable"
        } else {
            "unchanged"
        };
        Some(if status == "unchanged" {
            json!({"source_status":status})
        } else {
            json!({"source_status":status,"unverified_sources":unverified,
                "warning":format!("Source evidence {status} — verify before use")})
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn payload(files: Value, blobs: Value) -> Value {
        json!({"unicode":MemoryTerms::version(),"root":"/unused-cached-root",
            "files":files,"blobs":blobs,"stdin_eof":true,"encoding":"utf-8"})
    }

    #[test]
    fn borrowed_cache_and_fresh_hashes_keep_warning_order_and_require_all_paths() {
        let files = json!([{"path":"a","blob":"old"},{"path":"b","blob":"old"},
            {"path":"a","blob":"old"}]);
        let rows = files.as_array().unwrap();
        let cache = json!({"a":""});
        let cache = cache.as_object().unwrap();
        assert!(MemoryStatus::aggregate(rows, cache, &Map::new(), false).is_none());
        let added = json!({"b":"new"});
        let result =
            MemoryStatus::aggregate(rows, cache, added.as_object().unwrap(), false).unwrap();
        assert_eq!(result["source_status"], "changed");
        assert_eq!(result["unverified_sources"], json!(["a", "b", "a"]));
        assert!(!cache.contains_key("b"));
    }

    #[test]
    fn analysis_batches_return_only_freshness_for_each_source_group() {
        let files = json!([{"path":"a","blob":"now"},{"path":"a","blob":"old"},
            {"path":"b","blob":"expected"},{"path":"a","blob":"now"}]);
        let mut request = payload(files, json!({"a":"now","b":""}));
        request["unchanged_only"] = json!(true);
        assert!(MemoryStatus::evaluate(&request).is_none());
        request["sizes"] = json!([1, 1, 2]);
        assert_eq!(
            MemoryStatus::evaluate(&request),
            Some(json!({"blobs":{}, "result":[true,false,false]}))
        );
        for bad in [json!(false), json!(1), Value::Null] {
            request["unchanged_only"] = bad;
            assert!(MemoryStatus::evaluate(&request).is_none());
        }
    }

    #[test]
    fn repeated_paths_keep_independent_expected_blobs_in_a_batch() {
        let files = json!([{"path":"a","blob":"now"},{"path":"a","blob":"old"},
            {"path":"b","blob":"expected"}]);
        let mut request = payload(files, json!({"a":"now","b":""}));
        request["sizes"] = json!([1, 1, 1]);
        let result = MemoryStatus::evaluate(&request).unwrap();
        assert_eq!(result["result"][0]["source_status"], "unchanged");
        assert_eq!(result["result"][1]["source_status"], "changed");
        assert_eq!(result["result"][2]["source_status"], "unavailable");
        request["sizes"] = json!([1, 1]);
        assert!(MemoryStatus::evaluate(&request).is_none());
    }

    #[test]
    fn changed_precedence_preserves_duplicate_warning_order() {
        let files = json!([{"path":"a","blob":"old"},{"path":"b","blob":"old"},
            {"path":"a","blob":"new"},{"path":"a","blob":"old"}]);
        let result = MemoryStatus::evaluate(&payload(files, json!({"a":"new","b":""}))).unwrap();
        assert_eq!(
            result,
            json!({"blobs":{},"result":{"source_status":"changed",
            "unverified_sources":["a","b","a"],"warning":"Source evidence changed — verify before use"}})
        );
    }

    #[test]
    fn unchanged_and_unavailable_use_existing_cache_without_git() {
        let files = json!([{"path":"a","blob":"expected"}]);
        assert_eq!(
            MemoryStatus::evaluate(&payload(files.clone(), json!({"a":"expected"}))),
            Some(json!({"blobs":{},"result":{"source_status":"unchanged"}}))
        );
        assert_eq!(
            MemoryStatus::evaluate(&payload(files, json!({"a":""}))),
            Some(json!({"blobs":{},"result":{"source_status":"unavailable",
                "unverified_sources":["a"],"warning":"Source evidence unavailable — verify before use"}}))
        );
    }

    #[test]
    fn closed_schema_and_profiles_decline_before_work() {
        let base = payload(json!([{"path":"a","blob":"old"}]), json!({"a":"new"}));
        for (field, value) in [
            ("extra", json!(true)),
            ("unicode", json!("unknown")),
            ("stdin_eof", json!(1)),
            ("encoding", json!("ascii")),
            ("files", json!([])),
            ("blobs", json!({"foreign":"new"})),
            ("blobs", json!({"a":1})),
        ] {
            let mut invalid = base.clone();
            invalid[field] = value;
            assert!(MemoryStatus::evaluate(&invalid).is_none(), "{field}");
        }
    }

    #[test]
    fn batch_keeps_row_boundaries_and_shared_evidence() {
        let mut request = payload(
            json!([{"path":"a","blob":"now"},{"path":"b","blob":"old"},
                   {"path":"a","blob":"old"},{"path":"b","blob":"old"}]),
            json!({"a":"now","b":""}),
        );
        request["sizes"] = json!([1, 2, 1]);
        let rows = MemoryStatus::evaluate(&request).unwrap();
        assert_eq!(rows["blobs"], json!({}));
        assert_eq!(rows["result"][0], json!({"source_status":"unchanged"}));
        assert_eq!(rows["result"][1]["source_status"], "changed");
        assert_eq!(rows["result"][1]["unverified_sources"], json!(["b", "a"]));
        assert_eq!(rows["result"][2]["source_status"], "unavailable");
    }

    #[test]
    fn batch_declines_invalid_partitions_and_excess_hashes() {
        let files = json!([{"path":"a","blob":"x"},{"path":"b","blob":"x"},
                          {"path":"c","blob":"x"},{"path":"d","blob":"x"},{"path":"e","blob":"x"}]);
        let mut request = payload(files, json!({"a":"x","b":"x","c":"x","d":"x","e":"x"}));
        for sizes in json!([
            null,
            [5],
            [1, 1],
            [2, 4],
            [1, 1, 1, 1, 1],
            [0, 5],
            [true, 4]
        ])
        .as_array()
        .unwrap()
        {
            request["sizes"] = sizes.clone();
            assert!(MemoryStatus::evaluate(&request).is_none());
        }
        request["sizes"] = json!([2, 3]);
        assert!(MemoryStatus::evaluate(&request).is_some());
        request["blobs"] = json!({});
        assert!(MemoryStatus::evaluate(&request).is_none());
    }
}
