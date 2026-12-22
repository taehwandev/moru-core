//! owner: project an offline Figma summary into its ordered bundle manifest;
//! allowed imports: JSON and summary validation; forbidden imports: filesystem, network and process;
//! callers/tests: Figma manifest probe and extractor manifest fixtures;
//! verification: ordered count, default and explicit-null behavior.
use crate::python_json::{Number, Object, PythonJson, Value as PythonValue};
use serde_json::{json, Map, Value};

#[path = "figma_markdown_overview.rs"]
mod markdown_overview;
#[path = "figma_markdown_tokens.rs"]
mod markdown_tokens;

fn list_len(object: &Object, key: &str, optional: bool) -> Option<usize> {
    match object.get(key) {
        None if optional => Some(0),
        Some(PythonValue::Array(items)) => Some(items.len()),
        Some(PythonValue::Object(items)) => Some(items.len()),
        Some(PythonValue::String(text)) => Some(text.chars().count()),
        _ => None,
    }
}

fn scalar(value: &PythonValue) -> Option<Value> {
    Some(match value {
        PythonValue::Bool(flag) => json!(flag),
        PythonValue::String(text) => json!(text),
        PythonValue::Number(Number::Integer(text)) => json!(text.parse::<i64>().ok()?),
        PythonValue::Number(Number::Float(value)) if value.is_finite() => json!(value),
        PythonValue::Null => Value::Null,
        _ => return None,
    })
}

fn project(input: &PythonValue) -> Option<Value> {
    let summary = input.get("summary")?.as_object()?;
    let args = input.get("arguments")?.as_object()?;
    let scale = scalar(args.get("scale")?)?;
    if !(0.01..=4.0).contains(&scale.as_f64()?) {
        return None;
    }
    let arguments = json!({
        "format": args.get("format")?.as_str()?,
        "scale": scale,
        "maxFlowDepth": scalar(args.get("maxFlowDepth")?)?.as_i64()?,
        "images": scalar(args.get("images")?)?.as_bool()?,
        "includeImageFills": scalar(args.get("includeImageFills")?)?.as_bool()?,
        "exportAssets": scalar(args.get("exportAssets")?)?.as_bool()?,
    });
    let empty = Object::new();
    let optional_object = |key: &str| match summary.get(key) {
        None => Some(&empty),
        Some(value) => value.as_object(),
    };
    let tokens = summary.get("designTokens")?.as_object()?;
    let variables = tokens.get("variables")?.as_object()?;
    let styles = optional_object("referencedStyles")?;
    let inventory = optional_object("implementationInventory")?;
    let mut counts = Map::new();
    for (name, owner, key, optional) in [
        ("screenCount", summary, "screens", false),
        ("flowEdgeCount", summary, "flowEdges", false),
        ("flowInteractionCount", summary, "flowInteractions", true),
        ("namedColorStyleCount", tokens, "colorStyles", false),
        ("namedTextStyleCount", tokens, "textStyles", false),
        ("namedEffectStyleCount", tokens, "effectStyles", false),
        ("variableCount", variables, "variables", true),
        ("referencedColorStyleCount", styles, "colorStyles", true),
        ("referencedTextStyleCount", styles, "textStyles", true),
        ("referencedEffectStyleCount", styles, "effectStyles", true),
        ("componentCount", summary, "components", true),
        (
            "componentBlueprintCount",
            summary,
            "componentBlueprints",
            true,
        ),
        ("colorCandidateCount", summary, "colors", false),
        ("gradientCandidateCount", summary, "gradients", true),
        ("textStyleCandidateCount", summary, "textStyles", false),
        ("textRunCount", summary, "textRuns", true),
        ("effectCandidateCount", summary, "effects", true),
        ("layoutNodeCount", summary, "layoutNodes", true),
        ("renderedNodeCount", inventory, "renderedNodeIds", true),
        ("excludedNodeCount", inventory, "excludedNodes", true),
        ("assetCandidateCount", summary, "assetCandidates", false),
        ("assetInventoryCount", summary, "assetInventory", true),
    ] {
        counts.insert(name.into(), json!(list_len(owner, key, optional)?));
    }
    let schema = summary
        .get("schemaVersion")
        .map_or_else(|| Some(json!(3)), scalar)?;
    if !matches!(&schema, Value::Null | Value::String(_) | Value::Bool(_))
        && schema.as_i64().is_none()
    {
        return None;
    }
    Some(json!({"manifest":{
        "schemaVersion":schema, "tool":"figma-handoff.py", "arguments":arguments, "summary":counts,
    }}))
}

