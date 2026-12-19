//! owner: text override traversal from parsed Figma nodes; allowed imports: parent run helpers, ordered JSON and std;
//! forbidden imports: provider and file I/O; callers/tests: standalone runs and paired text style fixtures;
//! verification: compare paired and individual rows, including declined overrides.
use super::{same, Object, PythonJson, Runs, Value};

pub(in super::super) fn project(nodes: &[Value]) -> Option<String> {
    let empty = Object::new();
    let mut out = String::from("[");
    for node in nodes {
        node.as_object()?;
        if node["type"].as_str() != Some("TEXT") {
            continue;
        }
        let (Some(ids), Some(table)) = (
            node["characterStyleOverrides"].as_array(),
            node["styleOverrideTable"].as_object(),
        ) else {
            continue;
        };
        let Some(mut current) = ids.first() else {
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
        let final_end = ids.len().min(boundaries.len());
        let runs = Runs {
            node,
            text: characters,
            boundaries,
            base: node["style"].as_object().unwrap_or(&empty),
            table,
        };
        let mut start = 0;
        for (i, next) in ids.iter().enumerate().skip(1) {
            if !same(current, next)? {
                runs.append(&mut out, start, i, current)?;
                current = next;
                start = i;
            }
        }
        runs.append(&mut out, start, final_end, current)?;
    }
    out.push(']');
    Some(out)
}
