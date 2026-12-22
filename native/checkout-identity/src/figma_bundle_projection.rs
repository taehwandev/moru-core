//! owner: offline bundle summary rows and catalog selection; allowed imports:
//! ordered Python JSON, paint candidates and Figma ID normalization; forbidden imports: I/O,
//! network and writes; callers/tests: bundle projection probe and offline fixtures;
//! verification: ordering, visibility, name lookup and first-wins selection.
use super::super::{color_candidates, effect_candidates, gradient_candidates, target::Target};
use crate::python_json::{Number, Object, PythonJson as Py, Value};
use std::collections::HashSet;

#[path = "figma_coverage_rows.rs"]
mod coverage_rows;
#[path = "figma_prototype_selection.rs"]
mod prototype_selection;
#[path = "figma_screen_slots.rs"]
mod screen_slots;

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
        "validation-report" => validation_report(data)?,
        "summary-index" => summary_index(data)?,
        "unique-nodes" => node_indices(data, false)?,
        "visible-nodes" => node_indices(data, true)?,
        "screen-rows"
            if data.as_array()?.first().and_then(Value::as_str) == Some("screen-slots") =>
        {
            screen_slots::project(data.as_array()?)?
        }
        "screen-rows" => screens(data)?,
        "prototype-selection" => {
            let [sources, ids, rendered] = data.as_array()?.as_slice() else {
                return None;
            };
            prototype_selection::selection(sources, ids, &string_set(rendered)?)?
        }
        "prototype-links" => {
            let [sources, edges, names, rendered] = data.as_array()?.as_slice() else {
                return None;
            };
            let names = names.as_object()?;
            sources.as_array()?;
            if let Some(result) = literal_prototype(sources, edges, names, rendered) {
                return Some(result);
            }
            let ids = edges
                .as_array()?
                .iter()
                .map(|edge| {
                    let source = edge
                        .as_object()?
                        .get("fromNodeId")
                        .map_or(Some(""), Value::as_str)?;
                    Some(string(source))
                })
                .collect::<Option<Vec<_>>>()?;
            prototype_selection::selection(sources, &Value::Array(ids), &string_set(rendered)?)?
        }
        "flow-links" => {
            let [interactions, edges, names, rendered] = data.as_array()?.as_slice() else {
                return None;
            };
            let names = names.as_object()?;
            vec![
                link_rows(interactions, names, None)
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
        key => coverage_rows::project(key, data)?,
    };
    Py::render(&Value::Array(rows), false, false)
}

fn string(value: &str) -> Value {
    Value::String(value.to_owned())
}

fn literal_prototype(
    sources: &Value,
    edges: &Value,
    names: &Object,
    rendered: &Value,
) -> Option<String> {
    // Bound label copies before allocating the expanded edge list. The full
    // receipt also charges metadata, normalized actions and JSON escaping.
    let mut remaining = 1024usize * 1024;
    for row in edges.as_array()? {
        if let Some(label) = row["toNodeId"].as_str().and_then(|id| names.get(id)) {
            remaining = remaining.checked_sub(label.as_str()?.len())?;
        }
    }
    let actions = super::super::prototype_interactions::links::resolve(sources, Some(names), 0)?;
    let visible = Value::Array(link_rows(edges, names, Some(rendered))?);
    let text = Py::render(&Value::Array(vec![actions, visible]), false, false)?;
    // Compact JSON has no literal control bytes, so quoting at most doubles it.
    if text.len() * 2 + r#"{"result_json":""}"#.len() <= 1024 * 1024 - 64 {
        return Some(text);
    }
    let bytes = serde_json::to_vec(&serde_json::json!({"result_json": &text})).ok()?;
    (bytes.len() <= 1024 * 1024 - 64).then_some(text)
}

fn index(value: usize) -> Value {
    Value::Number(Number::Integer(value.to_string()))
}