fn markdown_sections(
    receipt: &mut Value,
    summary: &PythonValue,
    warnings: &[String],
    variable_total: Option<usize>,
    projection: Option<&PythonValue>,
) {
    if let Some(lines) = markdown_overview::render(summary, projection) {
        receipt["markdown_overview"] = json!(lines);
    }
    let styles = projection.and_then(|view| view.get("style_groups"));
    for (key, lines) in markdown_tokens::render(summary, warnings, variable_total, styles) {
        if let Some(lines) = lines {
            receipt[key] = json!(lines);
        }
    }
}

fn exclusion_inventory(packet: &PythonValue) -> Option<PythonValue> {
    let [rendered, widths, tail @ ..] = packet.as_array()?.as_slice() else {
        return None;
    };
    let count = usize::try_from(scalar(rendered)?.as_u64()?).ok()?;
    let widths = widths.as_array()?;
    let copies = match tail {
        [] => None,
        [values] if values.as_array()?.len() == widths.len() => Some(values.as_array()?),
        _ => return None,
    };
    let mut remaining = 32000usize.checked_sub(count)?;
    if widths.is_empty() || widths.len() > remaining {
        return None;
    }
    let mut total = 0usize;
    let mut seen = std::collections::HashSet::new();
    // Reuse the literal visibility renderer, including its empty-reason
    // default. Only the length of the rendered ID list is ever displayed.
    let slot = PythonValue::String("\0".into());
    let mut nodes = Vec::with_capacity(widths.len());
    for (index, width) in widths.iter().enumerate() {
        let width = scalar(width)?.as_i64()?;
        let repeats = match copies {
            Some(values) => {
                let n = usize::try_from(scalar(values.get(index)?)?.as_u64()?).ok()?;
                if n == 0 || !seen.insert(width) {
                    return None;
                }
                n
            }
            None => 1,
        };
        let (length, value) = match width {
            -1 => (1, PythonValue::String(String::new())),
            n => (usize::try_from(n).ok()?, slot.clone()),
        };
        // Charge the full inventory, even when only one Markdown template
        // per distinct reason count will cross the process boundary.
        remaining = remaining.checked_sub(length.checked_add(1)?.checked_mul(repeats)?)?;
        total += repeats;
        let mut row = Object::new();
        for field in ["id", "name", "type"] {
            row.insert(field.into(), slot.clone());
        }
        row.insert("reasons".into(), PythonValue::Array(vec![value; length]));
        nodes.push(PythonValue::Object(row));
    }
    let mut inventory = Object::new();
    inventory.insert(
        "renderedNodeIds".into(),
        PythonValue::Array(vec![PythonValue::Null; count]),
    );
    inventory.insert("excludedNodes".into(), PythonValue::Array(nodes));
    inventory.insert(
        "excludedTotal".into(),
        PythonValue::String(total.to_string()),
    );
    Some(PythonValue::Object(inventory))
}

fn worklist_view(view: &mut Object, packet: &PythonValue) -> Option<Vec<usize>> {
    let [total, plans, counts, widths] = packet.as_array()?.as_slice() else {
        return None;
    };
    let size = |n: &PythonValue| usize::try_from(scalar(n)?.as_u64()?).ok();
    let (total, plans) = (size(total)?, size(plans)?);
    let mut remaining = 32000usize.checked_sub(total)?.checked_sub(plans)?;
    let components = view.get("components")?.as_array()?;
    let blueprints = view.get("componentBlueprints")?.as_array()?;
    let (counts, widths) = (counts.as_array()?, widths.as_array()?);
    if counts.len() != total.min(60)
        || components.len() != counts.len()
        || widths.len() != plans.min(8)
        || blueprints.len() != widths.len()
    {
        return None;
    }
    let mut sizes = vec![components.len()];
    for (row, width) in blueprints.iter().zip(widths) {
        let count = size(width)?;
        remaining = remaining.checked_sub(count)?;
        let visible = count.min(24);
        if row.get("structure")?.as_array()?.len() != visible {
            return None;
        }
        sizes.push(visible);
    }
    // Screen membership is not displayed. Reuse the existing component
    // formatter with bounded placeholders for the observed count only.
    let mut rows = Vec::with_capacity(counts.len());
    for (row, count) in components.iter().zip(counts) {
        let count = size(count)?;
        remaining = remaining.checked_sub(count)?;
        let mut item = row.as_object()?.clone();
        if item.contains_key("usedInScreens") {
            return None;
        }
        item.insert(
            "usedInScreens".into(),
            PythonValue::Array(vec![PythonValue::Null; count]),
        );
        rows.push(PythonValue::Object(item));
    }
    view.insert("components".into(), PythonValue::Array(rows));
    Some(sizes)
}

