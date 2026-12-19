//! owner: offline bundle summary rows and catalog selection; allowed imports:
//! ordered Python JSON, paint candidates and Figma ID normalization; forbidden imports: I/O,
//! network and writes; callers/tests: bundle projection probe and offline fixtures;
//! verification: ordering, visibility, name lookup and first-wins selection.
use super::super::{color_candidates, effect_candidates, gradient_candidates, target::Target};
use crate::python_json::{Number, Object, PythonJson as Py, Value};
use std::collections::HashSet;

pub(super) fn compute(text: &str) -> Option<String> {
    let input = Py::parse(text)?;
    let [kind, data] = input.as_array()?.as_slice() else {
        return None;
    };
    let rows = match kind.as_str()? {
        "solid-colors" => {
            color_candidates::summarize(data["nodes"].as_array()?, data.get("variables")?)?
        }
        "gradients" => gradient_candidates::summarize(data.as_array()?)?,
        "effects" => effect_candidates::summarize(data.as_array()?)?,
        "named-style-groups" => super::named_style_groups(data)?,
        "coverage-batch" => {
            let sections = data.as_object()?;
            if sections.is_empty() || sections.iter().count() > 5 {
                return None;
            }
            let mut results = Vec::new();
            for (key, payload) in sections.iter() {
                let result = coverage_section(key, payload)
                    .map(Value::Array)
                    .unwrap_or(Value::Null);
                results.push(Value::Array(vec![string(key), result]));
            }
            results
        }
        "validation-report" => validation_report(data)?,
        "summary-index" => summary_index(data)?,
        "unique-nodes" => node_indices(data, false)?,
        "visible-nodes" => node_indices(data, true)?,
        "screen-rows" => screens(data)?,
        mode @ ("flow-links" | "prototype-links") => {
            let [interactions, edges, names, rendered] = data.as_array()?.as_slice() else {
                return None;
            };
            let names = names.as_object()?;
            vec![
                if mode == "prototype-links" {
                    super::super::prototype_interactions::links::resolve(interactions, names)
                } else {
                    link_rows(interactions, names, None)
                }
                .map(Value::Array)
                .unwrap_or(Value::Null),
                link_rows(edges, names, Some(rendered))
                    .map(Value::Array)
                    .unwrap_or(Value::Null),
            ]
        }
        "interaction-destinations" => destinations(data, false)?,
        "visible-flow-edges" => destinations(data, true)?,
        "component-labels" => component_labels(data)?,
        "blueprint-asset-keys" => asset_keys(data)?,
        "referenced-style-order" => referenced_styles(data)?,
        key => coverage_section(key, data)?,
    };
    Py::render(&Value::Array(rows), false, false)
}

fn coverage_section(kind: &str, data: &Value) -> Option<Vec<Value>> {
    Some(match kind {
        "component-coverage" => {
            let mut instances = Some(0i128);
            let mut variants = 0usize;
            for item in data.as_array()? {
                let row = item.as_object()?;
                match row.get("usageCount") {
                    Some(Value::Number(Number::Integer(n))) => {
                        instances =
                            instances.and_then(|sum| sum.checked_add(n.parse::<i128>().ok()?));
                    }
                    Some(Value::Number(_)) => instances = None,
                    _ => {}
                }
                variants += usize::from(row.get("variantProperties").is_some_and(Py::truthy));
            }
            // Replay mixed floats and overflowing integers with the bound Python sum profile.
            let total = match instances {
                Some(n) => Value::Number(Number::Integer(n.to_string())),
                None => crate::python_sum::PythonSum::sum(
                    data.as_array()?.iter().map(|item| &item["usageCount"]),
                )?,
            };
            match &total {
                Value::Number(Number::Integer(n)) if !n.starts_with('-') => {}
                Value::Number(Number::Float(n)) if n.is_finite() && *n >= 0.0 => {}
                _ => return None,
            }
            vec![total, index(variants)]
        }
        "implementation-coverage" => {
            let [ids, excluded] = data.as_array()?.as_slice() else {
                return None;
            };
            let rendered: HashSet<_> = ids.as_array()?.iter().filter_map(Value::as_str).collect();
            let omitted = excluded
                .as_array()?
                .iter()
                .filter(|row| row.as_object().is_some())
                .count();
            vec![index(rendered.len()), index(omitted)]
        }
        "layout-coverage" => {
            let [nodes, warnings] = data.as_array()?.as_slice() else {
                return None;
            };
            let mut counts = [0usize; 8];
            let fields = [
                "opacity",
                "strokeWeight",
                "rotation",
                "absoluteRenderBounds",
                "constraints",
            ];
            for node in nodes.as_array()? {
                let row = node.as_object()?;
                counts[0] += usize::from(row.get("renderedPaints").is_some_and(Py::truthy));
                for (i, field) in fields.iter().enumerate() {
                    if !matches!(row.get(*field), None | Some(Value::Null)) {
                        counts[i + 1] += 1;
                    }
                }
            }
            for warning in warnings.as_array()? {
                let text = warning.as_str()?;
                counts[6] += usize::from(text.contains("not renderable standalone"));
                counts[7] += usize::from(text.contains("Variables") || text.contains("variables"));
            }
            counts.into_iter().map(index).collect()
        }
        "icon-coverage" => {
            let rows = data.as_array()?;
            let mut unclear = 0;
            let mut named = 0;
            for row in rows {
                let icon = row.as_object()?;
                if icon.get("nameUnclear").is_some_and(Py::truthy) {
                    unclear += 1;
                    named += usize::from(icon.get("nearestComponentName").is_some_and(Py::truthy));
                }
            }
            vec![index(rows.len()), index(unclear), index(named)]
        }
        "asset-coverage" => asset_coverage(data)?,
        _ => return None,
    })
}