fn string_set(value: &Value) -> Option<HashSet<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn summary_index(data: &Value) -> Option<Vec<Value>> {
    let (ids, rendered) = match data.as_array()?.as_slice() {
        [ids, rendered] => (ids.as_array()?, string_set(rendered)?),
        [Value::String(tag), Value::Array(ids), Value::String(lines)]
            if tag == "rendered-lines" && ids.len() <= 32000 =>
        {
            let mut rendered = HashSet::new();
            for id in lines.split('\n') {
                if id.is_empty() || rendered.len() >= ids.len() || !rendered.insert(id) {
                    return None;
                }
            }
            (ids, rendered)
        }
        [Value::String(tag), Value::String(source), Value::String(mask), extra]
            if tag == "source-lines" && (1..=32000).contains(&mask.len()) =>
        {
            let mut rendered = string_set(extra)?;
            if rendered.len() != extra.as_array()?.len()
                || rendered.len() > mask.len()
                || rendered
                    .iter()
                    .any(|key| key.is_empty() || key.contains('\n'))
            {
                return None;
            }
            let mut ids = source.split('\n');
            for flag in mask.bytes() {
                let raw = ids.next()?;
                match flag {
                    b'0' => (),
                    b'1' if !raw.is_empty() => {
                        rendered.insert(raw);
                    }
                    _ => return None,
                }
            }
            if ids.next().is_some()
                || rendered.len() > mask.len()
                || source
                    .split('\n')
                    .zip(mask.bytes())
                    .any(|(raw, flag)| rendered.contains(raw) != (flag == b'1'))
            {
                return None;
            }
            return select_ids(source.split('\n').map(Some), &rendered, true);
        }
        _ => return None,
    };
    // The request can fit while a literal result repeating each key with
    // its index, escaped quotes and visibility bit exceeds the reply budget.
    let compact = ids.iter().try_fold(0usize, |bytes, id| {
        bytes.checked_add(id.as_str()?.len() + 20)
    })? > 1024 * 1024;
    select_ids(ids.iter().map(Value::as_str), &rendered, compact)
}

fn select_ids<'a>(
    ids: impl Iterator<Item = Option<&'a str>>,
    rendered: &HashSet<&str>,
    compact: bool,
) -> Option<Vec<Value>> {
    let mut seen = HashSet::new();
    let mut rows = Vec::new();
    let mut flags = String::new();
    for (position, id) in ids.enumerate() {
        let raw = id?;
        let key = Target::offline_id(raw)?;
        let first = !key.is_empty() && seen.insert(key.clone());
        if compact {
            flags.push(if !first {
                '-'
            } else if rendered.contains(key.as_str()) {
                'v'
            } else {
                'h'
            });
            if key != raw {
                rows.push(Value::Array(vec![index(position), Value::String(key)]));
            }
        } else if first {
            let visible = Value::Bool(rendered.contains(key.as_str()));
            rows.push(Value::Array(vec![
                index(position),
                Value::String(key),
                visible,
            ]));
        }
    }
    if compact {
        return Some(vec![
            string("index-flags"),
            Value::String(flags),
            Value::Array(rows),
        ]);
    }
    Some(rows)
}