// A sparse layout can still have thousands of distinct measurements or
// candidate rows. Charge their original counts and require every display row.
fn display_rows(view: &Object, totals: &PythonValue) -> Option<Vec<usize>> {
    let groups = [
        ("colors", 20),
        ("gradients", 20),
        ("textStyles", 20),
        ("textRuns", 60),
        ("effects", 20),
        ("assetInventory", 60),
        ("assetCandidates", 50),
    ];
    let mut counts = totals.as_array()?.iter();
    let mut remaining = 32000usize;
    let mut cuts = Vec::new();
    let mut truncated = false;
    let mut check = |rows: Option<&PythonValue>, limit: usize| -> Option<()> {
        let n = usize::try_from(scalar(counts.next()?)?.as_u64()?).ok()?;
        remaining = remaining.checked_sub(n)?;
        let visible = match rows {
            Some(rows) => rows.as_array()?.len(),
            None => 0,
        };
        if visible != n.min(limit) {
            return None;
        }
        truncated |= n > visible;
        cuts.push(visible);
        Some(())
    };
    for (key, cap) in groups {
        check(view.get(key), cap)?;
    }
    for (_, rows) in view.get("layoutMetrics")?.as_object()?.iter() {
        check(Some(rows), 10)?;
    }
    (truncated && counts.next().is_none()).then_some(cuts)
}

fn markdown_view(input: &PythonValue) -> Option<Value> {
    let mut view = input.get("markdown_view")?.as_object()?.clone();
    let flags = input.get("visibility")?.as_str()?;
    let samples = input.get("samples")?.as_object()?;
    let exclusions = input.get("exclusions");
    let worklist = input.get("worklist");
    let prototype = input.get("prototype");
    let styles = input.get("style_groups");
    let screens = input.get("screen_groups");
    let display = match input.get("display_totals") {
        Some(totals) => Some(display_rows(&view, totals)?),
        None => None,
    };
    let variable_total = match input.get("variable_total") {
        Some(count) => {
            let count = usize::try_from(scalar(count)?.as_u64()?).ok()?;
            let data = view.get("designTokens")?.get("variables")?;
            let groups = data.get("collections")?.as_array()?;
            let rows = data.get("variables")?.as_array()?;
            if !(61..=32000).contains(&count)
                || groups.len() > 32000 - count
                || rows.len() != 60
                || rows.iter().any(|row| {
                    row.get("valuesByMode")
                        .and_then(PythonValue::as_object)
                        .is_none_or(|m| m.len() > 1)
                })
            {
                return None;
            }
            Some(count)
        }
        None => None,
    };
    if input.as_object()?.len()
        != 3 + usize::from(exclusions.is_some())
            + usize::from(variable_total.is_some())
            + usize::from(worklist.is_some())
            + usize::from(prototype.is_some())
            + usize::from(styles.is_some())
            + usize::from(screens.is_some())
            + usize::from(display.is_some())
        || view.get("layoutNodes").is_some()
        || flags.len() > 32000
        || (flags.is_empty()
            && variable_total.is_none()
            && worklist.is_none()
            && prototype.is_none()
            && styles.is_none()
            && screens.is_none()
            && exclusions.is_none()
            && display.is_none())
        || !flags.bytes().all(|b| matches!(b, b'0' | b'1'))
    {
        return None;
    }
    // Resolve the display order independently of dictionary order. A missing
    // visible row or any extra hidden row invalidates the entire projection.
    let positions: Vec<_> = flags.match_indices('1').take(120).map(|(i, _)| i).collect();
    if samples.len() != positions.len() {
        return None;
    }
    let mut nodes = Vec::with_capacity(positions.len());
    for position in &positions {
        let row = samples.get(&position.to_string())?;
        if !row.is_object() || row.get("effectiveVisible").is_some() {
            return None;
        }
        nodes.push(row.clone());
    }
    view.insert("layoutNodes".into(), PythonValue::Array(nodes));
    if let Some(packet) = exclusions {
        if view.contains_key("implementationInventory") {
            return None;
        }
        view.insert(
            "implementationInventory".into(),
            exclusion_inventory(packet)?,
        );
    }
    let sizes = match worklist {
        Some(packet) => Some(worklist_view(&mut view, packet)?),
        None => None,
    };
    let mut result = markdown_only(&PythonValue::Object(view), variable_total, Some(input))?;
    if let Some(cuts) = display {
        if !result["markdown_candidates"].is_array() || !result["markdown_layout"].is_array() {
            return None;
        }
        result["display_rows"] = json!(cuts);
    }
    if ((prototype.is_some() || screens.is_some()) && !result["markdown_overview"].is_array())
        || (styles.is_some() && !result["markdown_tokens"].is_array())
    {
        return None;
    }
    if let Some(sizes) = sizes {
        result["component_rows"] = json!(sizes);
    }
    if let Some(count) = variable_total {
        result["variable_total"] = json!(count);
    }
    result["layout_rows"] = json!(positions);
    Some(result)
}