fn string(value: &str) -> Value {
    Value::String(value.to_owned())
}

fn index(value: usize) -> Value {
    Value::Number(Number::Integer(value.to_string()))
}

fn string_set(value: &Value) -> Option<HashSet<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn summary_index(data: &Value) -> Option<Vec<Value>> {
    let [ids, rendered] = data.as_array()?.as_slice() else {
        return None;
    };
    let rendered = string_set(rendered)?;
    let mut seen = HashSet::new();
    let mut rows = Vec::new();
    for (position, id) in ids.as_array()?.iter().enumerate() {
        let key = Target::offline_id(id.as_str()?)?;
        if !key.is_empty() && seen.insert(key.clone()) {
            let visible = Value::Bool(rendered.contains(key.as_str()));
            rows.push(Value::Array(vec![
                index(position),
                Value::String(key),
                visible,
            ]));
        }
    }
    Some(rows)
}

#[test]
fn summary_index_preserves_first_id() {
    assert_eq!(
        compute(r#"["summary-index",[["1-2","","1:2","3:4"],["1:2"]]]"#).as_deref(),
        Some(r#"[[0,"1:2",true],[3,"3:4",false]]"#)
    );
    let ids = r#"["summary-index",[["I١-２","I١:２"],["I١:２"]]]"#;
    let rows: serde_json::Value = serde_json::from_str(&compute(ids).unwrap()).unwrap();
    assert_eq!(rows, serde_json::json!([[0, "I١:２", true]]));
    assert!(compute(r#"["summary-index",[[null],[]]]"#).is_none());
}

fn node_indices(data: &Value, filter_visible: bool) -> Option<Vec<Value>> {
    let [ids, visible] = data.as_array()?.as_slice() else {
        return None;
    };
    let visible = string_set(visible)?;
    let mut seen = HashSet::new();
    let mut selected = Vec::new();
    for (position, id) in ids.as_array()?.iter().enumerate() {
        let node = Target::offline_id(id.as_str()?)?;
        let include = if filter_visible {
            visible.contains(node.as_str())
        } else {
            !node.is_empty() && seen.insert(node)
        };
        if include {
            selected.push(index(position));
        }
    }
    Some(selected)
}

fn screens(data: &Value) -> Option<Vec<Value>> {
    let (documents, dimensions, images) = match data.as_array()?.as_slice() {
        [docs, images] => (docs, None, images),
        [docs, sizes, images] => (docs, Some(sizes.as_object()?), images),
        _ => return None,
    };
    let images = images.as_object()?;
    documents
        .as_object()?
        .iter()
        .map(|(id, document)| {
            let (width, height) = if let Some(sizes) = dimensions {
                let [width, height] = sizes.get(id)?.as_array()?.as_slice() else {
                    return None;
                };
                (width.clone(), height.clone())
            } else {
                let bounds = &document["absoluteBoundingBox"];
                if Py::truthy(bounds) && !bounds.is_object() {
                    return None;
                }
                let dimension = |value: &Value| match value {
                    Value::Number(n) => super::super::number::round_number(n).map(Value::Number),
                    _ => Some(Value::Null),
                };
                (dimension(&bounds["width"])?, dimension(&bounds["height"])?)
            };
            let field = |key| document.get(key).cloned().unwrap_or_else(|| string(""));
            let mut result = Object::new();
            for (key, value) in [
                ("id", string(id)),
                ("name", field("name")),
                ("type", field("type")),
                ("width", width),
                ("height", height),
                ("imagePath", images.get(id).cloned().unwrap_or(Value::Null)),
            ] {
                result.insert(key.into(), value);
            }
            Some(Value::Object(result))
        })
        .collect()
}

fn destinations(data: &Value, filter_visible: bool) -> Option<Vec<Value>> {
    let [rows, names, visible] = data.as_array()?.as_slice() else {
        return None;
    };
    link_rows(rows, names.as_object()?, filter_visible.then_some(visible))
}

fn link_rows(rows: &Value, names: &Object, rendered: Option<&Value>) -> Option<Vec<Value>> {
    let visible = match rendered {
        Some(ids) => Some(string_set(ids)?),
        None => None,
    };
    let mut selected = Vec::new();
    for row in rows.as_array()? {
        let row = row.as_object()?;
        if let Some(visible) = &visible {
            let source = row.get("fromNodeId").map_or(Some(""), Value::as_str)?;
            if !visible.contains(Target::offline_id(source)?.as_str()) {
                continue;
            }
        }
        let label = match row.get("toNodeId") {
            None if visible.is_some() => return None,
            None => names.get(""),
            Some(Value::Null) => None,
            Some(target) => names.get(target.as_str()?),
        };
        let mut result = row.clone();
        result.insert(
            "toName".into(),
            label.cloned().unwrap_or_else(|| string("")),
        );
        selected.push(Value::Object(result));
    }
    Some(selected)
}

fn component_labels(data: &Value) -> Option<Vec<Value>> {
    data.as_array()?
        .iter()
        .map(|row| {
            let id = row.get("componentId")?.as_str()?;
            let label = ["componentSetName", "name"]
                .iter()
                .filter_map(|key| row.get(key))
                .find(|value| Py::truthy(value));
            Some(pair(id, label.map_or(Some(""), Value::as_str)?))
        })
        .collect()
}

fn asset_keys(data: &Value) -> Option<Vec<Value>> {
    let mut keys = Vec::new();
    for row in data.as_array()? {
        row.as_object()?;
        if Py::truthy(&row["id"]) && Py::truthy(&row["dedupKey"]) {
            keys.push(pair(row["id"].as_str()?, row["dedupKey"].as_str()?));
        }
    }
    Some(keys)
}

fn pair(id: &str, value: &str) -> Value {
    Value::Array(vec![string(id), string(value)])
}

fn referenced_styles(data: &Value) -> Option<Vec<Value>> {
    let [styles, sampled] = data.as_array()?.as_slice() else {
        return None;
    };
    let sampled = string_set(sampled)?;
    let mut rows = Vec::new();
    for (position, (raw_id, metadata)) in styles.as_object()?.iter().enumerate() {
        let metadata = metadata.as_object()?;
        let field = |key| metadata.get(key).map_or(Some(""), Value::as_str);
        let unobserved = !sampled.contains(Target::offline_id(raw_id)?.as_str());
        rows.push((
            field("name")?,
            unobserved,
            position,
            field("key")?,
            field("styleType")?,
        ));
    }
    rows.sort_by_key(|row| (row.0, row.1, row.2));
    let mut keys = HashSet::new();
    let mut names = HashSet::new();
    let mut selected = Vec::new();
    for (name, _, position, key, kind) in rows {
        if !key.is_empty() && !keys.insert(key) {
            continue;
        }
        if name.is_empty() || names.insert((kind, name)) {
            selected.push(index(position));
        }
    }
    Some(selected)
}

#[cfg(test)]
mod tests {
    use super::compute;
    use serde_json::Value;

    #[test]
    fn offline_bundle_projections_preserve_winners_and_order() {
        for (kind, data, expected) in [
            ("unique-nodes", r#"[["1-2","1%3A2","","2:3"],[]]"#, "[0,3]"),
            (
                "visible-nodes",
                r#"[["2:3","1-2","1:3"],["1:2","1:3"]]"#,
                "[1,2]",
            ),
            (
                "screen-rows",
                r#"[{"b":{"type":"FRAME"},"a":{"name":null}},{"b":[2.67,8],"a":[null,null]},{"b":"frames/b.png"}]"#,
                r#"[{"id":"b","name":"","type":"FRAME","width":2.67,"height":8,"imagePath":"frames/b.png"},
                    {"id":"a","name":null,"type":"","width":null,"height":null,"imagePath":null}]"#,
            ),
            (
                "interaction-destinations",
                r#"[[{"toNodeId":"1:2","triggerType":"CLICK"},{"toNodeId":null}],{"1:2":"Card"},[]]"#,
                r#"[{"toNodeId":"1:2","triggerType":"CLICK","toName":"Card"},{"toNodeId":null,"toName":""}]"#,
            ),
            (
                "visible-flow-edges",
                r#"[[{"fromNodeId":"1-1","toNodeId":"1:2"},{"fromNodeId":"2:1"}],{"1:2":"Card"},["1:1"]]"#,
                r#"[{"fromNodeId":"1-1","toNodeId":"1:2","toName":"Card"}]"#,
            ),
            (
                "component-labels",
                r#"[{"componentId":"c","componentSetName":"Set","name":"Variant"},{"componentId":"d","name":"Icon"}]"#,
                r#"[["c","Set"],["d","Icon"]]"#,
            ),
            (
                "blueprint-asset-keys",
                r#"[{"id":"a","dedupKey":"old"},{"id":"b"},{"id":"a","dedupKey":"new"}]"#,
                r#"[["a","old"],["a","new"]]"#,
            ),
            (
                "referenced-style-order",
                r#"[{"1:1":{"name":"A","key":"other","styleType":"FILL"},
                     "1-2":{"name":"A","key":"sample","styleType":"FILL"},
                     "2:1":{"name":"B","key":"other","styleType":"TEXT"},
                     "2:2":{"name":"C","key":"available","styleType":"TEXT"}},["1:2"]]"#,
                "[1,3]",
            ),
        ] {
            let output = compute(&format!(r#"["{kind}",{data}]"#))
                .unwrap_or_else(|| panic!("{kind} declined"));
            assert_eq!(
                serde_json::from_str::<Value>(&output).unwrap(),
                serde_json::from_str::<Value>(expected).unwrap(),
                "{kind}"
            );
        }
    }
}

fn counts(row: &Object, fields: &[&str]) -> Option<()> {
    fields
        .iter()
        .all(|key| matches!(row.get(*key), Some(Value::Number(_))))
        .then_some(())
}

fn validation_report(data: &Value) -> Option<Vec<Value>> {
    let [issues, coverage] = data.as_array()?.as_slice() else {
        return None;
    };
    let root = coverage.as_object()?;
    let problems = issues
        .as_array()?
        .iter()
        .map(|item| item.as_str().map(str::to_owned))
        .collect::<Option<Vec<_>>>()?;
    counts(
        root,
        &[
            "colors",
            "effects",
            "gradients",
            "screens",
            "textRuns",
            "textStyles",
        ],
    )?;
    let assets = root.get("assets")?.as_object()?;
    counts(
        assets,
        &[
            "imageFillTotal",
            "imageFillWithPath",
            "total",
            "withFallbackChain",
            "withNearestComponent",
            "withPath",
        ],
    )?;
    let layout = root.get("layoutNodes")?.as_object()?;
    counts(
        layout,
        &[
            "total",
            "withOpacity",
            "withRenderBounds",
            "withRotation",
            "withStrokeWeight",
        ],
    )?;
    let warnings = root.get("warnings")?.as_object()?;
    counts(
        warnings,
        &["assetNotRenderable", "other", "total", "variables"],
    )?;
    let components = root.get("components")?.as_object()?;
    counts(
        components,
        &["blueprints", "instances", "total", "withVariant"],
    )?;
    let icons = root.get("iconInventory")?.as_object()?;
    counts(icons, &["nameUnclear", "namedByComponent", "unique"])?;
    let variables = root.get("variables")?.as_object()?;
    counts(variables, &["count"])?;
    variables.get("metadataAvailable")?;
    let report = crate::figma_validation_report::FigmaReport::render(coverage, &problems)?;
    Some(vec![Value::String(report)])
}

fn asset_coverage(data: &Value) -> Option<Vec<Value>> {
    let mut seen = HashSet::new();
    let mut counts = [0usize; 6];
    for row in data.as_array()? {
        let Some(asset) = row.as_object() else {
            continue;
        };
        let Some(id) = asset.get("id").and_then(Value::as_str) else {
            continue;
        };
        if id.is_empty() || !seen.insert(id) {
            continue;
        }
        let has = |key| asset.get(key).is_some_and(Py::truthy);
        let path = has("assetPath");
        let image = has("imageRefs");
        let flags = [
            true,
            path,
            image,
            image && path,
            has("renderFallbackIds"),
            has("nearestComponentName"),
        ];
        for (count, flag) in counts.iter_mut().zip(flags) {
            *count += usize::from(flag);
        }
    }
    Some(counts.into_iter().map(index).collect())
}

#[test]
fn asset_coverage_keeps_first_valid_id() {
    let input = r#"["asset-coverage",[null,{"id":false},{"id":""},{"id":"a","imageRefs":["x"]},{"id":"a","assetPath":"ignored"},{"id":"b","assetPath":"p","renderFallbackIds":[1]}]]"#;
    assert_eq!(compute(input).unwrap().replace(' ', ""), "[2,1,1,0,1,0]");
    assert!(compute(r#"["asset-coverage",{}]"#).is_none());
}

#[test]
fn component_coverage_sums_signed_terms_before_validating_the_total() {
    let input = r#"["component-coverage",[{"usageCount":-3},{"usageCount":5,"variantProperties":{"x":1}},{"usageCount":true}]]"#;
    assert_eq!(compute(input).unwrap().replace(" ", ""), "[2,1]");
    let mixed =
        r#"["component-coverage",[{"usageCount":-0.5},{"usageCount":1},{"usageCount":true}]]"#;
    assert_eq!(compute(mixed).unwrap().replace(" ", ""), "[0.5,0]");
    for invalid in [
        r#"["component-coverage",[{"usageCount":-1}]]"#,
        r#"["component-coverage",[{"usageCount":-0.5}]]"#,
        r#"["component-coverage",[{"usageCount":-170141183460469231731687303715884105729}]]"#,
    ] {
        assert!(compute(invalid).is_none());
    }
}

#[test]
fn coverage_batch_keeps_valid_siblings_when_a_section_declines() {
    let input = r#"["coverage-batch",{"icon-coverage":[{}],"component-coverage":[{"usageCount":-0.5}],"implementation-coverage":[["a","a"],[{}]]}]"#;
    let rows = compute(input).unwrap();
    assert_eq!(
        serde_json::from_str::<serde_json::Value>(&rows).unwrap(),
        serde_json::json!([
            ["icon-coverage", [1, 0, 0]],
            ["component-coverage", null],
            ["implementation-coverage", [1, 1]]
        ])
    );
    assert!(compute(r#"["coverage-batch",{}]"#).is_none());
    assert!(compute(r#"["coverage-batch",[]]"#).is_none());
}

#[test]
fn screen_rows_round_raw_geometry_once_and_keep_legacy_sizes() {
    let raw = r#"["screen-rows",[{"2:1":{"absoluteBoundingBox":{"width":2.675,"height":7.9998}},"1:2":{"absoluteBoundingBox":{"width":true}}},{"2:1":"s.png"}]]"#;
    let old = r#"["screen-rows",[{"2:1":{},"1:2":{}},{"2:1":[2.67,8],"1:2":[null,null]},{"2:1":"s.png"}]]"#;
    assert_eq!(compute(raw).unwrap(), compute(old).unwrap());
    assert!(compute(r#"["screen-rows",[{"x":{"absoluteBoundingBox":true}},{}]]"#).is_none());
    assert!(
        compute(r#"["screen-rows",[{"x":{"absoluteBoundingBox":{"width":1e30}}},{}]]"#).is_none()
    );
}

#[test]
fn flow_links_keep_sections_independent_and_skip_hidden_edges() {
    let raw = r#"["flow-links",[[{"toNodeId":"2:1"}],[{"fromNodeId":"1-1","toNodeId":"2:1"},{"fromNodeId":"3:1"}],{"2:1":"Screen"},["1:1"]]]"#;
    let rows: serde_json::Value = serde_json::from_str(&compute(raw).unwrap()).unwrap();
    assert_eq!(rows[0][0]["toName"], "Screen");
    assert_eq!(rows[1].as_array().unwrap().len(), 1);
    assert_eq!(rows[1][0]["toName"], "Screen");
    let partial = compute(r#"["flow-links",[[{}],[null],{},[]]]"#).unwrap();
    let rows: serde_json::Value = serde_json::from_str(&partial).unwrap();
    assert_eq!(rows[0][0]["toName"], "");
    assert!(rows[1].is_null());
    assert!(compute(r#"["flow-links",[[],[],{}]]"#).is_none());
}

#[test]
fn wide_usage_replays_exactly_after_term_or_intermediate_overflow() {
    let input = r#"["component-coverage",[{"usageCount":170141183460469231731687303715884105727},{"usageCount":1}]]"#;
    assert_eq!(
        compute(input).unwrap().replace(" ", ""),
        "[170141183460469231731687303715884105728,0]"
    );
    let input = r#"["component-coverage",[{"usageCount":-170141183460469231731687303715884105729},{"usageCount":true},{"usageCount":170141183460469231731687303715884105731,"variantProperties":{"size":1}}]]"#;
    assert_eq!(compute(input).unwrap().replace(" ", ""), "[2,1]");
}
