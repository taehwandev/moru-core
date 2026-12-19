//! owner: text-only guidance projections; allowed imports: sibling anatomy and reference rules and JSON; forbidden imports: filesystem, path requests and network; callers/tests: Markdown and standalone guidance batches; verification: optional and required node failures and mixed groups
use super::super::doc_node_anatomy::node_body::NodeBody;
use serde_json::{json, Value};

// Callers validate their own envelopes. Never forward a Markdown request to the path reader.
pub(in super::super) fn project(input: &Value, require_nodes: bool) -> Option<Value> {
    let mut result = json!({});
    result["rows"] = super::text_rows(input)?;
    if let Some(nodes) = nodes(input, &result["rows"]) {
        result["nodes"] = nodes;
    } else if require_nodes {
        return None;
    }
    Some(result)
}

fn nodes(input: &Value, rows: &Value) -> Option<Value> {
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
    let mut nodes = Vec::with_capacity(indices.len());
    let mut next = 0;
    for index in indices {
        let index = usize::try_from(index.as_u64()?).ok()?;
        if index < next {
            return None;
        }
        next = index.checked_add(1)?;
        let node = NodeBody::parse(texts.get(index)?.as_str()?, true)?;
        // A backtick in the header can pair with one in the body. Only
        // reuse whole-document tokens when the two source ranges coincide.
        let literal = |raw: &&str| !raw.contains('<') && !raw.contains('*');
        let literals: Vec<_> = if node.start == 0 {
            rows.get(index)?
                .get("inline")?
                .as_array()?
                .iter()
                .filter_map(Value::as_str)
                .filter(literal)
                .collect()
        } else {
            super::inline_refs(node.body)
                .into_iter()
                .filter(literal)
                .collect()
        };
        nodes.push(Value::Array(vec![
            json!(node.start),
            node.facts,
            json!(literals),
        ]));
    }
    Some(Value::Array(nodes))
}
