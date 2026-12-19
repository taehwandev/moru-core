//! owner: Store-backed memory profiles; allowed imports: JSON and existing memory probes;
//! forbidden imports: writes, providers, Git freshness and lifecycle authority;
//! callers/tests: MemoryProcess and project-memory CLI/library; verification: native/reference parity.
use crate::{
    memory_analysis::MemoryAnalysis, memory_consolidation::MemoryConsolidation,
    memory_context::MemoryContext, memory_files::MemoryFiles, memory_history::MemoryHistory,
    memory_json::MemoryJson, memory_recall::MemoryRecall,
};
use serde_json::{json, Value};
use std::collections::HashMap;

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
    let mut scan = MemoryFiles::evaluate("scan", &file_packet)?;
    let records = scan.as_object_mut()?.remove("records")?;
    if fields.contains_key("records") {
        return None;
    }
    fields.insert("records".into(), records);
    match operation {
        "store-recall" | "store-history" | "store-context" => listing(operation, payload),
        "store-analysis" => analysis(payload),
        "store-consolidate" => MemoryConsolidation::store_report(&payload, scan.get("unreadable")?),
        _ => None,
    }
}

fn analysis(mut payload: Value) -> Option<Value> {
    let output = match payload.as_object_mut()?.remove("output") {
        Some(Value::Bool(true)) => true,
        None => false,
        _ => return None,
    };
    let selection = MemoryAnalysis::evaluate("analysis-recall", &payload)?;
    let mut result = shortlist(&payload, selection)?;
    if output {
        // Keep the original records for Python's workspace and source checks.
        let mut selected = json!({"unicode":payload.get("unicode")?});
        selected["records"] = result.get_mut("items")?.take();
        let projected = MemoryAnalysis::evaluate("analysis-output", &selected);
        result["items"] = selected.get_mut("records")?.take();
        if let Some(mut projected) = projected {
            result["rows"] = projected.get_mut("rows")?.take();
            // Leave room for the private envelope. A large combined response
            // can still reuse this selection via the separate output probe.
            if serde_json::to_vec(&result).ok()?.len() + 64 > 1024 * 1024 {
                result.as_object_mut()?.remove("rows");
            }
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
    if let Some(raw) = payload.as_object_mut()?.remove("raw") {
        if operation != "store-recall" || render || !raw.as_bool()? {
            return None;
        }
        return shortlist(&payload, MemoryRecall::evaluate("recall", &payload)?);
    }
    let result = match operation {
        "store-recall" => recall(&payload)?,
        "store-history" => history(&payload)?,
        _ => return None,
    };
    if render {
        if let Some(text) = command_text(operation, result.get("items")?) {
            return Some(json!({"text":text}));
        }
    }
    Some(result)
}

fn command_text(operation: &str, items: &Value) -> Option<String> {
    let text = if operation == "store-recall" {
        let pairs = items.as_array()?;
        // Preserve the entire ordered source-status batch and its shared cache.
        if pairs
            .iter()
            .any(|pair| pair[0].get("source_files").is_some())
        {
            return None;
        }
        let mut merged = Vec::with_capacity(pairs.len());
        for pair in pairs {
            let mut record = pair[0].clone();
            record.as_object_mut()?.extend(pair[1].as_object()?.clone());
            merged.push(record);
        }
        MemoryJson::command_output(&Value::Array(merged))?
    } else {
        MemoryJson::command_output(items)?
    };
    // Escaping the inner JSON can exceed the one-MiB response limit even
    // when the original rows fit. Keep the rows instead of rescanning.
    let escapes = text.bytes().filter(|&b| matches!(b, b'"' | b'\\')).count();
    (text.len() + escapes + 64 <= 1024 * 1024).then_some(text)
}

fn shortlist(payload: &Value, selection: Value) -> Option<Value> {
    let records = payload.get("records")?.as_array()?;
    let selected = selection
        .get("indices")?
        .as_array()?
        .iter()
        .map(|index| records.get(usize::try_from(index.as_u64()?).ok()?))
        .collect::<Option<Vec<_>>>()?;
    Some(json!({"items":selected}))
}

fn recall(payload: &Value) -> Option<Value> {
    let selection = MemoryRecall::evaluate("recall", payload)?;
    let records = payload.get("records")?.as_array()?;
    let by_id: HashMap<_, _> = records
        .iter()
        .map(|row| (row["id"].as_str(), row))
        .collect();
    let items = selection
        .get("indices")?
        .as_array()?
        .iter()
        .map(|index| {
            let row = records.get(usize::try_from(index.as_u64()?).ok()?)?;
            let previous = if let Some(old) = by_id.get(&row["replaces"].as_str()) {
                let body = old["body"].as_str()?;
                let text = if body.chars().count() > 160 {
                    body.chars().take(159).chain(['…']).collect::<String>()
                } else {
                    body.to_owned()
                };
                json!({"previously":text})
            } else {
                json!({})
            };
            Some(json!([row, previous]))
        })
        .collect::<Option<Vec<_>>>()?;
    Some(json!({"items":items}))
}

fn history(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 4 {
        return None;
    }
    let records = payload.get("records")?.as_array()?;
    let fields = payload.get("fields")?.as_array()?;
    let links: Vec<_> = records.iter().map(|row| json!({
        "id":row["id"], "replaces":row["replaces"], "replaced_by":row["replaced_by"],
        "keys":row.as_object().into_iter().flat_map(|object| object.keys()).collect::<Vec<_>>()
    })).collect();
    let selection = MemoryHistory::evaluate(&json!({
        "unicode":payload.get("unicode")?, "record_id":payload.get("record_id")?,
        "records":links, "fields":fields
    }))?;
    let indices = selection.get("indices")?.as_array()?;
    let projections = selection.get("fields")?.as_array()?;
    let items = indices
        .iter()
        .zip(projections)
        .map(|(index, projection)| {
            let record = records.get(usize::try_from(index.as_u64()?).ok()?)?;
            let mut item = serde_json::Map::new();
            for position in projection.as_array()? {
                let key = fields
                    .get(usize::try_from(position.as_u64()?).ok()?)?
                    .as_str()?;
                item.insert(key.into(), record.get(key)?.clone());
            }
            Some(Value::Object(item))
        })
        .collect::<Option<Vec<_>>>()?;
    Some(json!({"items":items}))
}

#[cfg(test)]
#[path = "memory_store_analysis_tests.rs"]
mod analysis_tests;
#[cfg(test)]
#[path = "memory_store_listing_tests.rs"]
mod listing_tests;