fn markdown_only(
    summary: &PythonValue,
    variable_total: Option<usize>,
    projection: Option<&PythonValue>,
) -> Option<Value> {
    let warnings = summary
        .get("warnings")?
        .as_array()?
        .iter()
        .map(|v| v.as_str().map(str::to_owned))
        .collect::<Option<Vec<_>>>()?;
    let mut receipt = json!({});
    markdown_sections(&mut receipt, summary, &warnings, variable_total, projection);
    Some(receipt)
}

fn bundle_view(input: &PythonValue, validate: bool) -> Option<Value> {
    let lengths = input.get("style_lengths")?.as_array()?;
    if lengths.len() != 7 || input.as_object()?.len() != 3 {
        return None;
    }
    let mut total = 0usize;
    let mut sizes = [0usize; 7];
    for (size, value) in sizes.iter_mut().zip(lengths) {
        *size = usize::try_from(scalar(value)?.as_u64()?).ok()?;
        total = total.checked_add(*size)?;
    }
    if total > 32000 {
        return None;
    }
    let view = input.get("bundle_view")?;
    let mut summary = match view {
        PythonValue::Object(summary) => summary.clone(),
        _ => match super::validation_rows::projected(view, total)? {
            PythonValue::Object(summary) => summary,
            _ => return None,
        },
    };
    if summary.contains_key("designTokens") || summary.contains_key("referencedStyles") {
        return None;
    }
    // Only the seven lengths and presence of variables are observable.
    // Never render or serialize this surrogate as an original summary.
    let list = |size| PythonValue::Array(vec![PythonValue::Null; size]);
    let styles = |offset: usize| {
        let mut fields = Object::new();
        for (i, key) in ["colorStyles", "textStyles", "effectStyles"]
            .iter()
            .enumerate()
        {
            fields.insert((*key).into(), list(sizes[offset + i]));
        }
        fields
    };
    let mut tokens = styles(0);
    let mut variables = Object::new();
    variables.insert("variables".into(), list(sizes[3]));
    tokens.insert("variables".into(), PythonValue::Object(variables));
    summary.insert("designTokens".into(), PythonValue::Object(tokens));
    summary.insert("referencedStyles".into(), PythonValue::Object(styles(4)));
    let mut fields = Object::new();
    fields.insert("summary".into(), PythonValue::Object(summary));
    fields.insert("arguments".into(), input.get("arguments")?.clone());
    let packet = PythonValue::Object(fields);
    let mut receipt = project(&packet)?;
    if validate {
        receipt["problems"] = json!(crate::figma_validation::FigmaValidation::validate(
            packet.get("summary")?
        )?);
    }
    Some(receipt)
}

pub(super) fn prepare(text: &str, validate_summary: bool) -> Option<Value> {
    if text.len() > 1024 * 1024 {
        return None;
    }
    let input = PythonJson::parse(text)?;
    if input.get("bundle_view").is_some() {
        return bundle_view(&input, validate_summary);
    }
    if validate_summary && input.get("markdown_view").is_some() {
        return markdown_view(&input);
    }
    if validate_summary && matches!(input.get("markdown_only"), Some(PythonValue::Bool(true))) {
        return markdown_only(input.get("summary")?, None, None);
    }
    let mut receipt = project(&input)?;
    if !validate_summary {
        return Some(receipt);
    }
    let problems = crate::figma_validation::FigmaValidation::validate(input.get("summary")?)?;
    if let Some(warnings) = input.get("warnings") {
        let mut warnings: Vec<_> = warnings
            .as_array()?
            .iter()
            .map(|warning| warning.as_str().map(str::to_owned))
            .collect::<Option<_>>()?;
        warnings.extend(problems.iter().map(|problem| format!("schema: {problem}")));
        let mut summary = input.get("summary")?.as_object()?.clone();
        summary.insert(
            "warnings".into(),
            PythonValue::Array(warnings.iter().cloned().map(PythonValue::String).collect()),
        );
        let manifest = PythonJson::parse(&receipt.get("manifest")?.to_string())?;
        receipt["summary_json"] = json!(PythonJson::render(
            &PythonValue::Object(summary),
            true,
            false
        )?);
        receipt["manifest_json"] = json!(PythonJson::render(&manifest, true, false)?);
        markdown_sections(&mut receipt, input.get("summary")?, &warnings, None, None);
    }
    receipt
        .as_object_mut()?
        .insert("problems".into(), json!(problems));
    Some(receipt)
}

