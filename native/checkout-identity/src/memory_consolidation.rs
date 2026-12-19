//! owner: MemoryConsolidation; allowed imports: serde_json, std::collections, MemoryTerms, MemoryUpkeep, MemoryReview, MemoryJson;
//! forbidden imports: filesystem, processes, stores, writes, providers, clock, authority;
//! callers/tests: MemoryProcess consolidation dispatch and memory_consolidation_tests;
//! verification: Python _duplicate_groups and _shared_source_groups parity.
use crate::{
    memory_json::MemoryJson, memory_review::MemoryReview, memory_terms::MemoryTerms,
    memory_upkeep::MemoryUpkeep,
};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

const MISMATCH_DENOMINATOR: usize = 5;
const DUPLICATE_JACCARD: f64 = 1.0 - 1.0 / MISMATCH_DENOMINATOR as f64;

pub(crate) struct MemoryConsolidation;

impl MemoryConsolidation {
    pub(crate) fn evaluate(operation: &str, payload: &Value) -> Option<Value> {
        let object = payload.as_object()?;
        if object.get("unicode")?.as_str()? != MemoryTerms::version() {
            return None;
        }
        let records = object.get("records")?.as_array()?;
        if operation == "report-text-groups"
            && object.len() == 4
            && object.get("assemble")?.as_bool()?
        {
            let review = object.get("review")?;
            let mut plan = Self::report_plan(records, review)?;
            let report = Self::assemble(&mut plan, review)?;
            plan["report"] = report;
            return Some(plan);
        }
        if operation == "report-text-groups" && object.len() == 3 {
            if let Some(review) = object.get("review") {
                return Self::report_plan(records, review);
            }
        }
        if operation == "report-text-groups"
            && object.len() == 3
            && object.get("relations")?.as_bool()?
        {
            return Self::report_relations(records);
        }
        if object.len() != 2 {
            return None;
        }
        match operation {
            "duplicate-groups" => Self::duplicate_groups(records),
            "shared-source-groups" => Self::shared_source_groups(records),
            "duplicate-text-groups" => Self::text_groups(records, true),
            "shared-source-text-groups" => Self::text_groups(records, false),
            "report-text-groups" => Self::report_groups(records),
            _ => None,
        }
    }

    pub(super) fn store_report(payload: &Value, unreadable: &Value) -> Option<Value> {
        let render = match payload.get("render") {
            None => false,
            Some(Value::Bool(true)) => true,
            _ => return None,
        };
        if payload.as_object()?.len() != 3 + usize::from(render)
            || payload.get("unicode")?.as_str()? != MemoryTerms::version()
        {
            return None;
        }
        let review = payload.get("review")?;
        let records = payload.get("records")?.as_array()?;
        let rows: Vec<_> = records
            .iter()
            .map(|row| {
                json!({
                    "id":row["id"], "scope":row["scope"], "status":row["status"],
                    "body":row["body"], "source":row["source"], "review":row["review_on"],
                    "replaces":row["replaces"]
                })
            })
            .collect();
        let mut plan = Self::report_plan(&rows, review)?;
        let mut report = Self::assemble(&mut plan, review)?;
        let by_id: BTreeMap<_, _> = records
            .iter()
            .filter_map(|row| Some((row["id"].as_str()?, row)))
            .collect();
        for key in ["expired", "expiring", "unfinished_replacements"] {
            Self::restore_conditions(report.get_mut(key)?, &by_id)?;
        }
        for key in ["duplicate_groups", "shared_source_groups"] {
            for group in report.get_mut(key)?.as_array_mut()? {
                Self::restore_conditions(group.get_mut("records")?, &by_id)?;
            }
        }
        report["unreadable"] = unreadable.clone();
        if render {
            if let Some(text) = MemoryJson::command_output(&report) {
                let escapes = text.bytes().filter(|&b| matches!(b, b'"' | b'\\')).count();
                if text.len() + escapes + 64 <= 1024 * 1024 {
                    return Some(json!({"text":text}));
                }
            }
        }
        Some(json!({"report":report}))
    }

