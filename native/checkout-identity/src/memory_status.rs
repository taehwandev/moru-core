//! owner: MemoryStatus; allowed imports: std/JSON/MemoryJson/MemorySource/MemoryTerms;
//! forbidden imports: writes, providers, lifecycle authority; callers/tests:
//! memory status probe; verification: cache/error ordering and source oracles.
use crate::{memory_json::MemoryJson, memory_source::MemorySource, memory_terms::MemoryTerms};
use serde_json::{json, Map, Value};
use std::collections::HashSet;

struct AnalysisBudget {
    slots: u64,
    used: u64,
    limit: u64,
    lengths: Vec<u64>,
}

impl AnalysisBudget {
    fn parse(value: &Value, count: usize) -> Option<Self> {
        let slots = value.get("slots")?.as_u64()?;
        let used = value.get("used")?.as_u64()?;
        let limit = value.get("limit")?.as_u64()?;
        let lengths = value.get("lengths")?.as_array()?;
        if value.as_object()?.len() != 4
            || slots == 0
            || used < 2
            || used > limit
            || lengths.len() != count
        {
            return None;
        }
        let lengths = lengths
            .iter()
            .map(|v| v.as_u64().filter(|n| *n > 0))
            .collect::<Option<Vec<_>>>()?;
        Some(Self {
            slots,
            used,
            limit,
            lengths,
        })
    }

    fn charge(&mut self, index: usize, fresh: bool) -> u64 {
        let separator = if self.used == 2 { 0 } else { 2 };
        if !fresh || self.lengths[index] > (self.limit - self.used).saturating_sub(separator) {
            return 0;
        }
        let size = self.lengths[index] + separator;
        self.used += size;
        self.slots -= 1;
        size
    }
}

// A warning can displace an otherwise eligible line. Prepared text stays
// in Python. Stop reading as soon as the last display slot is occupied.
struct ContextBudget {
    slots: usize,
    remaining: u64,
    lengths: Vec<u64>,
}

impl ContextBudget {
    fn parse(value: &Value, count: usize) -> Option<Self> {
        let lengths = value.get("lengths")?.as_array()?;
        let slots = value.get("slots");
        if value.as_object()?.len() != 2 + usize::from(slots.is_some()) || lengths.len() != count {
            return None;
        }
        let slots = match slots {
            Some(value) => {
                let n = usize::try_from(value.as_u64()?).ok()?;
                (1..count).contains(&n).then_some(n)?
            }
            None => count,
        };
        Some(Self {
            slots,
            remaining: value.get("remaining")?.as_u64()?,
            lengths: lengths
                .iter()
                .map(|n| n.as_u64().filter(|&n| n > 0))
                .collect::<Option<_>>()?,
        })
    }

    fn charge(&mut self, index: usize, status: &Value) -> Option<()> {
        // Replacing the final brace with ", " plus the status minus its
        // opening brace adds exactly the status JSON length, regardless of key order.
        let suffix = if status.as_object()?.is_empty() {
            0
        } else {
            MemoryJson::command_output(status)?.chars().count() as u64
        };
        let left = self.remaining.checked_sub(self.lengths[index])?;
        if let Some(rest) = left.checked_sub(suffix) {
            self.remaining = rest;
            self.slots = self.slots.checked_sub(1)?;
        }
        Some(())
    }
}

