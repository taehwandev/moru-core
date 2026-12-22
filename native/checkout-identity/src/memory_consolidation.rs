//! owner: MemoryConsolidation; allowed imports: serde_json, std::collections, std::cell::OnceCell, MemoryTerms, MemoryUpkeep, MemoryReview, MemoryJson, MemoryRecall;
//! forbidden imports: filesystem, processes, stores, writes, providers, clock, authority;
//! callers/tests: MemoryProcess consolidation dispatch and memory_consolidation_tests;
//! verification: Python _duplicate_groups and _shared_source_groups parity.
use crate::{
    memory_json::MemoryJson, memory_recall::MemoryRecall, memory_review::MemoryReview,
    memory_terms::MemoryTerms, memory_upkeep::MemoryUpkeep,
};
use serde_json::{json, Value};
use std::cell::OnceCell;
use std::collections::{BTreeMap, BTreeSet};

const MISMATCH_DENOMINATOR: usize = 5;
const DUPLICATE_JACCARD: f64 = 1.0 - 1.0 / MISMATCH_DENOMINATOR as f64;

pub(crate) struct MemoryConsolidation;

// Decode once, before checking row positions. A UTF-8 packet is a string
// on the wire, but its decoded entries use the same indices as a JSON array.
enum GroupTexts<'a> {
    Whole(Vec<String>),
    Parts(Vec<Vec<&'a str>>),
}

impl GroupTexts<'_> {
    fn slot_count(&self) -> usize {
        match self {
            Self::Whole(texts) => texts.len(),
            Self::Parts(slots) => slots.len(),
        }
    }
}

