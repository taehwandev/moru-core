//! owner: Store-backed memory profiles; allowed imports: JSON and existing memory probes;
//! forbidden imports: writes, providers, Git freshness and lifecycle authority;
//! callers/tests: MemoryProcess and project-memory CLI/library; verification: native/reference parity.
use crate::{
    memory_analysis::MemoryAnalysis, memory_consolidation::MemoryConsolidation,
    memory_context::MemoryContext, memory_files::MemoryFiles, memory_history::MemoryHistory,
    memory_json::MemoryJson, memory_recall::MemoryRecall,
};
use serde_json::{json, Value};

pub(super) fn evaluate(operation: &str, mut payload: Value) -> Option<Value> {
    let fields = payload.as_object_mut()?;
    let file_packet = json!({"path":fields.remove("path")?, "unicode":fields.get("unicode")?});
    if operation == "store-approve" {
        if fields.len() != 1 {
            return None;
        }
        let file = MemoryFiles::evaluate("record", &file_packet)?;
        let record = file.get("record")?;
        if record.is_null() {
            return Some(json!({"missing":true}));
        }
        let record = record.as_object()?;
        return Some(json!({"text":MemoryJson::command_output(&Value::Object(record.clone()))?}));
    }
    let query = operation == "store-analysis" && fields.contains_key("query");
    if fields.contains_key("recall_only") && !query {
        return None;
    }
    if query {
        if fields.contains_key("binding") || fields.get("output")?.as_bool()? != true {
            return None;
        }
        let binding = query_binding(fields.remove("query")?, fields.get("unicode")?)?;
        fields.insert("binding".into(), binding);
    }
    let mut scan = if let Some(required) = fields.get("require_record") {
        if operation != "store-history" || !required.as_bool()? || fields.len() != 4 {
            return None;
        }
        let mut request = file_packet;
        request["record_id"] = fields.get("record_id")?.clone();
        MemoryFiles::evaluate("history-scan", &request)?
    } else {
        MemoryFiles::evaluate("scan", &file_packet)?
    };
    let records = scan.as_object_mut()?.remove("records")?;
    if fields.contains_key("records") {
        return None;
    }
    fields.insert("records".into(), records);
    match operation {
        "store-recall" | "store-history" | "store-context" => listing(operation, payload),
        "store-analysis" if query => grouped_inputs(analysis(payload)?),
        "store-analysis" => analysis(payload),
        "store-consolidate" => MemoryConsolidation::store_report(&payload, scan.get("unreadable")?),
        _ => None,
    }
}

// The workspace captures its current inputs only after finding candidates.
// Preserve rank within each exact fingerprint without reading the workspace.
fn grouped_inputs(mut result: Value) -> Option<Value> {
    let key = if result.get("plans").is_some() {
        "plans"
    } else if result["rows"].is_array() {
        "rows"
    } else {
        return Some(result);
    };
    // Key-packed rows retain the original inputs value in their analysis
    // column even when the question and context themselves are slots.
    let columns = match result.get("item_texts") {
        Some(table) if table.is_object() => {
            Some(super::MemoryProcess::field_columns(table, "analysis")?)
        }
        _ => None,
    };
    let mut groups = std::collections::BTreeMap::<&str, Vec<usize>>::new();
    for (i, item) in result.get("items")?.as_array()?.iter().enumerate() {
        let binding = if let Some(columns) = &columns {
            let layout = usize::try_from(item.get(0)?.as_u64()?).ok()?;
            let index = (*columns.get(layout)?)?;
            item.get(index + 1)?
        } else {
            item.get("analysis")?
        };
        let inputs = binding.get("inputs")?.as_str()?;
        groups.entry(inputs).or_default().push(i);
    }
    if groups.len() < 2 {
        return Some(result);
    }
    let groups = serde_json::to_value(groups).ok()?;
    let rows = result[key].take();
    result[key] = json!({});
    result[key]["values"] = rows;
    result[key]["groups"] = groups;
    if !MemoryJson::projection_fits(&result) {
        let rows = result[key]["values"].take();
        result[key] = rows;
    }
    Some(result)
}

fn query_binding(query: Value, unicode: &Value) -> Option<Value> {
    if unicode.as_str()? != crate::memory_terms::MemoryTerms::version()
        || query.as_object()?.len() != 2
    {
        return None;
    }
    MemoryAnalysis::query_identity(
        query.get("question")?.as_str()?,
        query.get("context")?.as_str()?,
    )
}

