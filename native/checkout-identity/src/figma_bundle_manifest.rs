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

fn markdown_sections(receipt: &mut Value, summary: &PythonValue, warnings: &[String]) {
    if let Some(lines) = markdown_overview::render(summary) {
        receipt["markdown_overview"] = json!(lines);
    }
    for (key, lines) in markdown_tokens::render(summary, warnings) {
        if let Some(lines) = lines {
            receipt[key] = json!(lines);
        }
    }
}

pub(super) fn prepare(text: &str, validate_summary: bool) -> Option<Value> {
    if text.len() > 1024 * 1024 {
        return None;
    }
    let input = PythonJson::parse(text)?;
    if validate_summary && matches!(input.get("markdown_only"), Some(PythonValue::Bool(true))) {
        let summary = input.get("summary")?;
        let warnings = summary
            .get("warnings")?
            .as_array()?
            .iter()
            .map(|v| v.as_str().map(str::to_owned))
            .collect::<Option<Vec<_>>>()?;
        let mut receipt = json!({});
        markdown_sections(&mut receipt, summary, &warnings);
        return Some(receipt);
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
        markdown_sections(&mut receipt, input.get("summary")?, &warnings);
    }
    receipt
        .as_object_mut()?
        .insert("problems".into(), json!(problems));
    Some(receipt)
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