impl MemoryConsolidation {
    pub(crate) fn evaluate(operation: &str, payload: &Value) -> Option<Value> {
        let object = payload.as_object()?;
        if object.get("unicode")?.as_str()? != MemoryTerms::version() {
            return None;
        }
        let records = object.get("records")?.as_array()?;
        let packed = object.contains_key("packed");
        let profiles = match object.get("profiles") {
            Some(value)
                if packed && operation == "report-text-groups" && object.contains_key("review") =>
            {
                Some(MemoryRecall::profiles(value)?)
            }
            Some(_) => return None,
            None => None,
        };
        let bytes = object.get("id_bytes");
        let chunks = object.get("id_chunks");
        let encoded = bytes.is_some() || chunks.is_some();
        let restored;
        let records = if encoded {
            let review = object.contains_key("review");
            let links = object.contains_key("relations");
            if !packed || review != profiles.is_some() || (review && links) {
                return None;
            }
            restored = Self::decoded_records(records, bytes, chunks, review, links)?;
            &restored
        } else {
            records
        };
        let expanded;
        let records = if packed {
            if !object.get("packed")?.as_bool()? || !object.contains_key("texts") {
                return None;
            }
            expanded = Self::unpack(
                operation,
                records,
                object.contains_key("review"),
                object.contains_key("relations"),
                profiles.as_deref(),
            )?;
            &expanded
        } else {
            records
        };
        if operation == "report-text-groups" && object.contains_key("review") {
            if let Some(texts) = object.get("texts") {
                let days = object.get("entry_days");
                if object.len()
                    != 4 + usize::from(packed)
                        + usize::from(profiles.is_some())
                        + usize::from(encoded)
                        + usize::from(days.is_some())
                    || object.get("review")?.get("render_days").is_some()
                {
                    return None;
                }
                let mut review = object.get("review")?.clone();
                if let Some(days) = days {
                    review
                        .as_object_mut()?
                        .insert("render_days".into(), json!(days.as_u64()?));
                }
                return Self::build_plan(
                    records,
                    &review,
                    "review",
                    false,
                    Some(Self::text_slots(texts)?),
                );
            }
            let assemble = object.contains_key("assemble");
            if object.len() != 3 + usize::from(assemble)
                || (assemble && !object.get("assemble")?.as_bool()?)
            {
                return None;
            }
            return Self::report_plan(records, object.get("review")?, assemble);
        }
        if let Some(table) = object.get("texts") {
            let links = object.contains_key("relations");
            if object.len() != 3 + usize::from(links) + usize::from(packed) + usize::from(encoded)
                || (links
                    && (!object.get("relations")?.as_bool()?
                        || operation != "report-text-groups"
                        || records.iter().any(|row| row.get("replaces").is_none())))
            {
                return None;
            }
            let width = match operation {
                "duplicate-text-groups" => 3,
                "shared-source-text-groups" => 2,
                "report-text-groups" => 4 + usize::from(links),
                _ => return None,
            };
            let ids = Self::row_ids(records, width)?;
            let live = records.iter().collect::<Vec<_>>();
            let result =
                Self::indexed_groups(operation, &live, &ids, Self::text_slots(table)?, links)?;
            if links && !MemoryJson::projection_fits(&result) {
                return Self::report_positions(result, live.len());
            }
            return Some(result);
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

    // Both date indices and live ordering refer to the full input. Restore
    // status-only slots in a single pass after binding each live id and link.
    fn report_runs(mut rows: Vec<Value>, data: &Value) -> Option<Vec<Value>> {
        let active = data.get("active")?;
        let inactive = data.get("inactive")?.as_array()?;
        if data.as_object()?.len() != 2 || active.get("ids").is_none() {
            return None;
        }
        MemoryRecall::restore_ranked_identifiers(active, &mut rows, 3)?;
        let total = rows.len().checked_add(inactive.len())?;
        let mut live = rows.into_iter();
        let mut restored = Vec::with_capacity(total);
        for gap in inactive {
            let [offset, status] = gap.as_array()?.as_slice() else {
                return None;
            };
            let offset = usize::try_from(offset.as_u64()?).ok()?;
            let count = offset.checked_sub(restored.len())?;
            if count > live.len() || !status.is_string() {
                return None;
            }
            restored.extend(live.by_ref().take(count));
            restored.push(status.clone());
        }
        restored.extend(live);
        Some(restored)
    }

    fn unlinked_rows(
        mut rows: Vec<Value>,
        data: &Value,
        repeated: Option<&Value>,
    ) -> Option<Vec<Value>> {
        // Standalone groups have no replacement column. Require exactly
        // one complete canonical id for every original text-slot row.
        if data.as_object()?.len() != 1 || rows.is_empty() {
            return None;
        }
        let raw = MemoryJson::base64_bytes(data.get("unlinked")?.as_str()?)?;
        if let Some(metadata) = repeated {
            let width = rows.first()?.as_array()?.len();
            rows = MemoryRecall::repeated_rows(metadata, &rows, width, raw.len() / 8)?;
        }
        if raw.len() != rows.len().checked_mul(8)? {
            return None;
        }
        for (row, bytes) in rows.iter_mut().zip(raw.chunks_exact(8)) {
            let id = u64::from_be_bytes(bytes.try_into().ok()?);
            row.as_array_mut()?
                .insert(0, Value::String(format!("{id:016x}")));
        }
        Some(rows)
    }

    fn group_rows(mut rows: Vec<Value>, data: &Value, links: bool) -> Option<Vec<Value>> {
        let metadata = data.get("group_rows")?;
        let scopes = data.get("scopes")?.as_array()?;
        let width = rows.first()?.as_array()?.len();
        if data.as_object()?.len() != 2
            || !(1..=3).contains(&width)
            || (width == 1) != scopes.is_empty()
            || (links && width != 3)
            || scopes
                .iter()
                .any(|v| !v.as_str().is_some_and(|s| s.chars().count() <= 41))
        {
            return None;
        }
        if links {
            metadata.get("ids")?;
            MemoryRecall::restore_ranked_identifiers(metadata, &mut rows, width)?;
            for row in &mut rows {
                row.as_array_mut()?.get_mut(2..5)?.rotate_left(1);
            }
        } else {
            rows = Self::unlinked_rows(rows, metadata.get("ids")?, Some(metadata))?;
        }
        let mut used = 0;
        if !scopes.is_empty() {
            for row in &mut rows {
                let slot = usize::try_from(row.get(1)?.as_u64()?).ok()?;
                if slot > used {
                    return None;
                }
                row[1] = scopes.get(slot)?.clone();
                used = used.max(slot + 1);
            }
        }
        (used == scopes.len()).then_some(rows)
    }

    fn decoded_records(
        records: &[Value],
        bytes: Option<&Value>,
        chunks: Option<&Value>,
        review: bool,
        links: bool,
    ) -> Option<Vec<Value>> {
        let mut rows = records.to_vec();
        if let (Some(data), None, true, false) = (bytes, chunks, review, links) {
            if data.get("active").is_some() {
                return Self::report_runs(rows, data);
            }
        }
        if let (Some(data), None, false) = (bytes, chunks, review) {
            if data.get("group_rows").is_some() {
                return Self::group_rows(rows, data, links);
            }
            if !links {
                return Self::unlinked_rows(rows, data, None);
            }
        }
        // Status-only review positions have no identifier in the stream.
        let live = rows.iter_mut().filter(|row| !review || !row.is_string());
        match (bytes, chunks) {
            (Some(data), None) if review || links => MemoryRecall::restore_identifiers(data, live)?,
            (None, Some(parts)) if review || links => MemoryRecall::restore_chunks(parts, live)?,
            (None, Some(parts)) => MemoryRecall::restore_chunk_columns(parts, live, &[0])?,
            _ => return None,
        }
        if links {
            // Plain relation rows keep their link after the two text slots.
            for row in &mut rows {
                row.as_array_mut()?.get_mut(2..5)?.rotate_left(1);
            }
        }
        Some(rows)
    }

    // Only preloaded text requests can supply columns. Reconstruct the same
    // rows before validating slots, sorting live ids or resolving replacements.
    fn unpack(
        operation: &str,
        records: &[Value],
        review: bool,
        links: bool,
        profiles: Option<&[&[Value]]>,
    ) -> Option<Vec<Value>> {
        let keys: &[&str] = match (operation, review, links) {
            ("shared-source-text-groups", false, false) => &["id", "source"],
            ("duplicate-text-groups", false, false) => &["id", "scope", "body"],
            ("report-text-groups", false, false) => &["id", "scope", "body", "source"],
            ("report-text-groups", false, true) => &["id", "scope", "body", "source", "replaces"],
            ("report-text-groups", true, false) => &[
                "id", "scope", "body", "source", "replaces", "status", "review",
            ],
            _ => return None,
        };
        records
            .iter()
            .map(|row| {
                if review && row.is_string() {
                    return Some(json!({"status":row}));
                }
                let cells = row.as_array()?;
                if profiles.is_some() {
                    let [_, _, link, body, source] = cells.as_slice() else {
                        return None;
                    };
                    let mut item = MemoryRecall::ranking_fields(&cells[..3], profiles)?;
                    let date = item.as_object_mut()?.remove("review_on")?;
                    item["review"] = date;
                    item["replaces"] = link.clone();
                    item["body"] = body.clone();
                    item["source"] = source.clone();
                    return Some(item);
                }
                if cells.len() != keys.len() {
                    return None;
                }
                Some(Value::Object(
                    keys.iter()
                        .zip(cells)
                        .map(|(&key, value)| (key.to_owned(), value.clone()))
                        .collect(),
                ))
            })
            .collect()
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
        let mut plan = Self::plan_rows(records, review, "review_on", false)?;
        let mut report = Self::assemble(&mut plan, review)?;
        report["unreadable"] = Value::from(unreadable.as_u64()?);
        // A formatted CLI response is larger still. Avoid rendering it when
        // even the compact report needs to share repeated group members.
        if !MemoryJson::projection_fits(&report) {
            let mut packet = json!({});
            packet["linked_report"] = Self::linked_report(report)?;
            if MemoryJson::projection_fits(&packet) {
                return Some(packet);
            }
            return Self::decision_templates(packet);
        }
        if render {
            if let Some(text) = MemoryJson::command_output(&report) {
                let escapes = text.bytes().filter(|&b| matches!(b, b'"' | b'\\')).count();
                if text.len() + escapes + 64 <= 1024 * 1024 {
                    let mut packet = json!({});
                    packet["text"] = Value::String(text);
                    return Some(packet);
                }
            }
        }
        let mut packet = json!({});
        packet["report"] = report;
        Some(packet)
    }

    // Group links remove repeated IDs, but each decision still carries its
    // full fields. Share exact field sets without merging identities or links.
    fn decision_templates(mut packet: Value) -> Option<Value> {
        let mut slots = BTreeMap::new();
        let mut texts = BTreeMap::new();
        let mut templates = Vec::new();
        let mut remaining = crate::memory_json::PROJECTION_BYTES;
        let mut plain = Some(Vec::new());
        let mut plain_remaining = remaining;
        let mut encode = |row: &mut Value| -> Option<()> {
            let mut entry = vec![row.get_mut("id")?.take()];
            let links = row.get_mut("replaced_by").map(Value::take);
            row.as_object_mut()?
                .retain(|key, _| !matches!(key.as_str(), "id" | "replaced_by"));
            // Distinct conditions, citations or dates need separate decisions,
            // even when the bulk of each template is the same long body.
            let mut fields = json!({});
            let mut names = 0;
            for (key, value) in row.as_object()? {
                let text = value.as_str()?;
                let next = texts.len();
                let slot = *texts.entry(text.to_owned()).or_insert(next);
                if slot == next {
                    remaining = remaining.checked_sub(text.len())?;
                }
                fields[key.as_str()] = Value::from(slot);
                names += key.len();
            }
            let index = *slots
                .entry(serde_json::to_string(&fields).ok()?)
                .or_insert(templates.len());
            if index == templates.len() {
                // Both encodings require these keys and every distinct text.
                remaining = remaining.checked_sub(names)?;
                templates.push(fields);
                if let Some(rows) = &mut plain {
                    if let Some(left) =
                        plain_remaining.checked_sub(serde_json::to_vec(row).ok()?.len())
                    {
                        plain_remaining = left;
                        rows.push(row.take());
                    } else {
                        plain = None;
                    }
                }
            }
            entry.push(Value::from(index));
            entry.extend(links);
            *row = Value::Array(entry);
            Some(())
        };
        let report = packet.get_mut("linked_report")?;
        for key in ["expired", "expiring", "unfinished_replacements"] {
            for entry in report.get_mut(key)?.as_array_mut()? {
                encode(entry)?;
            }
        }
        for key in ["duplicate_groups", "shared_source_groups"] {
            for group in report.get_mut(key)?.as_array_mut()? {
                for entry in group.get_mut("records")?.as_array_mut()? {
                    if !entry.is_string() {
                        encode(entry)?;
                    }
                }
            }
        }
        if let Some(rows) = plain {
            packet["templates"] = Value::Array(rows);
            if MemoryJson::projection_fits(&packet) {
                return Some(packet);
            }
        }
        let mut values = vec![Value::Null; texts.len()];
        for (text, index) in texts {
            values[index] = Value::String(text);
        }
        packet["templates"] = json!({});
        packet["templates"]["texts"] = Value::Array(values);
        packet["templates"]["rows"] = Value::Array(templates);
        if MemoryJson::projection_fits(&packet) {
            return Some(packet);
        }
        Self::index_members(packet.get_mut("linked_report")?)?;
        packet["templates"]["member_slots"] = Value::Bool(true);
        MemoryJson::projection_fits(&packet).then_some(packet)
    }

    // A date decision can recur as an unfinished replacement. Number each
    // identity once, before processing the groups in their presentation order.
    fn index_members(report: &mut Value) -> Option<()> {
        let mut slots = BTreeMap::new();
        for key in ["expired", "expiring", "unfinished_replacements"] {
            for row in report.get(key)?.as_array()? {
                let next = slots.len();
                slots
                    .entry(row.get(0)?.as_str()?.to_owned())
                    .or_insert(next);
            }
        }
        for key in ["duplicate_groups", "shared_source_groups"] {
            for group in report.get_mut(key)?.as_array_mut()? {
                let ids = group.as_object_mut()?.remove("ids")?;
                let records = group.get_mut("records")?.as_array_mut()?;
                if records.len() != ids.as_array()?.len() {
                    return None;
                }
                for (row, id) in records.iter_mut().zip(ids.as_array()?) {
                    let name = id.as_str()?;
                    if row.is_string() {
                        if row.as_str()? != name {
                            return None;
                        }
                        *row = Value::from(*slots.get(name)?);
                    } else {
                        let next = slots.len();
                        if row.get(0)? != id || slots.insert(name.to_owned(), next).is_some() {
                            return None;
                        }
                    }
                }
            }
        }
        Some(())
    }

    fn linked_report(mut report: Value) -> Option<Value> {
        // Callers establish unique live ids. Only link to entries already
        // present in a decision bucket, never to raw records.
        let mut known = BTreeSet::new();
        for key in ["expired", "expiring", "unfinished_replacements"] {
            for entry in report.get(key)?.as_array()? {
                known.insert(entry.get("id")?.as_str()?.to_owned());
            }
        }
        for key in ["duplicate_groups", "shared_source_groups"] {
            for group in report.get_mut(key)?.as_array_mut()? {
                for entry in group.get_mut("records")?.as_array_mut()? {
                    let id = entry.get("id")?.as_str()?.to_owned();
                    if !known.insert(id.clone()) {
                        *entry = Value::String(id);
                    }
                }
            }
        }
        Some(report)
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

    fn report_plan(records: &[Value], review: &Value, assemble: bool) -> Option<Value> {
        let mut plan = Self::plan_rows(records, review, "review", assemble)?;
        if assemble {
            let report = Self::assemble(&mut plan, review)?;
            plan["report"] = report;
        }
        // A record can occur in several buckets. Keep both index spaces so
        // the caller can materialize large reports without regrouping pairs.
        if review.get("render_days").is_some() && !MemoryJson::projection_fits(&plan) {
            if assemble && Self::unique_live_ids(records, plan.get("review")?)? {
                let report = plan.as_object_mut()?.remove("report")?;
                plan["linked_report"] = Self::linked_report(report)?;
                if MemoryJson::projection_fits(&plan) {
                    return Some(plan);
                }
            }
            plan.as_object_mut()?
                .retain(|key, _| matches!(key.as_str(), "review" | "relations"));
        }
        Some(plan)
    }

    fn unique_live_ids(records: &[Value], review: &Value) -> Option<bool> {
        // Preloaded records have no filename binding and can contain tied ids.
        let mut previous = None;
        for index in review.get("live")?.as_array()? {
            let row = records.get(usize::try_from(index.as_u64()?).ok()?)?;
            let id = row.get("id")?.as_str()?;
            if previous.is_some_and(|prior| prior >= id) {
                return Some(false);
            }
            previous = Some(id);
        }
        Some(true)
    }

    fn plan_rows(
        records: &[Value],
        review: &Value,
        date_key: &str,
        conditions: bool,
    ) -> Option<Value> {
        Self::build_plan(records, review, date_key, conditions, None)
    }

    fn build_plan(
        records: &[Value],
        review: &Value,
        date_key: &str,
        conditions: bool,
        texts: Option<GroupTexts<'_>>,
    ) -> Option<Value> {
        let review = review.as_object()?;
        let render_days = review.get("render_days").map(Value::as_u64);
        if review.len() != 3 + usize::from(render_days.is_some()) || render_days == Some(None) {
            return None;
        }
        for item in records {
            let row = item.as_object()?;
            if date_key == "review" {
                // Keep original indices without requiring inactive content.
                // Findings requires identifiers and dates for selected rows.
                if row.contains_key("status")
                    && (row.len() == 1 || (row.len() == 2 && row.contains_key("id")))
                {
                    continue;
                }
                let mut expected = 7;
                if conditions {
                    for key in ["applies_when", "not_when"] {
                        if let Some(value) = row.get(key) {
                            value.as_str()?;
                            expected += 1;
                        }
                    }
                }
                if row.len() != expected || !row.contains_key("replaces") {
                    return None;
                }
            }
            for key in ["id", "status", "scope", date_key] {
                row.get(key)?.as_str()?;
            }
            for key in ["body", "source"] {
                let value = row.get(key)?;
                if let Some(table) = &texts {
                    if usize::try_from(value.as_u64()?).ok()? >= table.slot_count() {
                        return None;
                    }
                } else {
                    value.as_str()?;
                }
            }
            if !matches!(&item["replaces"], Value::Null | Value::String(_)) {
                return None;
            }
        }
        let (indices, expired, expiring) = MemoryReview::findings(records, date_key, review)?;
        let live = indices
            .iter()
            .map(|&index| records.get(index))
            .collect::<Option<Vec<_>>>()?;
        let ids = live
            .iter()
            .map(|row| row.get("id")?.as_str())
            .collect::<Option<Vec<_>>>()?;
        let indexed = texts.is_some();
        let relations = match texts {
            Some(table) => Self::indexed_groups("report-text-groups", &live, &ids, table, true)?,
            None => Self::relations(live.iter().copied(), &ids)?,
        };
        let mut result = json!({});
        if let Some(Some(days)) = render_days {
            // Keep the input text slots in each decision, even when many
            // groups cite the same long body. Do not inflate the text table.
            if !indexed || Self::entries_may_fit(&relations, expired.len() + expiring.len())? {
                result["date_entries"] = Self::review_entries(records, &expired, &expiring, days)?;
                result["replacement_entries"] = Self::replacement_entries(&live, &relations)?;
                result["group_entries"] = Self::group_entries(&live, &relations)?;
            }
        }
        if date_key == "review" {
            result["review"] = json!({"live": indices, "expired": expired, "expiring": expiring});
            result["relations"] = relations;
            if indexed && !MemoryJson::projection_fits(&result) {
                if result.get("date_entries").is_some() {
                    result
                        .as_object_mut()?
                        .retain(|key, _| matches!(key.as_str(), "review" | "relations"));
                    if MemoryJson::projection_fits(&result) {
                        return Some(result);
                    }
                }
                return Self::report_positions(result, live.len());
            }
        }
        Some(result)
    }

    // Even an index-only plan can overflow when most rows replace another.
    // Preserve original positions for dates and live positions for relations.
    fn report_positions(mut plan: Value, live_count: usize) -> Option<Value> {
        fn span(column: &mut Value) -> Option<()> {
            let indices = column.as_array()?;
            if indices.len() < 8 {
                return Some(());
            }
            let first = indices.first()?.as_u64()?;
            let last = indices.last()?.as_u64()?;
            if first.abs_diff(last) != (indices.len() - 1) as u64 {
                return Some(());
            }
            for (offset, index) in indices.iter().enumerate() {
                let expected = if first < last {
                    first + offset as u64
                } else {
                    first - offset as u64
                };
                if index.as_u64()? != expected {
                    return Some(());
                }
            }
            *column = json!({"first":first, "last":last});
            Some(())
        }

        let mut columns = Vec::with_capacity(6);
        if let Some(review) = plan.get_mut("review") {
            for key in ["live", "expired", "expiring"] {
                let column = review.get_mut(key)?;
                span(column)?;
                columns.push(column.take());
            }
            plan = plan.get_mut("relations")?.take();
        }
        for key in ["duplicates", "shared_sources"] {
            let column = plan.get_mut(key)?;
            for group in column.as_array_mut()? {
                span(group)?;
            }
            columns.push(column.take());
        }
        let links = plan.get_mut("findings")?;
        for finding in links.as_array_mut()? {
            let index = finding.get_mut("index")?.take();
            let members = finding.get_mut("replacements")?.take();
            *finding = Value::Array(vec![index, members]);
        }
        columns.push(links.take());
        let mut result = json!({});
        result["positions"] = Value::Array(columns);
        if MemoryJson::projection_fits(&result) {
            return Some(result);
        }
        Self::dense_targets(result["positions"].as_array_mut()?.last_mut()?, live_count)?;
        MemoryJson::projection_fits(&result).then_some(result)
    }

    // When nearly every row is replaced, its index is implicit. Only forks
    // need an array. Gaps need an explicit null since slot zero is valid.
    fn dense_targets(links: &mut Value, live_count: usize) -> Option<()> {
        let pairs = links.as_array_mut()?;
        let count = pairs.len();
        if count == 0 || count > live_count {
            return None;
        }
        let mut targets = vec![Value::Null; live_count];
        let mut next = 0;
        for pair in pairs {
            let [row, members] = pair.as_array_mut()?.as_mut_slice() else {
                return None;
            };
            let index = usize::try_from(row.as_u64()?).ok()?;
            if index < next || index >= live_count {
                return None;
            }
            next = index + 1;
            targets[index] = match members.as_array()?.len() {
                0 => return None,
                1 => members.get_mut(0)?.take(),
                _ => members.take(),
            };
        }
        *links = json!({"count":count});
        links["targets"] = Value::Array(targets);
        Some(())
    }

    // Count every occurrence, not unique rows. Even empty strings and
    // single-digit slots must pay for the five mandatory fields.
    fn entries_may_fit(relations: &Value, dates: usize) -> Option<bool> {
        let minimum = r#"{"id":"","scope":"","body":0,"source":0,"review_on":""}"#.len();
        let mut count = dates.checked_add(relations.get("findings")?.as_array()?.len())?;
        for key in ["duplicates", "shared_sources"] {
            for group in relations.get(key)?.as_array()? {
                count = count.checked_add(group.as_array()?.len())?;
            }
        }
        Some(count <= crate::memory_json::PROJECTION_BYTES / minimum)
    }

    fn review_entries(
        records: &[Value],
        expired: &[usize],
        expiring: &[usize],
        days: u64,
    ) -> Option<Value> {
        let entries = |bucket: &[usize], reason: &str| {
            bucket
                .iter()
                .map(|&index| Self::report_entry(records.get(index)?, reason))
                .collect::<Option<Vec<_>>>()
        };
        let mut result = json!({});
        result["expired"] = Value::Array(entries(expired,
            "review date reached; recheck the source, then renew with `capture --replaces` and a new date, or `retire`")?);
        result["expiring"] = Value::Array(entries(
            expiring,
            &format!("review date within {days} days; renew or retire ahead of time"),
        )?);
        Some(result)
    }

    fn report_entry(row: &Value, reason: &str) -> Option<Value> {
        let mut entry = json!({"id":row.get("id")?, "scope":row.get("scope")?,
            "body":row.get("body")?, "source":row.get("source")?,
            "review_on":row.get("review_on").or_else(|| row.get("review"))?});
        for key in ["applies_when", "not_when"] {
            if let Some(value) = row.get(key) {
                entry[key] = value.clone();
            }
        }
        if !reason.is_empty() {
            entry["reason"] = json!(reason);
        }
        Some(entry)
    }

    fn live_row<'a>(live: &[&'a Value], index: &Value) -> Option<&'a Value> {
        live.get(usize::try_from(index.as_u64()?).ok()?).copied()
    }