#[test]
fn source_masks_select_normalized_first_positions_without_echoing_unchanged_ids() {
    let packet = |source: &str, mask: &str, extra: &[&str]| {
        compute(
            &serde_json::json!(["summary-index", ["source-lines", source, mask, extra]])
                .to_string(),
        )
    };
    assert_eq!(
        packet("1%2D2\n1:2\n\nI١-２\nh\nh", "010000", &["I١:２"]).as_deref(),
        Some(r#"["index-flags", "v--vh-", [[0, "1:2"], [3, "I١:２"]]]"#)
    );
    assert!(packet("x\nx", "01", &[]).is_none());
    assert!(packet("x\n", "1", &[]).is_none());
    assert!(packet("x", "2", &[]).is_none());
    assert!(packet("x", "0", &["x"]).is_none());
    assert!(packet("x", "1", &["y"]).is_none());
    let ids: Vec<_> = (0..30000)
        .map(|i| format!("I123456:123456;{i}:100"))
        .collect();
    let literal = serde_json::json!(["summary-index", [ids, []]]).to_string();
    assert!(literal.len() < 1024 * 1024);
    assert_eq!(
        serde_json::from_str::<serde_json::Value>(&compute(&literal).unwrap()).unwrap(),
        serde_json::json!(["index-flags", "h".repeat(30000), []])
    );
    assert!(packet(&"x\n".repeat(32000), &"1".repeat(32001), &[]).is_none());
}

#[test]
fn wide_index_filters_after_normalization_and_keeps_hidden_names() {
    let raw = r#"["summary-index",[["1%2D2","1:2","","3:4","I١-２"],["I١:２","1:2"]]]"#;
    let packed =
        r#"["summary-index",["rendered-lines",["1%2D2","1:2","","3:4","I١-２"],"I١:２\n1:2"]]"#;
    assert_eq!(compute(packed).unwrap(), compute(raw).unwrap());
    for invalid in [
        r#"["rendered-lines",["x"],"x\ny"]"#,
        r#"["rendered-lines",["x","y"],"x\nx"]"#,
        r#"["rendered-lines",["x","y"],"x\n"]"#,
        r#"["rendered-lines",[null],"x"]"#,
        r#"["unknown",["x"],"x"]"#,
    ] {
        assert!(compute(&format!(r#"["summary-index",{invalid}]"#)).is_none());
    }
}

#[test]
fn summary_index_preserves_first_id() {
    assert_eq!(
        compute(r#"["summary-index",[["1-2","","1:2","3:4"],["1:2"]]]"#).as_deref(),
        Some(r#"[[0, "1:2", true], [3, "3:4", false]]"#)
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
    let (documents, dimensions, images, compact) = match data.as_array()?.as_slice() {
        [docs, images] => (docs, None, images, false),
        [Value::String(tag), docs, images] if tag == "screen-cells" => (docs, None, images, true),
        [docs, sizes, images] => (docs, Some(sizes.as_object()?), images, false),
        _ => return None,
    };
    let images = images.as_object()?;
    documents
        .as_object()?
        .iter()
        .map(|(id, document)| {
            let field = |key| document.get(key).cloned().unwrap_or_else(|| string(""));
            let (name, kind, raw_width, raw_height) = if compact {
                let [name, kind, width, height] = document.as_array()?.as_slice() else {
                    return None;
                };
                (name.clone(), kind.clone(), width, height)
            } else {
                let bounds = &document["absoluteBoundingBox"];
                if dimensions.is_none() && Py::truthy(bounds) && !bounds.is_object() {
                    return None;
                }
                (
                    field("name"),
                    field("type"),
                    &bounds["width"],
                    &bounds["height"],
                )
            };
            let (width, height) = if let Some(sizes) = dimensions {
                let [width, height] = sizes.get(id)?.as_array()?.as_slice() else {
                    return None;
                };
                (width.clone(), height.clone())
            } else {
                let dimension = |value: &Value| match value {
                    Value::Number(n) => super::super::number::round_number(n).map(Value::Number),
                    _ => Some(Value::Null),
                };
                (dimension(raw_width)?, dimension(raw_height)?)
            };
            let mut result = Object::new();
            for (key, value) in [
                ("id", string(id)),
                ("name", name),
                ("type", kind),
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
    fn direct_prototype_projection_does_not_expand_shared_labels_or_triggers() {
        use serde_json::json;
        let small = json!(["prototype-links",[[{"id":"1-2","transitionNodeID":"3-4"}],
            [{"fromNodeId":"1-2","toNodeId":"3:4"}],{"3:4":"Next"},["1:2"]]]);
        let direct: Value = serde_json::from_str(&compute(&small.to_string()).unwrap()).unwrap();
        assert_eq!(direct[0][0]["toName"], "Next");
        assert_eq!(direct[1][0]["toName"], "Next");
        let actions: Vec<_> = (0..3000)
            .map(|n| json!({"destinationId":"3-4","tag":n}))
            .collect();
        let nodes = json!([{"id":"1-2","name":"Go","interactions":[{
            "trigger":{"type":"CLICK","metadata":"x".repeat(1024)}, "actions":actions}]}]);
        let edges = vec![json!({"fromNodeId":"1-2","toNodeId":"3:4"}); 2048];
        let request = json!(["prototype-links",[nodes, edges, {"3:4":"z".repeat(768)}, ["1:2"]]]);
        let output = compute(&request.to_string()).unwrap();
        assert!(output.len() < 1024 * 1024 - 64);
        let rows: Value = serde_json::from_str(&output).unwrap();
        assert_eq!(rows[0], "prototype-plan");
        let actions: Value = serde_json::from_str(rows[1].as_str().unwrap()).unwrap();
        assert_eq!(actions[0].as_array().unwrap().len(), 1);
        assert_eq!(actions[0][0]["toNodeId"], "3:4");
        assert_eq!(actions[1][2999], json!([[0, 1, 3000], 0]));
        assert_eq!(rows[2], "1".repeat(2048));
        let packed = json!(["prototype-selection",[{"indexed":request[1][0]},
            vec!["1-2";2048],["1:2"]]]);
        let compact: Value = serde_json::from_str(&compute(&packed.to_string()).unwrap()).unwrap();
        assert_eq!(rows, compact);
        assert!(compute(r#"["prototype-links",[[],[{"fromNodeId":1}],{},[]]]"#).is_none());
    }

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
    let compact = r#"["screen-rows",["screen-cells",{"2:1":["","",2.675,7.9998],"1:2":["","",true,null]},{"2:1":"s.png"}]]"#;
    assert_eq!(compute(raw).unwrap(), compute(compact).unwrap());
    for bad in [
        r#"["screen-rows",["screen-cells",{"x":["","",1]},{}]]"#,
        r#"["screen-rows",["screen-cells",{"x":{}},{}]]"#,
        r#"["screen-rows",["screen-cells",{"x":["","",1e30,2]},{}]]"#,
        r#"["screen-rows",["screen-cells",{},[]]]"#,
    ] {
        assert!(compute(bad).is_none());
    }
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
