//! owner: ordered flattening and visibility of overlapping Figma layout trees;
//! allowed imports: Python JSON, Figma numeric and paint projection, node IDs;
//! forbidden imports: I/O and provider APIs; callers/tests: guarded layout probe.
use super::{number::round_number, target::Target};
use crate::python_json::{Number, Object, PythonJson, Value};
use std::collections::{HashMap, HashSet};
#[path = "figma_layout_forest.rs"]
pub(super) mod forest;
#[path = "figma_rendered_paints.rs"]
mod paints;
#[path = "figma_layout_paints.rs"]
mod shared;

const MAX_DEPTH: usize = 128;
const FIELDS: &[&str] = &[
    "layoutMode",
    "layoutWrap",
    "primaryAxisAlignItems",
    "counterAxisAlignItems",
    "counterAxisAlignContent",
    "primaryAxisSizingMode",
    "counterAxisSizingMode",
    "layoutPositioning",
    "layoutAlign",
    "layoutGrow",
    "layoutSizingHorizontal",
    "layoutSizingVertical",
    "itemSpacing",
    "counterAxisSpacing",
    "paddingTop",
    "paddingRight",
    "paddingBottom",
    "paddingLeft",
    "cornerRadius",
    "rectangleCornerRadii",
    "minWidth",
    "maxWidth",
    "minHeight",
    "maxHeight",
    "constraints",
    "clipsContent",
    "overflowDirection",
    "opacity",
    "blendMode",
    "isMask",
    "maskType",
    "rotation",
    "relativeTransform",
    "size",
    "strokeWeight",
    "strokeAlign",
    "individualStrokeWeights",
    "strokeDashes",
    "visible",
];