    fn group_entries(live: &[&Value], relations: &Value) -> Option<Value> {
        let groups = |key: &str, reason: &str| {
            relations
                .get(key)?
                .as_array()?
                .iter()
                .map(|group| {
                    let indices = group.as_array()?;
                    let mut ids = Vec::with_capacity(indices.len());
                    let mut entries = Vec::with_capacity(indices.len());
                    for index in indices {
                        let row = Self::live_row(live, index)?;
                        ids.push(Value::from(row.get("id")?.as_str()?));
                        entries.push(Self::report_entry(row, "")?);
                    }
                    let mut result = json!({});
                    result["ids"] = Value::Array(ids);
                    result["reason"] = reason.into();
                    result["records"] = Value::Array(entries);
                    Some(result)
                })
                .collect::<Option<Vec<_>>>()
        };
        let mut result = json!({});
        result["duplicate_groups"] = Value::Array(groups("duplicates",
            "bodies share at least 80% of their words in overlapping scopes; merge with `capture --replaces <one>`, then retire the others")?);
        result["shared_source_groups"] = Value::Array(groups("shared_sources",
            "records cite the same source; open it and keep, merge or retire the ones that disagree")?);
        Some(result)
    }

    fn replacement_entries(live: &[&Value], relations: &Value) -> Option<Value> {
        let row_at = |index: &Value| Self::live_row(live, index);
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
        Some(Value::Array(rows))
    }

