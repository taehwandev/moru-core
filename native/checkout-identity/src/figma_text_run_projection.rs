//! owner: text override traversal from parsed Figma nodes; allowed imports: parent run helpers, ordered JSON and std;
//! forbidden imports: provider and file I/O; callers/tests: standalone runs and paired text style fixtures;
//! verification: compare paired and individual rows, including declined overrides.
use super::{same, Number, Object, PythonJson, Runs, Value};

const BLOCK_WIDTH: usize = 128;

fn integer(value: &Value) -> Option<u32> {
    let Value::Number(Number::Integer(text)) = value else {
        return None;
    };
    text.parse().ok()
}

fn blocks(value: &Value, length: usize) -> Option<Vec<&[Value]>> {
    let table = value["blocks"].as_array()?;
    let order = value["order"].as_array()?;
    if value.as_object()?.len() != 2
        || table.len() >= order.len()
        || order.len() != length.div_ceil(BLOCK_WIDTH)
    {
        return None;
    }
    let mut seen = 0;
    let mut slices = Vec::new();
    for (position, index) in order.iter().enumerate() {
        let index = integer(index)? as usize;
        let chunk = table.get(index)?.as_array()?;
        if index > seen || chunk.len() != (length - BLOCK_WIDTH * position).min(BLOCK_WIDTH) {
            return None;
        }
        if index == seen {
            for key in chunk {
                integer(key)?;
            }
            seen += 1;
        }
        slices.push(chunk.as_slice());
    }
    (seen == table.len()).then_some(slices)
}