#[test]
fn candidate_and_metric_windows_require_ordered_visible_prefixes() {
    let mut packet = json!({"markdown_view":{"warnings":[],"colors":[],"textStyles":[],
        "assetCandidates":vec![json!({"id":"x"});50],
        "layoutMetrics":{"z":vec![json!({"value":4,"count":1});10],"a":[]}},
        "visibility":"","samples":{},"display_totals":[0,0,0,0,0,0,10000,22000,0]});
    let result = prepare(&packet.to_string(), true).unwrap();
    assert_eq!(result["display_rows"], json!([0, 0, 0, 0, 0, 0, 50, 10, 0]));
    assert_eq!(
        result["markdown_layout"][3]
            .as_str()
            .unwrap()
            .matches("4(1)")
            .count(),
        10
    );
    for counts in [
        json!([0, 0, 0, 0, 0, 0, 10000, 22001, 0]),
        json!([0, 0, 0, 0, 0, 0, 10000, 0, 22000]),
        json!([0, 0, 0, 0, 0, 0, 49, 22000, 0]),
        json!([0, 0, 0, 0, 0, 0, 10000, 22000]),
        json!([0, 0, 0, 0, 0, 0, 10000, 22000, 0, 0]),
        json!([false, 0, 0, 0, 0, 0, 10000, 22000, 0]),
    ] {
        packet["display_totals"] = counts;
        assert!(prepare(&packet.to_string(), true).is_none());
    }
}

#[test]
fn screens_use_distinct_shapes_and_keep_only_path_slots() {
    let mut packet = json!({"markdown_view":{"warnings":[], "flowEdges":[],
        "meta":{"fileKey":"k","startNodeId":"a","generatedAt":"t"},
        "screens":[{"type":"FRAME","width":-0.0,"height":42,"imagePath":"\0"},
                   {"type":"BOX","width":null,"height":1,"imagePath":null}]},
        "visibility":"","samples":{},"screen_groups":[["a\0a\0b","b\0","c\0C"],[0,1,0]]});
    let result = prepare(&packet.to_string(), true).unwrap();
    let lines = result["markdown_overview"].as_array().unwrap();
    let start = lines.iter().position(|s| s == "## Screens").unwrap() + 2;
    assert_eq!(lines[start], "- `a` a\0b (FRAME / -0.0x42) / image: `\0`");
    assert_eq!(lines[start + 1], "- `b`  (BOX)");
    assert_eq!(lines[start + 2], "- `c` C (FRAME / -0.0x42) / image: `\0`");
    for bad in [
        json!([0, true, 0]),
        json!([0, 1]),
        json!([1, 0, 1]),
        json!([0, 2, 0]),
        json!([0, 0, 0]),
    ] {
        packet["screen_groups"][1] = bad;
        assert!(prepare(&packet.to_string(), true).is_none());
    }
    packet["screen_groups"][1] = json!([0, 1, 0]);
    packet["screen_groups"][0][0] = json!("missing separator");
    assert!(prepare(&packet.to_string(), true).is_none());
}