pub(crate) struct MemoryStatus;
impl MemoryStatus {
    pub(crate) fn evaluate(payload: &Value) -> Option<Value> {
        let sizes = payload.get("sizes");
        let unchanged_only = payload.get("unchanged_only");
        let budget = payload.get("budget");
        let context = payload.get("context");
        if payload.as_object()?.len()
            != 6 + usize::from(sizes.is_some())
                + usize::from(unchanged_only.is_some())
                + usize::from(budget.is_some())
                + usize::from(context.is_some())
            || (context.is_some() && unchanged_only.is_some())
            || (budget.is_some() && unchanged_only.is_none())
            || unchanged_only
                .is_some_and(|v| (sizes.is_none() && budget.is_none()) || v.as_bool() != Some(true))
            || payload.get("unicode")?.as_str()? != MemoryTerms::version()
            || payload.get("stdin_eof")?.as_bool()? != true
            || payload.get("encoding")?.as_str()? != "utf-8"
        {
            return None;
        }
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
            Some(Self::groups(files, sizes, payload)?)
        } else if files.len() <= 4 {
            None
        } else {
            return None;
        };
        let budget = match budget {
            Some(value) => Some(AnalysisBudget::parse(
                value,
                groups.as_ref().map_or(1, Vec::len),
            )?),
            None => None,
        };
        Self::resolve(
            payload,
            cache,
            groups.unwrap_or_else(|| vec![files.as_slice()]),
            budget,
        )
    }

    fn resolve(
        payload: &Value,
        cache: &Map<String, Value>,
        groups: Vec<&[Value]>,
        mut budget: Option<AnalysisBudget>,
    ) -> Option<Value> {
        let root = payload.get("root")?.as_str()?;
        let unchanged_only = payload.get("unchanged_only").is_some();
        let mut added = Map::new();
        let mut results = Vec::new();
        let mut context = match payload.get("context") {
            Some(value) => Some(ContextBudget::parse(value, groups.len())?),
            None => None,
        };
        // Resolve only the current row. Later paths may fail decoding and must
        // not be observed once the caller has filled its last output slot.
        for row in groups {
            if context.as_ref().is_some_and(|plan| plan.slots == 0) {
                break;
            }
            if context
                .as_ref()
                .is_some_and(|plan| plan.lengths[results.len()] > plan.remaining)
            {
                results.push(Value::Null);
                continue;
            }
            for file in row {
                let path = file["path"].as_str()?;
                if cache.contains_key(path) || added.contains_key(path) {
                    continue;
                }
                let request = json!({"unicode":payload["unicode"],"root":root,"path":path,
                "tracked":false,"stdin_eof":true,"encoding":"utf-8"});
                let Some(result) = MemorySource::evaluate(&request) else {
                    // The original loop resumes after completed hashes, preserving
                    // its prefix cache and never replaying an earlier file query.
                    return Some(
                        json!({"blobs":added,"result":context.as_ref().map(|_| &results)}),
                    );
                };
                if let Some(error) = result.get("decode_error") {
                    let mut reply = json!({"blobs":added,"decode_error":error});
                    if context.is_some() {
                        reply["result"] = Value::Array(results);
                    }
                    return Some(reply);
                }
                let blob = result.get("blob")?.as_str()?;
                added.insert(path.to_owned(), json!(blob));
            }
            let status = if row.is_empty() {
                json!({})
            } else {
                Self::aggregate(row, cache, &added, unchanged_only)?
            };
            if let Some(plan) = &mut context {
                plan.charge(results.len(), &status)?;
            }
            if let Some(plan) = &mut budget {
                let charge = plan.charge(results.len(), status.as_bool()?);
                results.push(json!(charge));
                if plan.slots == 0 {
                    break;
                }
            } else {
                results.push(status);
            }
        }
        // A single prepared group uses the ordinary four-file admission.
        // Keep its ordered result shape even after a skip or partial read.
        let result = if payload.get("sizes").is_some() || budget.is_some() || context.is_some() {
            Value::Array(results)
        } else {
            results.pop()?
        };
        Some(json!({"blobs":added,"result":result}))
    }

    fn groups<'a>(
        mut files: &'a [Value],
        sizes: &Value,
        payload: &Value,
    ) -> Option<Vec<&'a [Value]>> {
        let sizes = sizes.as_array()?;
        let context = payload.get("context").is_some();
        let cli = !context && payload.get("unchanged_only").is_none();
        if sizes.len() < 2 || (sizes.len() > 4 && (!cli || sizes.len() > files.len())) {
            return None;
        }
        let mut groups = Vec::new();
        let mut resolved = HashSet::new();
        for size in sizes {
            let len = usize::try_from(size.as_u64()?).ok()?;
            if (len == 0 && !context) || len > 4 || len > files.len() {
                return None;
            }
            let (row, rest) = files.split_at(len);
            // Reject speculative reads before resolving even the first row.
            if cli && sizes.len() > 4 {
                for file in row {
                    let path = file["path"].as_str()?;
                    if groups.len() < 4 {
                        resolved.insert(path);
                    } else if !resolved.contains(path) {
                        return None;
                    }
                }
            }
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
    fn cli_groups_compare_each_expected_blob_in_original_source_order() {
        let old = json!({"path":"a","blob":"old"});
        let now = json!({"path":"a","blob":"now"});
        let missing = json!({"path":"b","blob":"expected"});
        let mut request = payload(
            json!([old, missing, missing, old, now, missing]),
            json!({"a":"now","b":""}),
        );
        request["sizes"] = json!([2, 2, 1, 1]);
        let reply = MemoryStatus::evaluate(&request).unwrap();
        let statuses = reply["result"].as_array().unwrap();
        assert_eq!(reply["blobs"], json!({}));
        assert_eq!(statuses[0]["unverified_sources"], json!(["a", "b"]));
        assert_eq!(statuses[1]["unverified_sources"], json!(["b", "a"]));
        assert_eq!(statuses[0]["source_status"], "changed");
        assert_eq!(statuses[2], json!({"source_status":"unchanged"}));
        assert_eq!(statuses[3]["source_status"], "unavailable");
    }

    #[test]
    fn cli_tail_only_compares_paths_from_the_resolution_window() {
        let a = json!({"path":"a","blob":"now"});
        let old = json!({"path":"a","blob":"old"});
        let b = json!({"path":"b","blob":"missing"});
        let mut request = payload(
            json!([a, b, old, old, old, b, b, old, a, b]),
            json!({"a":"now","b":""}),
        );
        request["sizes"] = json!([1, 1, 1, 1, 2, 2, 2]);
        let reply = MemoryStatus::evaluate(&request).unwrap();
        let rows = reply["result"].as_array().unwrap();
        assert_eq!(rows.len(), 7);
        assert_eq!(rows[2], rows[3]);
        assert_eq!(rows[4]["unverified_sources"], json!(["a", "b"]));
        assert_eq!(rows[5]["unverified_sources"], json!(["b", "a"]));
        assert_eq!(rows[6]["source_status"], "unavailable");
        assert_eq!(reply["blobs"], json!({}));
        request["unchanged_only"] = json!(true);
        assert!(MemoryStatus::evaluate(&request).is_none());
        request.as_object_mut().unwrap().remove("unchanged_only");
        request["files"][9]["path"] = json!("new");
        assert!(MemoryStatus::evaluate(&request).is_none());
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
    fn one_analysis_group_counts_a_separator_and_checks_every_source() {
        let files = json!([{"path":"a","blob":"current"}, {"path":"b","blob":"same"}]);
        let mut request = payload(files, json!({"a":"current", "b":"same"}));
        request["unchanged_only"] = json!(true);
        request["budget"] = json!({"slots":1,"used":8,"limit":20,"lengths":[10]});
        let run = |p: &Value| MemoryStatus::evaluate(p);
        assert_eq!(run(&request), Some(json!({"blobs":{}, "result":[12]})));
        request["budget"]["limit"] = json!(19);
        assert_eq!(run(&request), Some(json!({"blobs":{}, "result":[0]})));
        request["budget"]["used"] = json!(2);
        assert_eq!(run(&request), Some(json!({"blobs":{}, "result":[10]})));
        for blob in ["", "changed"] {
            request["blobs"]["b"] = json!(blob);
            assert_eq!(run(&request), Some(json!({"blobs":{}, "result":[0]})));
        }
        request["budget"]["lengths"] = json!([10, 10]);
        assert!(run(&request).is_none());
        request["budget"]["lengths"] = json!([10]);
        request.as_object_mut().unwrap().remove("unchanged_only");
        assert!(run(&request).is_none());
    }

    #[test]
    fn analysis_stops_before_uncached_suffix_and_charges_only_fitting_fresh_rows() {
        let files = json!([{"path":"a","blob":"now"},{"path":"a","blob":"old"},
            {"path":"a","blob":"now"},{"path":"../invalid","blob":"unused"}]);
        let mut request = payload(files, json!({"a":"now"}));
        request["sizes"] = json!([1, 1, 1, 1]);
        request["unchanged_only"] = json!(true);
        request["budget"] = json!({"slots":1,"used":8,"limit":20,"lengths":[11,5,10,3]});
        assert_eq!(
            MemoryStatus::evaluate(&request),
            Some(json!({"blobs":{},"result":[0,0,12]}))
        );
        request["budget"] = json!({"slots":2,"used":2,"limit":25,"lengths":[11,5,10,3]});
        assert_eq!(
            MemoryStatus::evaluate(&request),
            Some(json!({"blobs":{},"result":[11,0,12]}))
        );
        for (key, invalid) in [
            ("slots", json!(0)),
            ("used", json!(1)),
            ("limit", json!(1)),
            ("lengths", json!([1])),
            ("lengths", json!([0, 1, 2, 3])),
            ("extra", json!(true)),
        ] {
            let mut bad = request.clone();
            bad["budget"][key] = invalid;
            assert!(MemoryStatus::evaluate(&bad).is_none());
        }
        request.as_object_mut().unwrap().remove("unchanged_only");
        assert!(MemoryStatus::evaluate(&request).is_none());
    }

    #[test]
    fn one_prepared_group_retains_order_and_validates_before_reading() {
        let mut request = payload(
            json!([{"path":"a","blob":"old"},{"path":"b","blob":"now"}]),
            json!({"a":"now","b":"now"}),
        );
        request["context"] = json!({"remaining":60,"lengths":[60]});
        let result = MemoryStatus::evaluate(&request).unwrap();
        assert_eq!(result["result"].as_array().unwrap().len(), 1);
        assert_eq!(result["result"][0]["unverified_sources"], json!(["a"]));
        request["blobs"] = json!({});
        request["context"]["remaining"] = json!(59);
        assert_eq!(
            MemoryStatus::evaluate(&request),
            Some(json!({"blobs":{},"result":[null]}))
        );
        for bad in [
            json!({"remaining":60,"lengths":[60,60]}),
            json!({"remaining":60,"lengths":[60],"slots":1}),
            json!({"remaining":60,"lengths":[0]}),
        ] {
            request["context"] = bad;
            assert!(MemoryStatus::evaluate(&request).is_none());
        }
        request["context"] = json!({"remaining":60,"lengths":[60]});
        request["unchanged_only"] = json!(true);
        assert!(MemoryStatus::evaluate(&request).is_none());
    }

    #[test]
    fn one_shared_file_can_displace_a_warning_and_fill_the_last_slot() {
        let mut request = payload(
            json!([{"path":"a","blob":"old"},{"path":"a","blob":"now"},{"path":"a","blob":"old"}]),
            json!({"a":"now"}),
        );
        request["sizes"] = json!([1, 0, 1, 1]);
        request["context"] = json!({"remaining":100,"lengths":[99,3,2,1],"slots":2});
        let result = MemoryStatus::evaluate(&request).unwrap();
        assert_eq!(result["result"].as_array().unwrap().len(), 3);
        assert_eq!(result["result"][0]["source_status"], "changed");
        assert_eq!(result["result"][1], json!({}));
        assert_eq!(result["result"][2]["source_status"], "unchanged");
        assert_eq!(result["blobs"], json!({}));
    }

    #[test]
    fn prepared_context_skips_unreachable_reads_and_keeps_room_after_warnings() {
        let mut request = payload(
            json!([{"path":"a","blob":"old"},{"path":"b","blob":"x"},
            {"path":"never","blob":"x"}]),
            json!({"a":"new","b":"x"}),
        );
        request["sizes"] = json!([1, 0, 1, 1]);
        let size = MemoryJson::command_output(&json!({"source_status":"unchanged"}))
            .unwrap()
            .len();
        request["context"] = json!({"remaining":size+5, "lengths":[10,2,3,1]});
        let result = MemoryStatus::evaluate(&request).unwrap();
        assert_eq!(result["result"][0]["source_status"], "changed");
        assert_eq!(result["result"][1], json!({}));
        assert_eq!(result["result"][2], json!({"source_status":"unchanged"}));
        assert_eq!(result["result"][3], Value::Null);
        assert_eq!(result["blobs"], json!({}));
        for lengths in [json!([1]), json!([1, 0, 3, 4]), json!([false, 2, 3, 4])] {
            request["context"]["lengths"] = lengths;
            assert!(MemoryStatus::evaluate(&request).is_none());
        }
        request["context"] = json!({"remaining":50,"lengths":[1,2,3,4]});
        request["unchanged_only"] = json!(true);
        assert!(MemoryStatus::evaluate(&request).is_none());
    }

    #[test]
    fn warning_overflow_keeps_a_slot_and_accepted_rows_end_reads_before_the_tail() {
        let mut request = payload(
            json!([{"path":"a","blob":"old"},{"path":"b","blob":"ok"},
                   {"path":"never","blob":"x"}]),
            json!({"a":"changed","b":"ok"}),
        );
        request["sizes"] = json!([1, 0, 1, 1]);
        request["context"] = json!({"slots":2,"remaining":100,"lengths":[98,1,2,1]});
        let result = MemoryStatus::evaluate(&request).unwrap();
        assert_eq!(result["result"].as_array().unwrap().len(), 3);
        assert_eq!(result["result"][0]["source_status"], "changed");
        assert_eq!(result["result"][1], json!({}));
        assert_eq!(result["result"][2]["source_status"], "unchanged");
        assert_eq!(result["blobs"], json!({}));
        request["context"]["slots"] = json!(1);
        let result = MemoryStatus::evaluate(&request).unwrap();
        assert_eq!(result["result"].as_array().unwrap().len(), 2);
        for invalid in [json!(0), json!(4), json!(false), json!(null), json!(-1)] {
            request["context"]["slots"] = invalid;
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