fn analysis(mut payload: Value) -> Option<Value> {
    let recall_only = match payload.as_object_mut()?.remove("recall_only") {
        Some(Value::Bool(true)) if payload.get("output")?.as_bool()? => true,
        None => false,
        _ => return None,
    };
    let (indices, output) = MemoryAnalysis::selection(&payload)?;
    let mut result = shortlist(payload, &indices)?;
    if output {
        // The selection already validated Unicode. Borrow the original records
        // without moving them out of the workspace evidence response.
        if let Some(rows) = MemoryAnalysis::project_rows(result.get("items")?.as_array()?.iter()) {
            if recall_only {
                // Selection needs dates, state and replacement edges. From here
                // on the trusted reader only checks the binding, source evidence
                // and the original values of the projected output fields.
                let items = result.get_mut("items")?.as_array_mut()?;
                for (record, row) in items.iter_mut().zip(rows.as_array()?) {
                    let output = row.get("item")?.as_object()?;
                    record.as_object_mut()?.retain(|name, _| {
                        matches!(name.as_str(), "analysis" | "scope" | "source_files")
                            || (name != "analysis_status" && output.contains_key(name))
                    });
                }
            }
            result["rows"] = rows;
            if MemoryJson::projection_fits(&result) {
                return Some(result);
            }
            // Give the selected records their ordinary transport compression
            // before dropping the exact output costs. Never project slot IDs.
            let rows = result.as_object_mut()?.remove("rows")?;
            result = super::MemoryProcess::record_reply(result)?;
            result["rows"] = rows;
            MemoryAnalysis::bound_projection(&mut result)?;
        }
    }
    Some(result)
}

fn listing(operation: &str, mut payload: Value) -> Option<Value> {
    if operation == "store-context" {
        if !payload.get("render")?.as_bool()? {
            return None;
        }
        return MemoryContext::evaluate(&payload);
    }
    let render = match payload.as_object_mut()?.remove("render") {
        Some(Value::Bool(true)) => true,
        None => false,
        _ => return None,
    };
    let prepare = match payload.as_object_mut()?.remove("prepare_sources") {
        Some(Value::Bool(true)) if render && operation == "store-recall" => true,
        None => false,
        _ => return None,
    };
    if let Some(raw) = payload.as_object_mut()?.remove("raw") {
        if operation != "store-recall" || render || !raw.as_bool()? {
            return None;
        }
        return recall(payload, true);
    }
    let result = match operation {
        "store-recall" => recall(payload, false)?,
        "store-history" => MemoryHistory::store_items(payload)?,
        _ => return None,
    };
    if render {
        if let Some(text) = command_text(operation, result.get("items")?) {
            return Some(json!({"text":text}));
        }
        if prepare {
            if let Some(packet) = source_rows(result.get("items")?.as_array()?) {
                return Some(packet);
            }
        }
    }
    Some(result)
}

// The workspace supplies source_status, unverified_sources and warning.
// Put status in the same sorted suffix. Unknown interleaved keys, floats
// and over-budget text retain the original, unmodified pair response.
fn source_rows(pairs: &[Value]) -> Option<Value> {
    let mut sourced = pairs
        .iter()
        .filter(|pair| pair[0].get("source_files").is_some());
    sourced.next()?;
    source_packet(pairs, false).or_else(|| {
        sourced.next()?;
        source_packet(pairs, true)
    })
}