fn round_value(value: &Value) -> Option<Value> {
    Some(match value {
        Value::Number(n) => Value::Number(round_number(n)?),
        Value::Array(a) => Value::Array(a.iter().map(round_value).collect::<Option<_>>()?),
        Value::Object(o) => {
            let mut out = Object::new();
            for (k, v) in o.iter() {
                out.insert(k.clone(), round_value(v)?);
            }
            Value::Object(out)
        }
        v => v.clone(),
    })
}
fn field(node: &Value, k: &str) -> Value {
    node.get(k)
        .cloned()
        .unwrap_or_else(|| Value::String(String::new()))
}
fn reasons_list(reasons: &[String]) -> Value {
    Value::Array(reasons.iter().cloned().map(Value::String).collect())
}
fn entry(
    node: &Value,
    id: &str,
    parent: Option<&str>,
    depth: usize,
    reasons: &[String],
) -> Option<Object> {
    let mut out = Object::new();
    for (key, val) in [
        ("id", Value::String(id.into())),
        ("name", field(node, "name")),
        ("type", field(node, "type")),
        (
            "parentId",
            parent
                .map(|p| Value::String(p.into()))
                .unwrap_or(Value::Null),
        ),
        ("depth", Value::Number(Number::Integer(depth.to_string()))),
        ("effectiveVisible", Value::Bool(reasons.is_empty())),
    ] {
        out.insert(key.into(), val);
    }
    if !reasons.is_empty() {
        out.insert("visibilityReasons".into(), reasons_list(reasons));
    }
    for key in ["absoluteBoundingBox", "absoluteRenderBounds"] {
        if node[key].as_object().is_some_and(|o| !o.is_empty()) {
            out.insert(key.into(), round_value(&node[key])?);
        }
    }
    for &key in FIELDS {
        if let Some(v) = node.get(key) {
            out.insert(key.into(), round_value(v)?);
        }
    }
    if let Some(c) = node["componentId"].as_str().filter(|s| !s.is_empty()) {
        out.insert("componentId".into(), Value::String(Target::offline_id(c)?));
    }
    Some(out)
}
struct Layout<'a> {
    shared_paints: Option<shared::Shared>,
    shared_properties: Option<shared::Shared>,
    sources: Option<Vec<&'a Value>>,
    rows: Vec<Object>,
    by_id: HashMap<String, usize>,
    budget: usize,
    path: Vec<usize>,
    source_paths: Option<Vec<Vec<usize>>>,
    remaining_indices: usize,
}
impl<'a> Layout<'a> {
    fn merge(&mut self, index: usize, extra: &[String]) -> Option<()> {
        if extra.is_empty() {
            return Some(());
        }
        let row = &mut self.rows[index];
        let mut seen = HashSet::new();
        let mut reasons = Vec::new();
        if let Some(previous) = row.get("visibilityReasons") {
            for v in previous.as_array()? {
                let r = v.as_str()?;
                self.budget = self.budget.checked_sub(r.len() + 1)?;
                if seen.insert(r) {
                    reasons.push(r.to_owned());
                }
            }
        }
        for r in extra {
            if seen.insert(r) {
                reasons.push(r.clone());
            }
        }
        row.insert("effectiveVisible".into(), Value::Bool(false));
        row.insert("visibilityReasons".into(), reasons_list(&reasons));
        Some(())
    }
    fn walk(
        &mut self,
        node: &'a Value,
        parent: Option<&str>,
        depth: usize,
        ancestors: &mut Vec<String>,
    ) -> Option<()> {
        if !node.is_object() {
            return Some(());
        }
        if depth > MAX_DEPTH {
            return None;
        }
        let raw = node.get("id").map(PythonJson::string).unwrap_or_default();
        let id = Target::offline_id(&raw)?;
        let hidden = matches!(node["visible"], Value::Bool(false));
        let transparent = match &node["opacity"] {
            Value::Number(n) => n.as_float()? <= 0.0,
            _ => false,
        };
        let len = ancestors.len();
        if hidden {
            ancestors.push("self.visible=false".into());
        }
        if transparent {
            ancestors.push("self.opacity=0".into());
        }
        self.budget = self.budget.checked_sub(
            ancestors.iter().map(|s| s.len() + 1).sum::<usize>() + parent.map_or(0, str::len) + 48,
        )?;
        let shared_paints = match &mut self.shared_paints {
            Some(table) => Some(table.take(node)?),
            None => None,
        };
        let shared_properties = match &mut self.shared_properties {
            Some(table) => Some(table.take(node)?),
            None => None,
        };
        if let Some(&index) = self.by_id.get(&id) {
            self.merge(index, ancestors)?;
        } else {
            let mut row = entry(node, &id, parent, depth, ancestors)?;
            let props = shared_properties
                .cloned()
                .unwrap_or_else(|| shared::Shared::properties(node));
            if !props.as_object()?.is_empty() {
                row.insert("componentProperties".into(), props);
            }
            let paints = match shared_paints {
                Some(value) => value.clone(),
                None => Value::Object(paints::render(node)?),
            };
            if !paints.as_object()?.is_empty() {
                row.insert("renderedPaints".into(), paints);
            }
            if !id.is_empty() {
                self.by_id.insert(id.clone(), self.rows.len());
            }
            if self.source_paths.is_some() {
                if self.path.len() > self.remaining_indices {
                    // A deep tree may still fit the ordinary layout receipt.
                    self.source_paths = None;
                } else if let Some(paths) = &mut self.source_paths {
                    self.remaining_indices -= self.path.len();
                    paths.push(self.path.clone());
                }
            }
            if let Some(sources) = &mut self.sources {
                sources.push(node);
            }
            self.rows.push(row);
        }
        ancestors.truncate(len);
        let current = if id.is_empty() {
            parent
        } else {
            Some(id.as_str())
        };
        if let Some(children) = node.get("children").filter(|v| PythonJson::truthy(v)) {
            // The reference walk ignores characters and mapping keys.
            if matches!(children, Value::String(_) | Value::Object(_)) {
                return Some(());
            }
            let children = children.as_array()?;
            if hidden || transparent {
                let label = if id.is_empty() {
                    PythonJson::string(&field(node, "name"))
                } else {
                    id.clone()
                };
                let label = if label.is_empty() { "unknown" } else { &label };
                if hidden {
                    ancestors.push(format!("ancestor:{label}.visible=false"));
                }
                if transparent {
                    ancestors.push(format!("ancestor:{label}.opacity=0"));
                }
            }
            for (index, child) in children.iter().enumerate() {
                if self.source_paths.is_some() {
                    self.path.push(index);
                }
                self.walk(child, current, depth + 1, ancestors)?;
                self.path.truncate(depth + 1);
            }
            ancestors.truncate(len);
        }
        Some(())
    }
}
fn visible_metrics(sources: &[&Value], rows: &[Object]) -> Option<String> {
    let mut visible = Vec::new();
    for (&node, row) in sources.iter().zip(rows) {
        if !matches!(row.get("effectiveVisible"), Some(Value::Bool(true)))
            || row.get("id")?.as_str()?.is_empty()
        {
            continue;
        }
        // Read original values: rounding the flattened rows again changes 0.0 to 0.
        visible.push(node);
    }
    let metrics =
        super::layout_metrics::distribution::metrics(visible.iter().map(|&node| (node, 1)))?;
    serde_json::to_string(&metrics).ok()
}