fn segments<'a>(
    chunks: &[&'a [Value]],
    limit: usize,
    mut emit: impl FnMut(usize, usize, &'a Value) -> Option<()>,
) -> Option<()> {
    // Consecutive blocks can share a style across their boundary.
    let mut entries = chunks.iter().copied().flatten().enumerate();
    let Some((_, mut current)) = entries.next() else {
        return Some(());
    };
    let mut start = 0;
    let mut length = 1;
    for (i, next) in entries {
        length = i + 1;
        if !same(current, next)? {
            emit(start, i, current)?;
            current = next;
            start = i;
        }
    }
    emit(start, length.min(limit), current)
}

fn repeated(nodes: &[Value]) -> Option<String> {
    let [_, Value::Array(templates), Value::Array(order), Value::Array(labels)] = nodes else {
        return None;
    };
    if order.len() > 32000 || templates.len() >= order.len() || labels.len() != order.len() {
        return None;
    }
    let empty = Object::new();
    let mut remaining = super::LIMIT;
    let mut cache = Vec::new();
    let mut out = String::from("[");
    for (slot, node) in order.iter().zip(labels) {
        let index = integer(slot)? as usize;
        let pattern = templates.get(index)?;
        let ids = pattern["characterStyleOverrides"].as_array()?;
        remaining = remaining.checked_sub(ids.len())?;
        if index > cache.len() || ids.is_empty() || pattern["type"].as_str() != Some("TEXT") {
            return None;
        }
        if index == cache.len() {
            for key in ids {
                integer(key)?;
            }
            let mut ranges = Vec::new();
            segments(&[ids.as_slice()], ids.len(), |start, end, key| {
                ranges.push((start, end, key));
                Some(())
            })?;
            cache.push(ranges);
        }
        let text = node["characters"].as_str()?;
        let boundaries: Vec<_> = text.char_indices().map(|(i, _)| i).collect();
        if boundaries.len() != ids.len() {
            return None;
        }
        let runs = Runs {
            node,
            text: text.to_owned(),
            boundaries,
            base: pattern["style"].as_object().unwrap_or(&empty),
            table: pattern["styleOverrideTable"].as_object()?,
        };
        for &(start, end, key) in &cache[index] {
            runs.append(&mut out, start, end, key)?;
        }
    }
    out.push(']');
    (cache.len() == templates.len()).then_some(out)
}

pub(in super::super) fn project(nodes: &[Value], blocked: bool) -> Option<String> {
    if !blocked && nodes.first().and_then(Value::as_str) == Some("run-templates") {
        return repeated(nodes);
    }
    let empty = Object::new();
    let mut out = String::from("[");
    for node in nodes {
        node.as_object()?;
        if node["type"].as_str() != Some("TEXT") {
            continue;
        }
        let Some(table) = node["styleOverrideTable"].as_object() else {
            continue;
        };
        let ids = &node["characterStyleOverrides"];
        let single;
        let expanded;
        let chunks: &[&[Value]] = match ids {
            Value::Array(ids) => {
                single = [ids.as_slice()];
                &single
            }
            Value::Object(_) if blocked => {
                expanded = blocks(ids, node["characters"].as_str()?.chars().count())?;
                &expanded
            }
            _ => continue,
        };
        if chunks.iter().all(|chunk| chunk.is_empty()) {
            continue;
        }
        let characters = node
            .get("characters")
            .map(PythonJson::string)
            .unwrap_or_default();
        if characters.is_empty() {
            continue;
        }
        let boundaries: Vec<_> = characters.char_indices().map(|(i, _)| i).collect();
        let runs = Runs {
            node,
            text: characters,
            boundaries,
            base: node["style"].as_object().unwrap_or(&empty),
            table,
        };
        segments(chunks, runs.boundaries.len(), |start, end, key| {
            runs.append(&mut out, start, end, key)
        })?;
    }
    out.push(']');
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::super::summarize;
    use serde_json::json;

    #[test]
    fn repeated_ranges_bind_to_each_nodes_characters_and_metadata() {
        let pattern = json!({"type":"TEXT","style":{"fontSize":14},
            "styleOverrideTable":{"2":{"fontWeight":700}},"characterStyleOverrides":[0,2,2]});
        let labels = json!([{"id":"1-2","name":"a","characters":"x🙂y"},
                            {"id":"3-4","name":"b","characters":"한글z"}]);
        let mut ordinary = json!([pattern, pattern]);
        for (i, label) in labels.as_array().unwrap().iter().enumerate() {
            ordinary[i]
                .as_object_mut()
                .unwrap()
                .extend(label.as_object().unwrap().clone());
        }
        let mut packet = json!(["run-templates", [pattern], [0, 0], labels]);
        assert_eq!(
            summarize(&packet.to_string()).unwrap(),
            summarize(&ordinary.to_string()).unwrap()
        );
        for order in [json!([1, 0]), json!([0, false]), json!([0, 1]), json!([0])] {
            packet[2] = order;
            assert!(summarize(&packet.to_string()).is_none());
        }
        packet[2] = json!([0, 0]);
        packet[3][1]["characters"] = json!("한글");
        assert!(summarize(&packet.to_string()).is_none());
        packet[3] = labels;
        packet[1][0]["characterStyleOverrides"][0] = json!(true);
        assert!(summarize(&packet.to_string()).is_none());
    }

    #[test]
    fn shared_blocks_preserve_unicode_spans_and_paired_styles() {
        let mut node = json!({"type":"TEXT","id":"1-2","characters":"한🙂".repeat(129),
            "style":{},"styleOverrideTable":{"1":{"fontSize":20}},
            "characterStyleOverrides":vec![1;258]});
        let plain = json!([node]);
        let runs = summarize(&plain.to_string()).unwrap();
        let styles =
            super::super::super::text_styles::summarize(&json!({"nodes":plain}).to_string())
                .unwrap();
        node["characterStyleOverrides"] = json!({"blocks":[vec![1;128],[1,1]],"order":[0,0,1]});
        let packet = json!({"blockedNodes":[node]}).to_string();
        assert_eq!(summarize(&packet).unwrap(), runs);
        assert_eq!(
            super::super::super::text_styles::summarize(&packet).unwrap(),
            styles
        );
        let rows: serde_json::Value =
            serde_json::from_str(runs["rows_json"].as_str().unwrap()).unwrap();
        assert_eq!(rows.as_array().unwrap().len(), 1);
        assert_eq!(rows[0]["range"]["end"], 258);
    }

    #[test]
    fn rejects_short_forward_and_non_integer_blocks_without_partial_runs() {
        let mut node = json!({"type":"TEXT","characters":"a".repeat(384),"styleOverrideTable":{}});
        for (table, order) in [
            (json!([vec![1; 127]]), json!([0, 0, 0])),
            (json!([vec![1; 128], vec![2; 128]]), json!([1, 0, 0])),
            (json!([vec![1; 128]]), json!([0, 0, 1])),
            (json!([vec![true; 128]]), json!([0, 0, 0])),
            (json!([vec![1; 128]]), json!([0, 0])),
        ] {
            node["characterStyleOverrides"] = json!({"blocks":table,"order":order});
            let packet = json!({"blockedNodes":[node]}).to_string();
            assert!(summarize(&packet).is_none());
        }
    }
}