    fn assemble(plan: &mut Value, review: &Value) -> Option<Value> {
        let mut report = json!({
            "today": review.get("today")?,
            "within_days": review.get("render_days")?
        });
        let fields = plan.as_object_mut()?;
        let mut dates = fields.remove("date_entries")?;
        for key in ["expired", "expiring"] {
            report[key] = dates.get_mut(key)?.take();
        }
        let mut groups = fields.remove("group_entries")?;
        for key in ["duplicate_groups", "shared_source_groups"] {
            report[key] = groups.get_mut(key)?.take();
        }
        report["unfinished_replacements"] = fields.remove("replacement_entries")?;
        Some(report)
    }

    fn restore_conditions(entries: &mut Value, records: &BTreeMap<&str, &Value>) -> Option<()> {
        for entry in entries.as_array_mut()? {
            let row = records.get(entry["id"].as_str()?)?;
            // Remove trailing fields in reverse order before restoring Python's entry order.
            let replacements = entry.as_object_mut()?.remove("replaced_by");
            let reason = entry.as_object_mut()?.remove("reason");
            for key in ["applies_when", "not_when"] {
                if let Some(value) = row.get(key) {
                    entry[key] = value.clone();
                }
            }
            if let Some(value) = reason {
                entry["reason"] = value;
            }
            if let Some(value) = replacements {
                entry["replaced_by"] = value;
            }
        }
        Some(())
    }

    fn report_plan(records: &[Value], review: &Value) -> Option<Value> {
        let review = review.as_object()?;
        let render_days = review.get("render_days").map(Value::as_u64);
        if review.len() != 3 + usize::from(render_days.is_some()) || render_days == Some(None) {
            return None;
        }
        let mut dates = Vec::with_capacity(records.len());
        for item in records {
            let row = item.as_object()?;
            if row.len() != 7 {
                return None;
            }
            for key in ["id", "status", "scope", "body", "source", "review"] {
                row.get(key)?.as_str()?;
            }
            if !matches!(row.get("replaces")?, Value::Null | Value::String(_)) {
                return None;
            }
            dates.push(json!({"id":row.get("id")?,"status":row.get("status")?,
                "review":row.get("review")?}));
        }
        let selected = MemoryReview::evaluate(
            "review-findings",
            &json!({
                "unicode":MemoryTerms::version(),"records":dates,
                "today":review.get("today")?,"horizon":review.get("horizon")?,
                "statuses":review.get("statuses")?
            }),
        )?;
        let mut live = Vec::new();
        for index in selected.get("live")?.as_array()? {
            let mut row = records
                .get(usize::try_from(index.as_u64()?).ok()?)?
                .as_object()?
                .clone();
            row.remove("status")?;
            row.remove("review")?;
            live.push(Value::Object(row));
        }
        let relations = Self::report_relations(&live)?;
        let mut result = json!({"review":selected,"relations":relations});
        if let Some(Some(days)) = render_days {
            result["date_entries"] = Self::review_entries(records, &selected, days)?;
            result["replacement_entries"] =
                Self::replacement_entries(records, &selected, &relations)?;
            result["group_entries"] = Self::group_entries(records, &selected, &relations)?;
        }
        Some(result)
    }

    fn review_entries(records: &[Value], selected: &Value, days: u64) -> Option<Value> {
        let entries = |bucket: &str, reason: &str| {
            selected
                .get(bucket)?
                .as_array()?
                .iter()
                .map(|index| {
                    Self::report_entry(records.get(usize::try_from(index.as_u64()?).ok()?)?, reason)
                })
                .collect::<Option<Vec<_>>>()
        };
        Some(json!({
            "expired":entries("expired",
                "review date reached; recheck the source, then renew with `capture --replaces` and a new date, or `retire`")?,
            "expiring":entries("expiring",
                &format!("review date within {days} days; renew or retire ahead of time"))?
        }))
    }

    fn report_entry(row: &Value, reason: &str) -> Option<Value> {
        let mut entry = json!({"id":row.get("id")?, "scope":row.get("scope")?,
            "body":row.get("body")?, "source":row.get("source")?,
            "review_on":row.get("review")?});
        if !reason.is_empty() {
            entry["reason"] = json!(reason);
        }
        Some(entry)
    }

