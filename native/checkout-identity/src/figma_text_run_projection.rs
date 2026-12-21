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

fn indexed<'a>(
    value: &'a Value,
    text_len: usize,
    remaining: &mut usize,
    emit: impl FnMut(usize, usize, &'a Value) -> Option<()>,
) -> Option<()> {
    let palette = value["palette"].as_array()?;
    let codes = value["indices"].as_str()?.as_bytes();
    let count = integer(&value["count"])? as usize;
    *remaining = remaining.checked_sub(count)?;
    if value.as_object()?.len() != 3
        || count == 0
        || count != codes.len()
        || !(1..=94).contains(&palette.len())
    {
        return None;
    }
    let mut seen = std::collections::HashSet::new();
    for id in palette {
        if !seen.insert(integer(id)?) {
            return None;
        }
    }
    // Printable ASCII from ! through ~ gives one byte per override. Validate
    // first-use order before borrowing the original IDs for range extraction.
    let mut next = 0;
    for &code in codes {
        let slot = code.checked_sub(b'!')? as usize;
        if slot > next || slot >= palette.len() {
            return None;
        }
        next += usize::from(slot == next);
    }
    if next != palette.len() {
        return None;
    }
    let entries = codes.iter().map(|&c| &palette[(c - b'!') as usize]);
    segments(entries.enumerate(), count.min(text_len), emit)
}

struct Block<'a> {
    width: usize,
    starts: Vec<(usize, &'a Value)>,
}

fn blocks<'a>(
    value: &'a Value,
    text_len: usize,
    remaining: &mut usize,
    shared: &mut Vec<Block<'a>>,
    emit: impl FnMut(usize, usize, &'a Value) -> Option<()>,
) -> Option<()> {
    let order = value["order"].as_array()?;
    let length = match value.get("count") {
        Some(count) if value.as_object()?.len() == 3 => integer(count)? as usize,
        None if value.as_object()?.len() == 2 => text_len,
        _ => return None,
    };
    *remaining = remaining.checked_sub(length)?;
    if length == 0 || order.len() != length.div_ceil(BLOCK_WIDTH) {
        return None;
    }
    let mut local = Vec::new();
    let (table, cache) = if let Some(defs) = value.get("shared") {
        (defs.as_array()?, shared)
    } else {
        let table = value["blocks"].as_array()?;
        if table.len() >= order.len() {
            return None;
        }
        (table, &mut local)
    };
    // Each node supplies only newly encountered blocks, in first-use order.
    // Cache change points, never text or styles from the defining node.
    let mut defs = table.iter();
    let mut slots = Vec::with_capacity(order.len());
    for (position, index) in order.iter().enumerate() {
        let index = integer(index)? as usize;
        let width = (length - BLOCK_WIDTH * position).min(BLOCK_WIDTH);
        if index == cache.len() {
            let chunk = defs.next()?.as_array()?;
            if chunk.len() != width {
                return None;
            }
            for key in chunk {
                integer(key)?;
            }
            let mut starts = Vec::new();
            segments(chunk.iter().enumerate(), width, |start, _, key| {
                starts.push((start, key));
                Some(())
            })?;
            cache.push(Block { width, starts });
        }
        if cache.get(index)?.width != width {
            return None;
        }
        slots.push(index);
    }
    if defs.next().is_some() {
        return None;
    }
    let cache = cache.as_slice();
    let entries = slots.into_iter().enumerate().flat_map(|(position, index)| {
        cache[index]
            .starts
            .iter()
            .map(move |&(start, key)| (position * BLOCK_WIDTH + start, key))
    });
    // The reference clips only the terminal range. Earlier change points
    // retain the override indices even if the resulting text slice is empty.
    segments(entries, length.min(text_len), emit)
}

