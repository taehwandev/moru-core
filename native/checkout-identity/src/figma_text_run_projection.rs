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

pub(in super::super) fn project(nodes: &[Value], blocked: bool) -> Option<String> {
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
        // Consecutive blocks can share a style across their boundary.
        let mut entries = chunks.iter().flat_map(|chunk| chunk.iter()).enumerate();
        let Some((_, mut current)) = entries.next() else {
            continue;
        };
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
        let mut start = 0;
        let mut length = 1;
        for (i, next) in entries {
            length = i + 1;
            if !same(current, next)? {
                runs.append(&mut out, start, i, current)?;
                current = next;
                start = i;
            }
        }
        runs.append(&mut out, start, length.min(runs.boundaries.len()), current)?;
    }
    out.push(']');
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::super::summarize;
    use serde_json::json;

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