    fn live_row<'a>(records: &'a [Value], live: &[Value], index: &Value) -> Option<&'a Value> {
        let original = live.get(usize::try_from(index.as_u64()?).ok()?)?;
        records.get(usize::try_from(original.as_u64()?).ok()?)
    }

    fn group_entries(records: &[Value], selected: &Value, relations: &Value) -> Option<Value> {
        let live = selected.get("live")?.as_array()?;
        let groups = |key, reason| {
            relations
                .get(key)?
                .as_array()?
                .iter()
                .map(|group| {
                    let members = group
                        .as_array()?
                        .iter()
                        .map(|index| Self::live_row(records, live, index))
                        .collect::<Option<Vec<_>>>()?;
                    let ids = members
                        .iter()
                        .map(|row| row.get("id")?.as_str())
                        .collect::<Option<Vec<_>>>()?;
                    let entries = members
                        .iter()
                        .map(|row| Self::report_entry(row, ""))
                        .collect::<Option<Vec<_>>>()?;
                    Some(json!({"ids":ids,"reason":reason,"records":entries}))
                })
                .collect::<Option<Vec<_>>>()
        };
        Some(json!({
            "duplicate_groups":groups("duplicates",
                "bodies share at least 80% of their words in overlapping scopes; merge with `capture --replaces <one>`, then retire the others")?,
            "shared_source_groups":groups("shared_sources",
                "records cite the same source; open it and keep, merge or retire the ones that disagree")?
        }))
    }

    fn replacement_entries(
        records: &[Value],
        selected: &Value,
        relations: &Value,
    ) -> Option<Value> {
        let live = selected.get("live")?.as_array()?;
        let row_at = |index: &Value| Self::live_row(records, live, index);
        let reason =
            "a live record replaces this one; `retire` it to finish the interrupted replacement";
        let rows = relations
            .get("findings")?
            .as_array()?
            .iter()
            .map(|finding| {
                let mut row = Self::report_entry(row_at(finding.get("index")?)?, reason)?;
                let replacements = finding
                    .get("replacements")?
                    .as_array()?
                    .iter()
                    .map(|index| row_at(index)?.get("id")?.as_str())
                    .collect::<Option<Vec<_>>>()?;
                row["replaced_by"] = json!(replacements);
                Some(row)
            })
            .collect::<Option<Vec<_>>>()?;
        Some(json!(rows))
    }

    fn report_relations(records: &[Value]) -> Option<Value> {
        let mut groups = Vec::with_capacity(records.len());
        let mut links = Vec::with_capacity(records.len());
        for value in records {
            let mut row = value.as_object()?.clone();
            if row.len() != 5 {
                return None;
            }
            let replaces = row.remove("replaces")?;
            links.push(json!({"id":row.get("id")?.as_str()?,"replaces":replaces}));
            groups.push(Value::Object(row));
        }
        let mut result = Self::report_groups(&groups)?.as_object()?.clone();
        let links = MemoryUpkeep::evaluate(
            "upkeep-replacements",
            &json!({"unicode":MemoryTerms::version(),"records":links}),
        )?;
        result.insert("findings".into(), links.get("findings")?.clone());
        Some(Value::Object(result))
    }

    fn report_groups(records: &[Value]) -> Option<Value> {
        let mut duplicates = Vec::with_capacity(records.len());
        let mut sources = Vec::with_capacity(records.len());
        for value in records {
            let row = value.as_object()?;
            if row.len() != 4 {
                return None;
            }
            let id = row.get("id")?.as_str()?;
            duplicates.push(json!({"id":id,"scope":row.get("scope")?.as_str()?,
                "body":row.get("body")?.as_str()?}));
            sources.push(json!({"id":id,"source":row.get("source")?.as_str()?}));
        }
        let duplicates = Self::text_groups(&duplicates, true)?;
        let sources = Self::text_groups(&sources, false)?;
        Some(json!({"duplicates":duplicates.get("groups")?,
            "shared_sources":sources.get("groups")?}))
    }

    fn text_groups(records: &[Value], duplicate: bool) -> Option<Value> {
        let mut normalized = Vec::with_capacity(records.len());
        for value in records {
            let row = value.as_object()?;
            if row.len() != if duplicate { 3 } else { 2 } {
                return None;
            }
            let id = row.get("id")?.as_str()?;
            let field = if duplicate { "body" } else { "source" };
            let text = MemoryTerms::normalize(row.get(field)?.as_str()?);
            normalized.push(if duplicate {
                json!({"id":id,"scope":row.get("scope")?.as_str()?,
                    "tokens":text.split(' ').filter(|part| !part.is_empty()).collect::<Vec<_>>()})
            } else {
                json!({"id":id,"source":text})
            });
        }
        if duplicate {
            Self::duplicate_groups(&normalized)
        } else {
            Self::shared_source_groups(&normalized)
        }
    }

    fn duplicate_groups(records: &[Value]) -> Option<Value> {
        let mut ids = Vec::with_capacity(records.len());
        let mut scopes = Vec::with_capacity(records.len());
        let mut token_sets = Vec::with_capacity(records.len());
        for item in records {
            let row = item.as_object()?;
            if row.len() != 3 {
                return None;
            }
            ids.push(row.get("id")?.as_str()?);
            scopes.push(row.get("scope")?.as_str()?);
            let mut set = BTreeSet::new();
            for token in row.get("tokens")?.as_array()? {
                set.insert(token.as_str()?);
            }
            token_sets.push(set);
        }
        let mut parent: Vec<usize> = (0..records.len()).collect();
        // A match shares at least 4/5 of each set. Its first common token
        // occurs within the first floor(n/5)+1 tokens in both sorted sets.
        let mut postings: BTreeMap<&str, Vec<usize>> = BTreeMap::new();
        let mut visited = vec![usize::MAX; records.len()];
        for (right, tokens) in token_sets.iter().enumerate() {
            for &token in tokens.iter().take(tokens.len() / MISMATCH_DENOMINATOR + 1) {
                let prior = postings.entry(token).or_default();
                for &left in prior.iter() {
                    if visited[left] == right {
                        continue;
                    }
                    visited[left] = right;
                    if Self::scopes_overlap(scopes[left], scopes[right])
                        && Self::jaccard(&token_sets[left], tokens) >= DUPLICATE_JACCARD
                    {
                        let left_root = Self::root(&mut parent, left);
                        let right_root = Self::root(&mut parent, right);
                        parent[right_root] = left_root;
                    }
                }
                prior.push(right);
            }
        }
        let mut slots: Vec<Option<usize>> = vec![None; records.len()];
        let mut components: Vec<Vec<usize>> = Vec::new();
        for index in 0..records.len() {
            let root = Self::root(&mut parent, index);
            match slots[root] {
                Some(slot) => components[slot].push(index),
                None => {
                    slots[root] = Some(components.len());
                    components.push(vec![index]);
                }
            }
        }
        Some(Self::order_groups(&ids, components))
    }

    fn shared_source_groups(records: &[Value]) -> Option<Value> {
        let mut ids = Vec::with_capacity(records.len());
        let mut slots: BTreeMap<&str, usize> = BTreeMap::new();
        let mut components: Vec<Vec<usize>> = Vec::new();
        for (index, item) in records.iter().enumerate() {
            let row = item.as_object()?;
            if row.len() != 2 {
                return None;
            }
            let id = row.get("id")?.as_str()?;
            let source = row.get("source")?.as_str()?;
            ids.push(id);
            match slots.get(source).copied() {
                Some(slot) => components[slot].push(index),
                None => {
                    slots.insert(source, components.len());
                    components.push(vec![index]);
                }
            }
        }
        Some(Self::order_groups(&ids, components))
    }

    fn order_groups(ids: &[&str], components: Vec<Vec<usize>>) -> Value {
        let mut groups: Vec<Vec<usize>> = components
            .into_iter()
            .filter(|members| members.len() > 1)
            .map(|mut members| {
                members.sort_by_key(|&index| ids[index]);
                members
            })
            .collect();
        groups.sort_by(|left, right| {
            left.iter()
                .map(|&index| ids[index])
                .cmp(right.iter().map(|&index| ids[index]))
        });
        json!({ "groups": groups })
    }

    fn scopes_overlap(left: &str, right: &str) -> bool {
        left == right || left == "all" || right == "all"
    }

    fn jaccard(left: &BTreeSet<&str>, right: &BTreeSet<&str>) -> f64 {
        if left.is_empty() || right.is_empty() {
            return 0.0;
        }
        let intersection = left.intersection(right).count();
        let union = left.len() + right.len() - intersection;
        intersection as f64 / union as f64
    }

    fn root(parent: &mut [usize], mut index: usize) -> usize {
        while parent[index] != index {
            parent[index] = parent[parent[index]];
            index = parent[index];
        }
        index
    }
}

#[cfg(test)]
#[path = "memory_consolidation_tests.rs"]
mod tests;
