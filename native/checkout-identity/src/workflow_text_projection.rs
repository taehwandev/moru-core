//! owner: text-only guidance projections; allowed imports: sibling anatomy and reference rules and JSON; forbidden imports: filesystem, path requests and network; callers/tests: Markdown and standalone guidance batches; verification: optional and required node failures and mixed groups
use super::super::node_anatomy_batch;
use serde_json::{json, Value};

// Callers validate their own envelopes. Never forward a Markdown request to the path reader.
pub(in super::super) fn project(input: &Value, require_nodes: bool) -> Option<Value> {
    let mut result = json!({});
    result["rows"] = super::text_rows(input)?;
    if let Some(nodes) = nodes(input) {
        result["nodes"] = nodes;
    } else if require_nodes {
        return None;
    }
    Some(result)
}

fn nodes(input: &Value) -> Option<Value> {
    let indices = input.get("nodes")?.as_array()?;
    let field = if input.get("long_texts").is_some() {
        "long_texts"
    } else {
        "texts"
    };
    let texts = input.get(field)?.as_array()?;
    if texts.len() > 16 || indices.is_empty() || indices.len() > texts.len() {
        return None;
    }
    let mut selected = Vec::new();
    let mut next = 0;
    for index in indices {
        let index = usize::try_from(index.as_u64()?).ok()?;
        if index < next {
            return None;
        }
        selected.push(texts.get(index)?.as_str()?);
        next = index + 1;
    }
    let anatomy = node_anatomy_batch::validate(&json!({"nodes":selected,"unicode":true}))?;
    let mut nodes = Vec::new();
    for (text, facts) in selected.iter().zip(anatomy["rows"].as_array()?) {
        let start = usize::try_from(facts[0].as_u64()?).ok()?;
        // Preserve Python character offsets on the wire. Slice Rust strings at UTF-8 boundaries.
        let byte = if start == 0 || text.is_ascii() {
            start
        } else {
            text.char_indices()
                .map(|(index, _)| index)
                .chain(std::iter::once(text.len()))
                .nth(start)?
        };
        let literals: Vec<_> = super::inline_refs(text.get(byte..)?)
            .into_iter()
            .filter(|raw| !raw.contains('<') && !raw.contains('*'))
            .collect();
        nodes.push(json!([start, facts[1], literals]));
    }
    Some(Value::Array(nodes))
}