pub(super) fn summarize(text: &str) -> Option<serde_json::Value> {
    if text.len() > 1024 * 1024 {
        return None;
    }
    let input = PythonJson::parse(text)?;
    let mut layout = Layout {
        shared_paints: None,
        shared_properties: None,
        sources: matches!(input.get("includeMetrics"), Some(Value::Bool(true))).then(Vec::new),
        rows: Vec::new(),
        by_id: HashMap::new(),
        budget: 2 * 1024 * 1024,
        path: Vec::new(),
        source_paths: matches!(input.get("sourcePaths"), Some(Value::Bool(true))).then(Vec::new),
        remaining_indices: 65536,
    };
    let combined = input.get("documents").is_some();
    let documents = if combined {
        &input["documents"]
    } else {
        &input
    };
    let restored;
    let roots = if let Some(rows) = documents.as_array() {
        rows
    } else {
        let properties = documents.get("propertyForest");
        restored = if let Some(forest) = properties.or_else(|| documents.get("paintForest")) {
            (layout.shared_paints, layout.shared_properties) = shared::Shared::parse(documents)?;
            forest::restore(forest)?
        } else {
            forest::restore(documents)?
        };
        &restored
    };
    for (index, document) in roots.iter().enumerate() {
        if layout.source_paths.is_some() {
            layout.path.clear();
            layout.path.push(index);
        }
        layout.walk(document, None, 0, &mut Vec::new())?;
    }
    if layout
        .shared_paints
        .as_ref()
        .is_some_and(|p| !p.exhausted())
        || layout
            .shared_properties
            .as_ref()
            .is_some_and(|p| !p.exhausted())
    {
        return None;
    }
    let metrics = layout
        .sources
        .as_deref()
        .and_then(|sources| visible_metrics(sources, &layout.rows));
    let rows = Value::Array(layout.rows.into_iter().map(Value::Object).collect());
    let encoded = PythonJson::render(&rows, false, false)?;
    let mut response = if combined {
        super::visibility_inventory::rows::from_rows(&rows)?
    } else {
        serde_json::json!({})
    };
    if let Some(paths) = layout.source_paths {
        response["source_paths_json"] = serde_json::to_string(&paths).ok()?.into();
    }
    if let Some(metrics) = metrics {
        // Older projections counted anonymous rows. Mark the corrected subset
        // separately so a mixed-version caller can safely recompute it.
        let anonymous = rows
            .as_array()?
            .iter()
            .any(|row| row["id"].as_str() == Some(""));
        let key = if anonymous {
            "identified_metrics_json"
        } else {
            "metrics_json"
        };
        response[key] = metrics.into();
    }
    response["layout_nodes_json"] = encoded.into();
    Some(response)
}

#[test]
fn shared_paints_follow_objects_including_overlaps_but_skip_empty_slots() {
    use serde_json::json;
    let paint = json!({"type":"SOLID","color":{"r":1,"g":0,"b":0}});
    let raw = json!({"documents":[
        {"id":"1:1","children":[null,{"id":"2-1","fills":[paint],"itemSpacing":2}]},
        {"id":"2:1","visible":false},{"id":"3:1","fills":[paint]}
    ],"sourcePaths":true,"includeMetrics":true});
    let packet = json!({"paintForest":{"roots":3,
        "shapes":[["id"],["id","itemSpacing"],["id","visible"]],
        "preorder":[[2,0,"1:1"],[0,null],[0,1,"2-1",2],[0,2,"2:1",false],[0,0,"3:1"]]},
        "paintRows":[{},{"fills":[paint]}],"paintOrder":[0,1,0,1]});
    let combined = json!({"documents":packet,"sourcePaths":true,"includeMetrics":true});
    let expected = summarize(&raw.to_string()).unwrap();
    assert_eq!(summarize(&combined.to_string()).unwrap(), expected);
    assert_eq!(
        summarize(&packet.to_string()).unwrap()["layout_nodes_json"],
        expected["layout_nodes_json"]
    );
    for bad in [
        json!([0, 1, 0]),
        json!([0, 1, 0, 1, 0]),
        json!([0, 1, 2, 1]),
        json!([0, 1, true, 1]),
    ] {
        let mut invalid = packet.clone();
        invalid["paintOrder"] = bad;
        assert!(summarize(&invalid.to_string()).is_none());
    }
    let mut invalid = packet.clone();
    invalid["paintRows"][0] = json!({"visible":false});
    assert!(summarize(&invalid.to_string()).is_none());
    invalid["paintRows"][0] = json!({"background":"a".repeat(524288)});
    assert!(summarize(&invalid.to_string()).is_none());
    let mut mixed = packet;
    mixed["paintForest"]["shapes"][1][1] = json!("fills");
    assert!(summarize(&mixed.to_string()).is_none());
}

