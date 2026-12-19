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
    if operation == "store-analysis" && fields.contains_key("query") {
        if fields.contains_key("binding") || fields.get("output")?.as_bool()? != true {
            return None;
        }
        let binding = query_binding(fields.remove("query")?, fields.get("unicode")?)?;
        fields.insert("binding".into(), binding);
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
    let output = match payload.as_object_mut()?.remove("output") {
        Some(Value::Bool(true)) => true,
        None => false,
        _ => return None,
    };
    let selection = MemoryAnalysis::evaluate("analysis-recall", &payload)?;
    let unicode = payload.get_mut("unicode")?.take();
    let mut result = shortlist(payload, &selection)?;
    if output {
        // Keep the original records for Python's workspace and source checks.
        let mut selected = json!({"unicode":unicode});
        selected["records"] = result.get_mut("items")?.take();
        let projected = MemoryAnalysis::evaluate("analysis-output", &selected);
        result["items"] = selected.get_mut("records")?.take();
        if let Some(mut projected) = projected {
            result["rows"] = projected.get_mut("rows")?.take();
            // Leave room for the private envelope. A large combined response
            // can still reuse this selection via the separate output probe.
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
    if let Some(raw) = payload.as_object_mut()?.remove("raw") {
        if operation != "store-recall" || render || !raw.as_bool()? {
            return None;
        }
        let selection = MemoryRecall::evaluate("recall", &payload)?;
        return shortlist(payload, &selection);
    }
    let result = match operation {
        "store-recall" => recall(payload)?,
        "store-history" => MemoryHistory::store_items(payload)?,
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

fn shortlist(mut payload: Value, selection: &Value) -> Option<Value> {
    let records = payload.get_mut("records")?.as_array_mut()?;
    let indices = selection.get("indices")?.as_array()?;
    let mut items = Vec::with_capacity(indices.len());
    for index in indices {
        let row = records.get_mut(usize::try_from(index.as_u64()?).ok()?)?;
        // Each ranked position is unique, even when record ids repeat.
        row.as_object()?;
        items.push(row.take());
    }
    let mut result = json!({});
    result["items"] = Value::Array(items);
    Some(result)
}

fn recall(payload: Value) -> Option<Value> {
    let selection = MemoryRecall::evaluate("recall", &payload)?;
    let records = payload.get("records")?.as_array()?;
    let indices = selection.get("indices")?.as_array()?;
    let targets = indices
        .iter()
        .filter_map(|index| {
            records
                .get(usize::try_from(index.as_u64()?).ok()?)?
                .get("replaces")?
                .as_str()
        })
        .collect();
    let by_id = MemoryContext::predecessors(records, targets);
    // Resolve links before moving rows so every lookup sees the full store.
    let mut annotations = Vec::with_capacity(indices.len());
    for index in indices {
        let row = records.get(usize::try_from(index.as_u64()?).ok()?)?;
        let previous = if let Some(old) = row["replaces"].as_str().and_then(|id| by_id.get(id)) {
            json!({"previously":MemoryContext::previous_body(old, 160)?})
        } else {
            json!({})
        };
        annotations.push(previous);
    }
    let mut result = shortlist(payload, &selection)?;
    for (row, previous) in result
        .get_mut("items")?
        .as_array_mut()?
        .iter_mut()
        .zip(annotations)
    {
        *row = Value::Array(vec![row.take(), previous]);
    }
    Some(result)
}

#[cfg(test)]
#[path = "memory_store_analysis_tests.rs"]
mod analysis_tests;
#[cfg(test)]
#[path = "memory_store_listing_tests.rs"]
mod listing_tests;