#[test]
fn token_groups_share_details_only_and_bound_repeated_output() {
    let mut packet = json!({"markdown_view":{"warnings":[],
        "designTokens":{"colorStyles":[{"hex":"red"}]},
        "referencedStyles":{"colorStyles":[{"hex":"red"}]}},
        "samples":{}, "visibility":"",
        "style_groups":[[[0,0],["a","b"],["note",""]],null,null,
                        [[0,0],["x","y"],[false,true]],null,null]});
    let result = prepare(&packet.to_string(), true).unwrap();
    let lines = result["markdown_tokens"].as_array().unwrap();
    assert_eq!(lines[3], "- `a` (color details unavailable) — note");
    assert_eq!(lines[4], "- `b` (color details unavailable)");
    assert!(lines.contains(&json!("- `x` `red`")));
    assert!(lines.contains(&json!("- `y` `red` [remote]")));
    for bad in [
        json!([[1, 0], ["x", "y"], [false, true]]),
        json!([[0, 0], ["x"], [false, true]]),
        json!([[0, true], ["x", "y"], [false, true]]),
        json!([[0, 0], ["x", "y"], [false, 1]]),
    ] {
        let mut invalid = packet.clone();
        invalid["style_groups"][3] = bad;
        assert!(prepare(&invalid.to_string(), true).is_none());
    }
    packet["markdown_view"]["referencedStyles"]["colorStyles"][0]["hex"] =
        json!("x".repeat(530000));
    assert!(prepare(&packet.to_string(), true).is_none());
}

#[test]
fn prototype_replays_first_seen_rows_and_keeps_the_true_interaction_total() {
    let a = json!({"fromNodeId":"x","toNodeId":"y","toName":"A"});
    let b = json!({"fromNodeId":"x","toNodeId":"y","toName":""});
    let action = json!({"fromNodeId":"a","transition":{"durationSeconds":0}});
    let view = json!({"meta":{"fileKey":"k","startNodeId":"x","generatedAt":"t"},
        "screens":[],"warnings":[],"flowEdges":["x","","y","A","y",""],"flowInteractions":vec![action.clone();120]});
    let mut packet =
        json!({"markdown_view":view,"prototype":[121,[0,1,0,2,0,1]],"visibility":"","samples":{}});
    let mut full = view.clone();
    full["flowEdges"] = json!([a, b, a]);
    full["flowInteractions"]
        .as_array_mut()
        .unwrap()
        .push(action);
    let expected = prepare(
        &json!({"summary":full,"markdown_only":true}).to_string(),
        true,
    )
    .unwrap();
    let result = prepare(&packet.to_string(), true).unwrap();
    assert_eq!(result["markdown_overview"], expected["markdown_overview"]);
    for bad in [
        json!([31998, [0, 1, 0, 2, 0, 1]]),
        json!([119, [0, 1, 0, 2]]),
        json!([121, [1, 0, 0, 2]]),
        json!([true, [0, 1, 0, 2]]),
        json!([121, [0, 1]]),
        json!([121, [0, 1, 2]]),
        json!([121, [0, 1, 2, 3]]),
        json!([121, [0, 1, 0, true]]),
    ] {
        packet["prototype"] = bad;
        assert!(prepare(&packet.to_string(), true).is_none());
    }
    packet["prototype"] = json!([121, vec![0; 2000]]);
    packet["markdown_view"]["flowEdges"] = json!(["s".repeat(600), ""]);
    assert!(prepare(&packet.to_string(), true).is_none());
}

#[test]
fn worklist_renders_only_visible_structure_and_charges_screen_counts() {
    let mut packet = json!({"markdown_view":{"components":[{"componentId":"a","name":"A","usageCount":4}],
        "componentBlueprints":[{"componentId":"a","usageCount":4,"structure":vec![json!({"name":"row"});24]}],
        "colors":[],"textStyles":[],"warnings":[]},"visibility":"","samples":{},
        "worklist":[1,1,[30000],[1998]]});
    let result = prepare(&packet.to_string(), true).unwrap();
    assert_eq!(result["component_rows"], json!([1, 24]));
    let lines = result["markdown_candidates"].as_array().unwrap();
    assert_eq!(lines[3], "- `a` A x4 (30000 screens)");
    assert_eq!(
        lines
            .iter()
            .filter(|v| v.as_str() == Some("    - row ()"))
            .count(),
        24
    );
    for bad in [
        json!([1, 1, [30001], [1998]]),
        json!([2, 1, [2], [24]]),
        json!([1, 1, [false], [24]]),
        json!([1, 1, [2], [23]]),
        json!([1, 1, [2], []]),
    ] {
        packet["worklist"] = bad;
        assert!(prepare(&packet.to_string(), true).is_none());
    }
    packet["worklist"] = json!([1, 1, [2], [24]]);
    packet["markdown_view"]["components"][0]["usedInScreens"] = json!([]);
    assert!(prepare(&packet.to_string(), true).is_none());
}