fn segments<'a>(
    mut entries: impl Iterator<Item = (usize, &'a Value)>,
    end: usize,
    mut emit: impl FnMut(usize, usize, &'a Value) -> Option<()>,
) -> Option<()> {
    // Consecutive blocks can share a style across their boundary.
    let Some((_, mut current)) = entries.next() else {
        return Some(());
    };
    let mut start = 0;
    for (i, next) in entries {
        if !same(current, next)? {
            emit(start, i, current)?;
            current = next;
            start = i;
        }
    }
    emit(start, end, current)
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
            segments(ids.iter().enumerate(), ids.len(), |start, end, key| {
                ranges.push((start, end, key));
                Some(())
            })?;
            cache.push(ranges);
        }
        let text = node["characters"].as_str()?;
        let boundaries: Vec<_> = text.char_indices().map(|(i, _)| i).collect();
        if boundaries.len() != ids.len() && nodes[0].as_str()? != "uneven-run-templates" {
            return None;
        }
        if text.is_empty() {
            continue;
        }
        let runs = Runs {
            node,
            text: text.to_owned(),
            boundaries,
            base: pattern["style"].as_object().unwrap_or(&empty),
            table: pattern["styleOverrideTable"].as_object()?,
        };
        for &(start, end, key) in &cache[index] {
            let end = if end == ids.len() {
                end.min(runs.boundaries.len())
            } else {
                end
            };
            runs.append(&mut out, start, end, key)?;
        }
    }
    out.push(']');
    (cache.len() == templates.len()).then_some(out)
}