#[test]
fn layout_ignores_non_node_iterables_without_leaking_ancestor_visibility() {
    use serde_json::json;
    let mut docs = json!([{"id":"1:1","visible":false},{"id":"2:2"}]);
    let baseline = summarize(&docs.to_string()).unwrap();
    for children in [json!({"key":{"id":"3:3"}}), json!("abc"), json!(false)] {
        docs[0]["children"] = children;
        for input in [docs.clone(), json!({"documents":docs})] {
            let result = summarize(&input.to_string()).unwrap();
            assert_eq!(result["layout_nodes_json"], baseline["layout_nodes_json"]);
        }
    }
    docs[0]["children"] = json!([{"id":"3:3"}]);
    assert_ne!(summarize(&docs.to_string()).unwrap(), baseline);
    docs[0]["children"] = json!(1);
    assert!(summarize(&docs.to_string()).is_none());
}

#[test]
fn source_paths_keep_first_occurrence_and_original_child_indices() {
    use serde_json::json;
    let mut request = json!({"documents":[
        {"id":"1:1","children":[null,{"id":"2:2","children":[{"id":"3:3"}]},{"id":"4:4"}]},
        {"id":"2:2","children":[{"id":"5:5"}]}
    ]});
    assert!(summarize(&request.to_string())
        .unwrap()
        .get("source_paths_json")
        .is_none());
    request["sourcePaths"] = json!(true);
    let result = summarize(&request.to_string()).unwrap();
    assert_eq!(
        result["source_paths_json"],
        "[[0],[0,1],[0,1,0],[0,2],[1,0]]"
    );
}

#[test]
fn layout_metrics_use_original_sources_after_visibility_merges() {
    let request = serde_json::json!({"includeMetrics":true,"documents":[
        {"id":"1:1","itemSpacing":0.002,"rectangleCornerRadii":[4,4,6,6]},
        {"id":"2:1","itemSpacing":12},
        {"id":"3:1","visible":false,"children":[{"id":"2:1"}]}
    ]});
    let result = summarize(&request.to_string()).unwrap();
    let metrics: serde_json::Value =
        serde_json::from_str(result["metrics_json"].as_str().unwrap()).unwrap();
    let standalone =
        super::layout_metrics::summarize(&serde_json::json!([request["documents"][0]]).to_string())
            .unwrap();
    assert_eq!(metrics, standalone["metrics"]);
    assert_eq!(metrics["itemSpacing"][0]["value"], "0.0");
    assert_eq!(metrics["cornerRadius"][0]["count"], 2);
}

#[test]
fn anonymous_layout_rows_do_not_contribute_to_inventory_or_metrics() {
    let request = serde_json::json!({"sourcePaths":true,"includeMetrics":true,"documents":[
        {"itemSpacing":99,"children":[{"id":"1-2","itemSpacing":4}]}
    ]});
    let receipt = summarize(&request.to_string()).unwrap();
    let standalone =
        super::visibility_inventory::build(receipt["layout_nodes_json"].as_str().unwrap()).unwrap();
    assert_eq!(receipt["inventory_json"], standalone["inventory_json"]);
    assert!(receipt.get("metrics_json").is_none());
    let metrics: serde_json::Value =
        serde_json::from_str(receipt["identified_metrics_json"].as_str().unwrap()).unwrap();
    assert_eq!(
        metrics["itemSpacing"],
        serde_json::json!([{"value":"4","count":1}])
    );
}