fn source_packet(pairs: &[Value], share_files: bool) -> Option<Value> {
    let mut remaining = crate::memory_json::PROJECTION_BYTES;
    let mut rows = Vec::with_capacity(pairs.len());
    let mut groups = std::collections::BTreeMap::new();
    let mut table = Vec::new();
    let mut slots = Vec::with_capacity(pairs.len());
    let mut repeated = false;
    for pair in pairs {
        let mut fields = pair[0].as_object()?.clone();
        fields.extend(pair[1].as_object()?.clone());
        let status = if let Some(files) = pair[0].get("source_files") {
            let state = fields.remove("status")?;
            if fields.keys().any(|key| key.as_str() >= "source_status") {
                return None;
            }
            // The order of the evidence is also the order of warning paths.
            let key = files
                .as_array()?
                .iter()
                .map(|f| Some((f.get("path")?.as_str()?, f.get("blob")?.as_str()?)))
                .collect::<Option<Vec<_>>>()?;
            let next = groups.len();
            let slot = *groups.entry(key).or_insert(next);
            if share_files {
                // Move this field into the sorted workspace suffix only when
                // no stored key would have to follow it in the rendered row.
                let value = fields.remove("source_files")?;
                if fields.keys().any(|key| key.as_str() >= "source_files") {
                    return None;
                }
                if slot == next {
                    remaining = remaining.checked_sub(serde_json::to_vec(&value).ok()?.len())?;
                    table.push(value);
                } else if table.get(slot)? != &value {
                    return None;
                }
            }
            repeated |= slot != next;
            slots.push(Value::from(slot));
            state
        } else {
            slots.push(Value::Null);
            Value::Null
        };
        let text = MemoryJson::command_output(&Value::Object(fields))?;
        remaining = remaining.checked_sub(text.len())?;
        rows.push(Value::Array(vec![Value::String(text), status]));
    }
    let mut result = json!({});
    result["source_rows"] = Value::Array(rows);
    if share_files {
        if !repeated {
            return None;
        }
        result["source_groups"] = Value::Array(table);
        result["source_slots"] = Value::Array(slots);
        return MemoryJson::projection_fits(&result).then_some(result);
    }
    if repeated {
        result["source_slots"] = Value::Array(slots);
        if MemoryJson::projection_fits(&result) {
            return Some(result);
        }
        result.as_object_mut()?.remove("source_slots");
    }
    MemoryJson::projection_fits(&result).then_some(result)
}

fn command_text(operation: &str, items: &Value) -> Option<String> {
    let rows = items.as_array()?;
    let recall = operation == "store-recall";
    if recall
        && rows
            .iter()
            .any(|pair| pair[0].get("source_files").is_some())
    {
        return None;
    }
    // Reserve both brackets and the transport envelope. Keep the unmodified
    // pairs available if even the last escaped row pushes us over the limit.
    let mut remaining = 1024usize * 1024 - 64 - 2;
    let mut text = String::from("[");
    for (index, row) in rows.iter().enumerate() {
        let rendered = if !recall {
            MemoryJson::command_output(row)?
        } else if row[1].as_object()?.is_empty() {
            MemoryJson::command_output(&row[0])?
        } else {
            let mut merged = row[0].clone();
            merged.as_object_mut()?.extend(row[1].as_object()?.clone());
            MemoryJson::command_output(&merged)?
        };
        let escapes = rendered
            .bytes()
            .filter(|&b| matches!(b, b'"' | b'\\'))
            .count();
        let separator = if index == 0 { "" } else { ", " };
        remaining = remaining.checked_sub(separator.len() + rendered.len() + escapes)?;
        text.push_str(separator);
        text.push_str(&rendered);
    }
    text.push(']');
    Some(text)
}

fn shortlist(mut payload: Value, indices: &[usize]) -> Option<Value> {
    let records = payload.get_mut("records")?.as_array_mut()?;
    let mut items = Vec::with_capacity(indices.len());
    for &index in indices {
        let row = records.get_mut(index)?;
        // Each ranked position is unique, even when record ids repeat.
        row.as_object()?;
        items.push(row.take());
    }
    let mut result = json!({});
    result["items"] = Value::Array(items);
    Some(result)
}

fn recall(mut payload: Value, raw: bool) -> Option<Value> {
    let indices = MemoryRecall::rank_payload(&payload)?;
    if raw {
        return shortlist(payload, &indices);
    }
    let records = payload.get_mut("records")?.as_array_mut()?;
    let mut items = Vec::with_capacity(indices.len());
    {
        let targets = indices
            .iter()
            .filter_map(|&i| records.get(i)?.get("replaces")?.as_str())
            .collect();
        let by_id = MemoryContext::predecessors(records, targets);
        // Resolve links while the entire store is intact, then move each
        // ranked record into its reserved slot.
        for &index in &indices {
            let row = records.get(index)?;
            let mut previous = json!({});
            if let Some(old) = row["replaces"].as_str().and_then(|id| by_id.get(id)) {
                previous["previously"] = MemoryContext::previous_body(old, 160)?;
            }
            items.push(Value::Array(vec![Value::Null, previous]));
        }
        for (pair, index) in items.iter_mut().zip(indices) {
            pair[0] = records.get_mut(index)?.take();
        }
    }
    let mut result = json!({});
    result["items"] = Value::Array(items);
    Some(result)
}

#[cfg(test)]
#[path = "memory_store_analysis_tests.rs"]
mod analysis_tests;
#[cfg(test)]
#[path = "memory_store_listing_tests.rs"]
mod listing_tests;