#[test]
fn bundle_columns_share_manifest_counts_and_schema_order_but_never_serialize_surrogates() {
    let args = json!({"format":"png","scale":1,"maxFlowDepth":1,"images":true,
        "includeImageFills":false,"exportAssets":false});
    let rest = json!({"screens":[{}],"flowEdges":[],"colors":[{"hex":"bad"}],
        "textStyles":[],"assetCandidates":[]});
    let mut summary = rest.clone();
    summary["designTokens"] = json!({"colorStyles":[1],"textStyles":[{},{}],"effectStyles":[],
        "variables":{"variables":[{}, {}, {}]}});
    summary["referencedStyles"] = json!({"effectStyles":[{},{}]});
    summary["layoutNodes"] = json!([]);
    summary["componentBlueprints"] = json!([{"componentId":"a","structure":[]}]);
    let full = json!({"arguments":args,"summary":summary});
    let mut packet = json!({"arguments":args,"style_lengths":[1,2,0,3,0,0,2],
        "bundle_view":[rest,[],{"componentBlueprints":{"masks":"1","values":["a"]}}]});
    for mode in [false, true] {
        let expected = prepare(&full.to_string(), mode).unwrap();
        assert_eq!(prepare(&packet.to_string(), mode).unwrap(), expected);
    }
    packet["style_lengths"] = json!([0, 0, 0, 32000, 0, 0, 0]);
    assert!(prepare(&packet.to_string(), true).is_none());
    packet["bundle_view"] = rest;
    let receipt = prepare(&packet.to_string(), true).unwrap();
    assert_eq!(receipt["manifest"]["summary"]["variableCount"], 32000);
    assert_eq!(receipt.as_object().unwrap().len(), 2);
    for bad in [
        json!([1, 2]),
        json!([1, 0, 0, 32000, 0, 0, 0]),
        json!([0, 0, true, 0, 0, 0, 0]),
    ] {
        packet["style_lengths"] = bad;
        assert!(prepare(&packet.to_string(), false).is_none());
    }
    packet["style_lengths"] = json!([0, 0, 0, 0, 0, 0, 0]);
    packet["bundle_view"]["designTokens"] = json!({});
    assert!(prepare(&packet.to_string(), true).is_none());
}

#[test]
fn dense_visibility_reuses_the_literal_gate_and_bounds_reason_expansion() {
    let mut input = json!({"markdown_view":{"meta":{"fileKey":"k","startNodeId":"a","generatedAt":"t"},
        "screens":[],"flowEdges":[],"colors":[],"textStyles":[],"layoutMetrics":{},
        "assetCandidates":[],"warnings":[]},"visibility":"0","samples":{},"exclusions":[2,[0,-1,2]]});
    let receipt = prepare(&input.to_string(), true).unwrap();
    let lines = receipt["markdown_overview"].as_array().unwrap();
    let start = lines
        .iter()
        .position(|line| line == "## Do Not Implement — Excluded Nodes")
        .unwrap()
        + 2;
    assert_eq!(lines[start], "- `\0` \0 (\0) — reason unavailable");
    assert_eq!(lines[start + 1], lines[start]);
    assert_eq!(lines[start + 2], "- `\0` \0 (\0) — \0, \0");
    for packet in [
        json!([2, [-2]]),
        json!([true, [1]]),
        json!([31999, [-1]]),
        json!([0, [32000]]),
    ] {
        input["exclusions"] = packet;
        assert!(prepare(&input.to_string(), true).is_none());
    }
    input["exclusions"] = json!([0, [1]]);
    input["markdown_view"]["implementationInventory"] = json!({});
    assert!(prepare(&input.to_string(), true).is_none());
}

#[test]
fn exclusion_templates_charge_reasons_for_every_copy_and_report_the_true_count() {
    let mut packet = json!({"markdown_view":{"meta":{"fileKey":"k","startNodeId":"a","generatedAt":"t"},
        "warnings":[], "screens":[], "flowEdges":[]},"visibility":"","samples":{},
        "exclusions":[3992,[0,-1,1,2],[27994,2,2,2]]});
    let result = prepare(&packet.to_string(), true).unwrap();
    let lines = result["markdown_overview"].as_array().unwrap();
    let first = lines
        .iter()
        .position(|s| s == "## Do Not Implement — Excluded Nodes")
        .unwrap()
        + 2;
    assert!(lines[first - 5]
        .as_str()
        .unwrap()
        .contains("the 28000 nodes"));
    assert_eq!(lines[first], lines[first + 1]);
    assert_eq!(lines[first + 3], "- `\0` \0 (\0) — \0, \0");
    assert_eq!(lines[first + 5], "## Prototype Flow Edges");
    for bad in [
        json!([3993, [0, -1, 1, 2], [27994, 2, 2, 2]]),
        json!([0, [1], [16001]]),
        json!([0, [1], [0]]),
        json!([0, [1], [true]]),
        json!([0, [1, 1], [3, 2]]),
        json!([0, [-1], [16000, 0]]),
        json!([0, [1], [-1]]),
    ] {
        packet["exclusions"] = bad;
        assert!(prepare(&packet.to_string(), true).is_none());
    }
}

