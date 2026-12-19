//! owner: MemoryRecall; allowed imports: JSON/std/MemoryTerms; forbidden imports:
//! filesystem, writes, provider and lifecycle authority; callers/tests: private
//! recall process; verification: source eligibility/rank/negative-input oracles.
use crate::{memory_record::MemoryRecord, memory_terms::MemoryTerms};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
pub(crate) struct MemoryRecall;

impl MemoryRecall {
    pub(crate) fn evaluate(operation: &str, payload: &Value) -> Option<Value> {
        let object = payload.as_object()?;
        if object.get("unicode")?.as_str()? != MemoryTerms::version() {
            return None;
        }
        match operation {
            "terms" if object.len() == 2 => {
                let (words, paths, modules) = MemoryTerms::terms(object.get("text")?.as_str()?);
                Some(json!({"words":words,"paths":paths,"modules":modules}))
            }
            "recall" if object.len() == 5 => {
                let indices = Self::rank(
                    object.get("scope")?.as_str()?,
                    object.get("today")?.as_str()?,
                    object.get("context")?.as_str()?,
                    object.get("records")?.as_array()?,
                )?;
                Some(json!({"indices": indices}))
            }
            _ => None,
        }
    }
    pub(crate) fn rank(
        scope: &str,
        today: &str,
        context: &str,
        records: &[Value],
    ) -> Option<Vec<usize>> {
        Self::ranker(records, today, false)(scope, context)
    }

    pub(crate) fn ranker<'a>(
        records: &'a [Value],
        today: &'a str,
        reuse: bool,
    ) -> impl FnMut(&str, &str) -> Option<Vec<usize>> + 'a {
        // The closure binds row positions to one immutable fixture. Duplicate
        // ids can refer to different text and must never share terms.
        let mut cache = BTreeMap::new();
        move |scope, context| {
            let listing = context
                .chars()
                .all(crate::python_text::PythonText::whitespace);
            let query = (!listing).then(|| MemoryTerms::terms(context));
            Self::rank_rows(scope, today, records, listing, |index, parts| {
                let query = query.as_ref()?;
                Some(if reuse {
                    let terms = cache
                        .entry(index)
                        .or_insert_with(|| MemoryTerms::terms(&parts.join(" ")));
                    MemoryTerms::overlap(terms, query)
                } else {
                    MemoryTerms::score(&parts.join(" "), query)
                })
            })
        }
    }

    fn rank_rows(
        scope: &str,
        today: &str,
        records: &[Value],
        listing: bool,
        mut score: impl FnMut(usize, &[&str]) -> Option<usize>,
    ) -> Option<Vec<usize>> {
        if !MemoryRecord::scope(scope) || !MemoryRecord::date(today) {
            return None;
        }
        let mut replaced = BTreeSet::new();
        for record in records {
            record.as_object()?;
            match record.get("replaces") {
                Some(Value::String(value)) => {
                    replaced.insert(value.as_str());
                }
                None | Some(Value::Null) => {}
                _ => return None,
            }
        }
        let mut eligible = Vec::new();
        let mut scores = BTreeMap::new();
        for (index, record) in records.iter().enumerate() {
            let status = record.get("status")?.as_str()?;
            if !["active", "pending", "approved"].contains(&status) {
                continue;
            }
            let id = record.get("id")?.as_str()?;
            if replaced.contains(id) {
                continue;
            }
            let record_scope = record.get("scope")?.as_str()?;
            if record_scope != scope && record_scope != "all" {
                continue;
            }
            let review = record.get("review_on")?.as_str()?;
            if !MemoryRecord::date(review) {
                return None;
            }
            if review <= today {
                continue;
            }
            let fields = [
                record.get("body")?.as_str()?,
                record.get("source")?.as_str()?,
                record.get("applies_when").map_or(Some(""), Value::as_str)?,
            ];
            let mut parts = (!listing).then(|| fields.to_vec());
            if let Some(files) = record.get("source_files") {
                for file in files.as_array()? {
                    let path = file.get("path")?.as_str()?;
                    if let Some(parts) = &mut parts {
                        parts.push(path);
                    }
                }
            }
            if let Some(parts) = parts {
                scores.insert(id, score(index, &parts)?);
            }
            eligible.push((index, id, record_scope != scope, review, 0));
        }
        if !listing {
            // Resolve the final score once per row after all duplicate ids
            // have overwritten earlier scores, before sorting the survivors.
            eligible.retain_mut(|(_, id, _, _, score)| {
                *score = scores[*id];
                *score > 0
            });
        }
        eligible.sort_by_key(|(_, id, general, review, score)| {
            (std::cmp::Reverse(*score), *general, *review, *id)
        });
        Some(eligible.into_iter().map(|row| row.0).collect())
    }
}

#[cfg(test)]
#[path = "memory_tests.rs"]
mod tests;
