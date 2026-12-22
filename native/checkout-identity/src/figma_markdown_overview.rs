//! owner: Figma Markdown source, screen, visibility and prototype sections;
//! allowed imports: pure Python JSON formatting; forbidden imports: I/O and network;
//! callers/tests: guarded bundle preparation and Markdown overview fixtures;
//! verification: line-for-line offline rendering.
use crate::python_json::{Number, PythonJson, Value};

fn field(row: &Value, key: &str) -> String {
    row.get(key).map(PythonJson::string).unwrap_or_default()
}
fn truth<'a>(row: &'a Value, key: &str) -> Option<&'a Value> {
    row.get(key).filter(|v| PythonJson::truthy(v))
}
fn list<'a>(row: &'a Value, key: &str) -> Option<&'a [Value]> {
    match row.get(key) {
        None => Some(&[]),
        Some(v) => Some(v.as_array()?.as_slice()),
    }
}
fn section(lines: &mut Vec<String>, title: &str, rows: Vec<String>, empty: &str) {
    lines.extend([String::new(), format!("## {title}"), String::new()]);
    if rows.is_empty() {
        lines.push(empty.into())
    } else {
        lines.extend(rows)
    }
}
fn screen_suffix(row: &Value) -> String {
    let size = match (&row["width"], &row["height"]) {
        (Value::Null, _) | (_, Value::Null) => String::new(),
        (w, h) => format!(" / {}x{}", PythonJson::string(w), PythonJson::string(h)),
    };
    let image = truth(row, "imagePath")
        .map(|v| format!(" / image: `{}`", PythonJson::string(v)))
        .unwrap_or_default();
    format!(" ({}{size}){image}", field(row, "type"))
}
fn screen(row: &Value) -> Option<String> {
    Some(format!(
        "- `{}` {}{}",
        PythonJson::string(row.get("id")?),
        field(row, "name"),
        screen_suffix(row)
    ))
}

fn screen_rows(summary: &Value, groups: Option<&Value>) -> Option<Vec<String>> {
    let shapes = summary.get("screens")?.as_array()?;
    let Some(groups) = groups else {
        return shapes.iter().map(screen).collect();
    };
    let [labels, order] = groups.as_array()?.as_slice() else {
        return None;
    };
    let (labels, order) = (labels.as_array()?, order.as_array()?);
    if labels.len() != order.len() || order.len() > 32000 / 2 || order.len() <= shapes.len() {
        return None;
    }
    let mut suffixes = Vec::new();
    let mut result = Vec::with_capacity(order.len());
    let mut remaining = 1024usize * 1024;
    for (label, slot) in labels.iter().zip(order) {
        let Value::Number(Number::Integer(slot)) = slot else {
            return None;
        };
        let slot = slot.parse::<usize>().ok()?;
        if slot == suffixes.len() {
            let shape = shapes.get(slot)?;
            if shape.as_object()?.len() != 4
                || shape.get("type")?.as_str().is_none()
                || !matches!(shape.get("width")?, Value::Null | Value::Number(_))
                || !matches!(shape.get("height")?, Value::Null | Value::Number(_))
            {
                return None;
            }
            match shape.get("imagePath")? {
                Value::Null => (),
                Value::String(s) if s == "\0" => (),
                _ => return None,
            }
            suffixes.push(screen_suffix(shape));
        }
        let (id, name) = label.as_str()?.split_once('\0')?;
        let suffix = suffixes.get(slot)?;
        remaining = remaining.checked_sub(5 + id.len() + name.len() + suffix.len())?;
        result.push(format!("- `{id}` {name}{suffix}"));
    }
    (suffixes.len() == shapes.len()).then_some(result)
}
fn visibility(lines: &mut Vec<String>, summary: &Value, projected: bool) -> Option<()> {
    let inventory = &summary["implementationInventory"];
    if !inventory.is_object() {
        section(lines,"Implementation Visibility Gate",Vec::new(),"- Legacy summary without an implementation inventory. Resolve node and ancestor visibility from `layoutNodes` and the rendered frame before implementation.");
        return Some(());
    }
    let excluded = list(inventory, "excludedNodes")?;
    let total = if projected {
        inventory
            .get("excludedTotal")?
            .as_str()?
            .parse::<usize>()
            .ok()?
    } else {
        excluded.len()
    };
    section(lines,"Implementation Visibility Gate",vec![
        format!("- Implement only the {} nodes in `implementationInventory.renderedNodeIds`.",list(inventory,"renderedNodeIds")?.len()),
        format!("- Do not implement the {total} nodes listed under `excludedNodes`, including their controls, callbacks, actions, assets, or styles."),
        "- A listed component or raw layout node is not implementation evidence unless it is effectively visible in the rendered state.".into(),
    ],"- None");
    let mut rows = Vec::new();
    for node in excluded {
        node.as_object()?;
        let reasons = list(node, "reasons")?
            .iter()
            .map(PythonJson::string)
            .collect::<Vec<_>>()
            .join(", ");
        rows.push(format!(
            "- `{}` {} ({}) — {}",
            field(node, "id"),
            field(node, "name"),
            field(node, "type"),
            if reasons.is_empty() {
                "reason unavailable"
            } else {
                &reasons
            }
        ));
    }
    section(lines, "Do Not Implement — Excluded Nodes", rows, "- None");
    Some(())
}
fn edge_line(source: &str, label: &str, target: &str, name: &str) -> String {
    let space = if name.is_empty() { "" } else { " " };
    format!("- `{source}` {label} -> `{target}`{space}{name}")
}
fn edge(row: &Value) -> Option<String> {
    let name = match truth(row, "toName") {
        None => "",
        Some(v) => v.as_str()?,
    };
    Some(edge_line(
        &PythonJson::string(row.get("fromNodeId")?),
        &field(row, "fromName"),
        &PythonJson::string(row.get("toNodeId")?),
        name,
    ))
}
fn interaction(row: &Value) -> Option<String> {
    let word = |key, default: &str| {
        truth(row, key)
            .map(PythonJson::string)
            .unwrap_or_else(|| default.into())
    };
    let mut line = format!(
        "- `{}` {} {} {}",
        PythonJson::string(row.get("fromNodeId")?),
        field(row, "fromName"),
        word("triggerType", "trigger?"),
        word("actionType", "action?")
    );
    if let Some(v) = truth(row, "navigation") {
        line.push_str(&format!("/{}", PythonJson::string(v)))
    }
    if let Some(v) = truth(row, "toNodeId") {
        line.push_str(&format!(" -> `{}`", PythonJson::string(v)));
        if let Some(name) = truth(row, "toName") {
            line.push_str(&format!(" {}", PythonJson::string(name)))
        }
    }
    let transition = &row["transition"];
    let mut bits: Vec<_> = ["type", "easingType"]
        .into_iter()
        .filter_map(|k| truth(transition, k))
        .map(PythonJson::string)
        .collect();
    if let Some(v) = transition
        .get("durationSeconds")
        .filter(|v| !matches!(v, Value::Null))
    {
        bits.insert(bits.len().min(1), format!("{}s", PythonJson::string(v)));
    }
    if !bits.is_empty() {
        line.push_str(&format!(" ({})", bits.join(", ")))
    }
    if row["destinationSource"].as_str() == Some("transitionNodeID") {
        line.push_str(" [transitionNodeID]")
    }
    Some(line)
}