#[test]
fn variable_preview_reports_the_full_count_without_materializing_the_hidden_tail() {
    let row = json!({"name":"v","collectionId":"c","valuesByMode":{"z":{"alias":"b","resolvedHex":"#0000FF"}}});
    let data = json!({"collections":[{"id":"c","name":"old"},{"id":"c","name":"new"}],
        "variables":vec![row.clone();60]});
    let mut packet = json!({"markdown_view":{"warnings":[],"designTokens":{"variables":data}},
        "visibility":"","samples":{},"variable_total":6000});
    let result = prepare(&packet.to_string(), true).unwrap();
    assert_eq!(result["variable_total"], 6000);
    let lines = result["markdown_tokens"].as_array().unwrap();
    assert_eq!(
        lines
            .iter()
            .filter(|line| line.as_str() == Some("- `new/v` () = -> b = #0000FF"))
            .count(),
        60
    );
    assert!(lines.contains(&json!("- ... and 5940 more (see raw/variables.json)")));
    for bad in [json!(true), json!(60), json!(31999), json!(-1)] {
        packet["variable_total"] = bad;
        assert!(prepare(&packet.to_string(), true).is_none());
    }
    packet["variable_total"] = json!(61);
    let rows = &mut packet["markdown_view"]["designTokens"]["variables"]["variables"];
    rows[0]["valuesByMode"]["second"] = json!(1);
    assert!(prepare(&packet.to_string(), true).is_none());
    packet["markdown_view"]["designTokens"]["variables"]["variables"] = json!(vec![row; 59]);
    assert!(prepare(&packet.to_string(), true).is_none());
}

#[test]
fn sparse_layout_renders_the_same_sections_in_visible_order() {
    let view = json!({"meta":{"fileKey":"k","startNodeId":"a","generatedAt":"t"},
        "screens":[],"flowEdges":[],"colors":[],"textStyles":[],"layoutMetrics":{},
        "assetCandidates":[],"warnings":["last"]});
    let mut input = json!({"markdown_view":view, "visibility":"0101",
        "samples":{"3":{"id":"b"},"1":{"id":"a"}}});
    let mut summary = view.clone();
    summary["layoutNodes"] = json!([{"effectiveVisible":false},{"id":"a"},
        {"effectiveVisible":false},{"id":"b"}]);
    let literal = json!({"summary":summary,"markdown_only":true});
    let mut expected = prepare(&literal.to_string(), true).unwrap();
    assert!(expected["markdown_layout"].is_array());
    expected["layout_rows"] = json!([1, 3]);
    assert_eq!(prepare(&input.to_string(), true).unwrap(), expected);
    assert!(prepare(&input.to_string(), false).is_none());
    for flags in ["1100", "0100", "0101x"] {
        input["visibility"] = json!(flags);
        assert!(prepare(&input.to_string(), true).is_none());
    }
}

#[test]
fn manifest_counts_python_sequences_and_declines_invalid_values() {
    let mut request = json!({"summary":{
        "screens":"홈🖼","flowEdges":{"a":1},"colors":[],"textStyles":[],"assetCandidates":[],
        "designTokens":{"colorStyles":[],"textStyles":[],"effectStyles":[],"variables":{}}
    },"arguments":{"format":"png","scale":2.0,"maxFlowDepth":1,"images":true,
        "includeImageFills":false,"exportAssets":false}});
    let result = prepare(&request.to_string(), false).unwrap();
    let counts = &result["manifest"]["summary"];
    assert_eq!(counts["screenCount"], 2);
    assert_eq!(counts["flowEdgeCount"], 1);
    assert_eq!(counts["textRunCount"], 0);
    assert_eq!(
        prepare(&request.to_string(), true).unwrap()["manifest"],
        result["manifest"]
    );
    request["summary"]["textRuns"] = Value::Null;
    assert!(prepare(&request.to_string(), false).is_none());
    request["summary"]["textRuns"] = json!([]);
    request["arguments"]["images"] = json!(1);
    assert!(prepare(&request.to_string(), false).is_none());
}