    fn row_ids(records: &[Value], width: usize) -> Option<Vec<&str>> {
        records
            .iter()
            .map(|row| {
                if row.as_object()?.len() != width {
                    return None;
                }
                row.get("id")?.as_str()
            })
            .collect()
    }

    fn report_relations(records: &[Value]) -> Option<Value> {
        let ids = Self::row_ids(records, 5)?;
        if records.iter().any(|row| row.get("replaces").is_none()) {
            return None;
        }
        Self::relations(records.iter(), &ids)
    }

    fn relations<'a>(
        records: impl Iterator<Item = &'a Value> + Clone,
        ids: &[&str],
    ) -> Option<Value> {
        let mut result = Self::normalized_report(records.clone(), ids)?;
        result["findings"] = MemoryUpkeep::linked_rows(records)?;
        Some(result)
    }

    fn text_slots(table: &Value) -> Option<GroupTexts<'_>> {
        // Bound reuse to the largest validated text field, the body.
        if let Some(encoded) = table.as_str() {
            return MemoryJson::utf8_texts(encoded, 500).map(GroupTexts::Whole);
        }
        if table.is_object() {
            return MemoryJson::text_fragments(table, 500).map(GroupTexts::Parts);
        }
        table
            .as_array()?
            .iter()
            .map(|value| {
                let text = value.as_str()?;
                (text.chars().count() <= 500).then_some(vec![text])
            })
            .collect::<Option<_>>()
            .map(GroupTexts::Parts)
    }

    // ASCII spaces end both word and final-sigma context. Normalize a shared
    // fragment once, retaining ordered tokens for sources and sets for bodies.
    fn indexed_groups(
        operation: &str,
        live: &[&Value],
        ids: &[&str],
        table: GroupTexts<'_>,
        links: bool,
    ) -> Option<Value> {
        let slots = match table {
            GroupTexts::Parts(slots) => slots,
            GroupTexts::Whole(mut texts) => {
                for text in &mut texts {
                    *text = MemoryTerms::normalize(text);
                }
                let ordered = texts
                    .iter()
                    .map(|s| s.split_ascii_whitespace().collect())
                    .collect();
                return Self::slot_groups(operation, live, ids, ordered, links);
            }
        };
        let mut normalized = BTreeMap::new();
        for &part in slots.iter().flatten() {
            normalized
                .entry(part)
                .or_insert_with(|| MemoryTerms::normalize(part));
        }
        let mut ordered = Vec::with_capacity(slots.len());
        // Non-ASCII whitespace within one part can produce many tokens.
        // Bound their combined expansion before building the matching index.
        let mut remaining = crate::memory_json::PROJECTION_BYTES;
        for parts in slots {
            let mut words = Vec::new();
            for part in parts {
                for token in normalized.get(part)?.split_ascii_whitespace() {
                    remaining = remaining.checked_sub(1)?;
                    words.push(token);
                }
            }
            ordered.push(words);
        }
        Self::slot_groups(operation, live, ids, ordered, links)
    }

    fn slot_groups(
        operation: &str,
        live: &[&Value],
        ids: &[&str],
        ordered: Vec<Vec<&str>>,
        links: bool,
    ) -> Option<Value> {
        let sources = || {
            let values = live
                .iter()
                .map(|row| ordered.get(usize::try_from(row.get("source")?.as_u64()?).ok()?));
            Self::source_components(ids, values)
        };
        if operation == "shared-source-text-groups" {
            return sources();
        }
        // Source order and repeated words matter. Only body comparisons
        // need token sets, even when a slot is shared by both columns.
        let tokens = vec![OnceCell::<BTreeSet<&str>>::new(); ordered.len()];
        let mut scopes = Vec::with_capacity(live.len());
        let mut bodies = Vec::with_capacity(live.len());
        for row in live {
            scopes.push(row.get("scope")?.as_str()?);
            let index = usize::try_from(row.get("body")?.as_u64()?).ok()?;
            let words = ordered.get(index)?;
            bodies.push(tokens[index].get_or_init(|| words.iter().copied().collect()));
        }
        let mut duplicates = Self::components(ids, &scopes, |index| bodies[index]);
        if operation == "duplicate-text-groups" {
            return Some(duplicates);
        }
        let mut result = json!({});
        result["duplicates"] = duplicates.get_mut("groups")?.take();
        result["shared_sources"] = sources()?.get_mut("groups")?.take();
        if links {
            result["findings"] = MemoryUpkeep::linked_rows(live.iter().copied())?;
        }
        Some(result)
    }

    fn tokens(text: &str) -> BTreeSet<&str> {
        text.split(' ').filter(|part| !part.is_empty()).collect()
    }

    fn report_groups(records: &[Value]) -> Option<Value> {
        Self::normalized_report(records.iter(), &Self::row_ids(records, 4)?)
    }

    fn normalized_report<'a>(
        records: impl Iterator<Item = &'a Value> + Clone,
        ids: &[&str],
    ) -> Option<Value> {
        let mut result = json!({});
        result["duplicates"] = Self::normalized(records.clone(), ids, true)?
            .get_mut("groups")?
            .take();
        result["shared_sources"] = Self::normalized(records, ids, false)?
            .get_mut("groups")?
            .take();
        Some(result)
    }

    fn text_groups(records: &[Value], duplicate: bool) -> Option<Value> {
        let ids = Self::row_ids(records, if duplicate { 3 } else { 2 })?;
        Self::normalized(records.iter(), &ids, duplicate)
    }

    fn normalized<'a>(
        records: impl Iterator<Item = &'a Value> + Clone,
        ids: &[&str],
        duplicate: bool,
    ) -> Option<Value> {
        if !duplicate {
            return Self::source_components(
                ids,
                records.map(|row| Some(MemoryTerms::normalize(row.get("source")?.as_str()?))),
            );
        }
        let text = records
            .clone()
            .map(|row| Some(MemoryTerms::normalize(row.get("body")?.as_str()?)))
            .collect::<Option<Vec<_>>>()?;
        let scopes = records
            .map(|row| row.get("scope")?.as_str())
            .collect::<Option<Vec<_>>>()?;
        let tokens = text.iter().map(|s| Self::tokens(s)).collect::<Vec<_>>();
        Some(Self::duplicate_components(ids, &scopes, &tokens))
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
        Some(Self::duplicate_components(&ids, &scopes, &token_sets))
    }

    fn duplicate_components(ids: &[&str], scopes: &[&str], token_sets: &[BTreeSet<&str>]) -> Value {
        Self::components(ids, scopes, |index| &token_sets[index])
    }

    fn components<'a>(
        ids: &[&str],
        scopes: &[&str],
        tokens_at: impl Fn(usize) -> &'a BTreeSet<&'a str>,
    ) -> Value {
        let mut parent: Vec<usize> = (0..ids.len()).collect();
        // A match shares at least 4/5 of each set. Its first common token
        // occurs within the first floor(n/5)+1 tokens in both sorted sets.
        let mut postings: BTreeMap<&str, Vec<usize>> = BTreeMap::new();
        let mut visited = vec![usize::MAX; ids.len()];
        'rows: for right in 0..ids.len() {
            let tokens = tokens_at(right);
            for &token in tokens.iter().take(tokens.len() / MISMATCH_DENOMINATOR + 1) {
                let prior = postings.entry(token).or_default();
                for &left in prior.iter() {
                    if visited[left] == right {
                        continue;
                    }
                    visited[left] = right;
                    if !Self::scopes_overlap(scopes[left], scopes[right]) {
                        continue;
                    }
                    let other = tokens_at(left);
                    let larger = other.len().max(tokens.len());
                    if other.len().min(tokens.len()) < larger - larger / MISMATCH_DENOMINATOR {
                        continue;
                    }
                    let similarity = Self::jaccard(other, tokens);
                    if similarity >= DUPLICATE_JACCARD {
                        let left_root = Self::root(&mut parent, left);
                        let right_root = Self::root(&mut parent, right);
                        parent[right_root] = left_root;
                        // Identical nonempty sets in the same scope have the
                        // same neighbors. Only the first needs a posting.
                        if similarity == 1.0 && scopes[left] == scopes[right] {
                            continue 'rows;
                        }
                    }
                }
                prior.push(right);
            }
        }
        let mut slots: Vec<Option<usize>> = vec![None; ids.len()];
        let mut components: Vec<Vec<usize>> = Vec::new();
        for index in 0..ids.len() {
            let root = Self::root(&mut parent, index);
            match slots[root] {
                Some(slot) => components[slot].push(index),
                None => {
                    slots[root] = Some(components.len());
                    components.push(vec![index]);
                }
            }
        }
        Self::order_groups(ids, components)
    }

    fn shared_source_groups(records: &[Value]) -> Option<Value> {
        let ids = Self::row_ids(records, 2)?;
        Self::source_components(&ids, records.iter().map(|row| row.get("source")?.as_str()))
    }

    fn source_components<T: Ord>(
        ids: &[&str],
        sources: impl Iterator<Item = Option<T>>,
    ) -> Option<Value> {
        let mut first = BTreeMap::new();
        let mut groups = BTreeMap::new();
        for (index, source) in sources.enumerate() {
            let start = *first.entry(source?).or_insert(index);
            if start != index {
                groups
                    .entry(start)
                    .or_insert_with(|| vec![start])
                    .push(index);
            }
        }
        // Equal id lists retain Python's first-source order, even if the
        // second occurrence of another group was seen earlier.
        Some(Self::order_groups(ids, groups.into_values().collect()))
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

#[test]
fn standalone_group_slots_keep_original_positions_and_relations() {
    // IDs 4, 2, 3, 1 in input order. Only the first row replaces the last.
    let ids = json!({"unlinked":"AAAAAAAAAAQAAAAAAAAAAgAAAAAAAAADAAAAAAAAAAE"});
    let mut request = json!({"unicode":MemoryTerms::version(), "packed":true,
        "texts":["retry", "Docs!", "docs"], "records":[[0,0,1],[1,0,2]],
        "id_bytes":{"scopes":["task","all"],"group_rows":{"ids":ids, "slots":"AAEAAQ"}}});
    let run = |p: &Value| MemoryConsolidation::evaluate("report-text-groups", p);
    let mut expected = json!({"duplicates":[[3,1,2,0]],"shared_sources":[[3,1,2,0]]});
    assert_eq!(run(&request), Some(expected.clone()));
    for (pointer, value) in [
        ("/id_bytes/scopes", json!(["task"])),
        ("/id_bytes/scopes", json!(["task", "all", "extra"])),
        ("/id_bytes/scopes/1", json!("x".repeat(42))),
        ("/id_bytes/group_rows/slots", json!("AAEA")),
        ("/id_bytes/group_rows/slots", json!("AAEAAQA")),
        ("/id_bytes/group_rows/ids/unlinked", json!("AA")),
        ("/records/0/0", json!(1)),
        ("/records/1/1", json!(true)),
    ] {
        let mut bad = request.clone();
        *bad.pointer_mut(pointer).unwrap() = value;
        assert!(run(&bad).is_none(), "{pointer}");
    }
    let mut shared = request.clone();
    shared["records"] = json!([[1]]);
    shared["id_bytes"] = json!({"scopes":[], "group_rows":{"ids":ids, "runs":[4]}});
    let sources = |p: &Value| MemoryConsolidation::evaluate("shared-source-text-groups", p);
    assert_eq!(sources(&shared), Some(json!({"groups":[[3,1,2,0]]})));
    for count in [3, 5, u64::MAX] {
        shared["id_bytes"]["group_rows"]["runs"][0] = json!(count);
        assert!(sources(&shared).is_none());
    }
    request["relations"] = json!(true);
    assert!(run(&request).is_none());
    request["id_bytes"]["group_rows"]["ids"] =
        json!("AQAAAAAAAAAEAAAAAAAAAAEAAAAAAAAAAAIAAAAAAAAAAAMAAAAAAAAAAAE");
    expected["findings"] = json!([{"index":3,"replacements":[0]}]);
    assert_eq!(run(&request), Some(expected));
}