pub(in super::super) fn project(nodes: &[Value], blocked: bool) -> Option<String> {
    if !blocked
        && matches!(
            nodes.first().and_then(Value::as_str),
            Some("run-templates" | "uneven-run-templates")
        )
    {
        return repeated(nodes);
    }
    let empty = Object::new();
    let mut shared = Vec::new();
    let mut remaining = super::LIMIT;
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
        let compressed = blocked && ids.is_object();
        if !compressed && !ids.as_array().is_some_and(|items| !items.is_empty()) {
            continue;
        }
        let characters = node
            .get("characters")
            .map(PythonJson::string)
            .unwrap_or_default();
        if !compressed && characters.is_empty() {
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
        let length = runs.boundaries.len();
        let emit = |start, end, key: &Value| {
            if length == 0 {
                return Some(());
            }
            runs.append(&mut out, start, end, key)
        };
        if compressed {
            node["characters"].as_str()?;
            if ids.get("palette").is_some() {
                indexed(ids, length, &mut remaining, emit)?;
            } else {
                blocks(ids, length, &mut remaining, &mut shared, emit)?;
            }
        } else {
            let keys = ids.as_array()?;
            segments(keys.iter().enumerate(), length.min(keys.len()), emit)?;
        }
    }
    out.push(']');
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::super::summarize;
    use serde_json::json;

    #[test]
    fn indexed_overrides_preserve_uneven_unicode_runs_and_decline_invalid_palettes() {
        let mut node = json!({"type":"TEXT","characters":"한🙂x","style":{"fontSize":14},
            "styleOverrideTable":{"4294967295":{"fontWeight":600},"7":{}},
            "characterStyleOverrides":[4294967295u32,4294967295u32,0,7,0]});
        let raw = json!([node]);
        let paired = super::super::super::text_styles::summarize;
        let expected = paired(&json!({"nodes":raw}).to_string()).unwrap();
        node["characterStyleOverrides"] =
            json!({"palette":[4294967295u32,0,7],"indices":"!!\"#\"","count":5});
        let packet = json!({"blockedNodes":[node]}).to_string();
        assert_eq!(paired(&packet).unwrap(), expected);
        assert_eq!(summarize(&packet), summarize(&raw.to_string()));
        for bad in [
            json!({"palette":[1],"indices":"!","count":2}),
            json!({"palette":[1],"indices":" ","count":1}),
            json!({"palette":[1],"indices":"!~","count":2}),
            json!({"palette":[1,2],"indices":"\"!","count":2}),
            json!({"palette":[1,2],"indices":"!!","count":2}),
            json!({"palette":[1,1],"indices":"!\"","count":2}),
            json!({"palette":[false],"indices":"!","count":1}),
            json!({"palette":[1],"indices":"!","count":1,"blocks":[]}),
        ] {
            node["characterStyleOverrides"] = bad;
            assert!(summarize(&json!({"blockedNodes":[node]}).to_string()).is_none());
        }
    }

    #[test]
    fn uneven_sequences_only_clip_the_final_range() {
        let mut ids = vec![1; 256];
        ids.extend([2, 2, 1]);
        let pattern = json!({"type":"TEXT", "style":{}, "styleOverrideTable":{"1":{},"2":{}},
                             "characterStyleOverrides":ids});
        let mut raw = Vec::new();
        let mut blocked = Vec::new();
        let mut labels = Vec::new();
        for text in ["", "한🙂", &"가".repeat(260)] {
            let mut node = pattern.clone();
            node["characters"] = json!(text);
            raw.push(node.clone());
            labels.push(json!({"characters":text}));
            let defs = if blocked.is_empty() {
                json!([vec![1; 128], [2, 2, 1]])
            } else {
                json!([])
            };
            node["characterStyleOverrides"] = json!({"shared":defs,"order":[0,0,1],"count":259});
            blocked.push(node);
        }
        let expected = summarize(&json!(raw).to_string()).unwrap();
        let rows: serde_json::Value =
            serde_json::from_str(expected["rows_json"].as_str().unwrap()).unwrap();
        assert_eq!(rows.as_array().unwrap().len(), 5);
        assert_eq!(rows[0]["range"]["end"], 256);
        assert_eq!(rows[0]["text"], "한🙂");
        assert_eq!(rows[1]["text"], "");
        assert_eq!(rows[4]["range"]["end"], 259);
        let repeated = json!(["uneven-run-templates", [pattern], [0, 0, 0], labels]);
        assert_eq!(summarize(&repeated.to_string()).unwrap(), expected);
        let mut packet = json!({"blockedNodes":blocked});
        assert_eq!(summarize(&packet.to_string()).unwrap(), expected);
        for count in [
            json!(false),
            json!(0),
            json!(258),
            json!(260),
            json!(1048577),
        ] {
            packet["blockedNodes"][1]["characterStyleOverrides"]["count"] = count;
            assert!(summarize(&packet.to_string()).is_none());
        }
    }

    #[test]
    fn shared_change_points_join_only_within_each_node() {
        let first = vec![1; 128];
        let mut second = vec![0; 128];
        second[..2].fill(1);
        let mut ids = [first.clone(), second.clone()].concat();
        let mut a = json!({"type":"TEXT","id":"1-2","characters":"한".repeat(256),
            "style":{"fontSize":12},"styleOverrideTable":{"1":{"fontWeight":600}},
            "characterStyleOverrides":ids});
        ids.push(1);
        let mut b = json!({"type":"TEXT","id":"3-4","characters":"🙂".repeat(257),
            "style":{"fontSize":20},"styleOverrideTable":{"1":{"fontWeight":800}},
            "characterStyleOverrides":ids});
        let raw = json!([a, b]);
        let expected = summarize(&raw.to_string()).unwrap();
        let paired = super::super::super::text_styles::summarize;
        let styles = paired(&json!({"nodes":raw}).to_string()).unwrap();
        a["characterStyleOverrides"] = json!({"shared":[first,second],"order":[0,1]});
        b["characterStyleOverrides"] = json!({"shared":[[1]],"order":[0,1,2]});
        let packet = json!({"blockedNodes":[a,b]}).to_string();
        assert_eq!(summarize(&packet).unwrap(), expected);
        assert_eq!(paired(&packet).unwrap(), styles);
        let rows: serde_json::Value =
            serde_json::from_str(expected["rows_json"].as_str().unwrap()).unwrap();
        assert_eq!(rows.as_array().unwrap().len(), 3);
        assert_eq!(rows[1]["range"], json!({"start":0,"end":130}));
        for invalid in [
            json!({"shared":[],"order":[0,1,0]}),
            json!({"shared":[[1]],"order":[0,1,3]}),
            json!({"shared":[[1],[1]],"order":[0,1,2]}),
            json!({"shared":[[true]],"order":[0,1,2]}),
            json!({"shared":[],"order":[0,1,2]}),
        ] {
            b["characterStyleOverrides"] = invalid;
            assert!(summarize(&json!({"blockedNodes":[a,b]}).to_string()).is_none());
        }
    }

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