fn prototype_rows(
    summary: &Value,
    visible: usize,
    packet: Option<&Value>,
) -> Option<(Vec<String>, usize)> {
    let fields = summary.get("flowEdges")?.as_array()?;
    let Some(packet) = packet else {
        return Some((fields.iter().map(edge).collect::<Option<_>>()?, visible));
    };
    let [total, order] = packet.as_array()?.as_slice() else {
        return None;
    };
    let size = |item: &Value| match item {
        Value::Number(Number::Integer(n)) => n.parse::<usize>().ok(),
        _ => None,
    };
    let total = size(total)?;
    let order = order.as_array()?;
    if visible != total.min(120)
        || order.len() % 2 != 0
        || fields.len() % 2 != 0
        || order.len() / 2 > 32000usize.checked_sub(total)?
    {
        return None;
    }
    // Require first-use order for both endpoints, including changing labels.
    let mut remaining = 1024usize * 1024;
    let mut used = 0;
    let mut endpoint = |index: &Value| {
        let i = size(index)?;
        if i > used {
            return None;
        }
        used += usize::from(i == used);
        Some((
            fields.get(2 * i)?.as_str()?,
            fields.get(2 * i + 1)?.as_str()?,
        ))
    };
    let mut rows = Vec::with_capacity(order.len() / 2);
    for pair in order.chunks_exact(2) {
        let (source, label) = endpoint(&pair[0])?;
        let (target, name) = endpoint(&pair[1])?;
        let line = edge_line(source, label, target, name);
        remaining = remaining.checked_sub(line.len())?;
        rows.push(line);
    }
    (2 * used == fields.len()).then_some((rows, total))
}

pub(super) fn render(summary: &Value, projection: Option<&Value>) -> Option<Vec<String>> {
    let prototype = projection.and_then(|p| p.get("prototype"));
    let screens = projection.and_then(|p| p.get("screen_groups"));
    let meta = summary.get("meta")?;
    let mut lines=vec!["# Figma Handoff".into(),"".into(),"This file is a shared implementation reference generated from the Figma REST API. It is not an automatic conversion; it gives iOS and Android implementers a common view of the screen structure and token candidates.".into(),"".into(),"## Source".into(),"".into()];
    for key in ["fileKey", "startNodeId", "generatedAt"] {
        lines.push(format!("- {key}: `{}`", PythonJson::string(meta.get(key)?)))
    }
    if let Some(url) = truth(meta, "sourceUrl") {
        lines.push(format!("- sourceUrl: {}", PythonJson::string(url)))
    }
    section(
        &mut lines,
        "Screens",
        screen_rows(summary, screens)?,
        "- None",
    );
    visibility(
        &mut lines,
        summary,
        projection.is_some_and(|p| p.get("exclusions").is_some()),
    )?;
    let interactions = list(summary, "flowInteractions")?;
    let (edges, total) = prototype_rows(summary, interactions.len(), prototype)?;
    section(&mut lines,"Prototype Flow Edges",edges,"- No prototype transition was found in the Figma JSON. The prototype may have no connection or the API payload may not include it.");
    let mut rows = interactions
        .iter()
        .take(120)
        .map(interaction)
        .collect::<Option<Vec<_>>>()?;
    if total > 120 {
        rows.push(format!("- ... and {} more", total - 120));
    }
    section(&mut lines, "Prototype Interaction Details", rows, "- None");
    Some(lines)
}
