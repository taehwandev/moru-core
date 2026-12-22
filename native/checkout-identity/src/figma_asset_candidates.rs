//! owner: ordered Figma asset candidate extraction and vector geometry hashing;
//! allowed imports: ordered Python JSON, Figma inventory, paints, node IDs and SHA-1; forbidden
//! imports: filesystem and network; callers/tests: guarded asset candidate probe
//! and offline extraction fixtures.
use super::target::Target;
use crate::python_json::{Number, Object, PythonJson, Value};
use sha1::{Digest, Sha1};

#[path = "figma_asset_ancestry.rs"]
mod ancestry;

const SIGNATURE: &[&str] = &[
    "type",
    "name",
    "size",
    "absoluteBoundingBox",
    "fills",
    "strokes",
    "strokeWeight",
    "strokeAlign",
    "individualStrokeWeights",
    "cornerRadius",
    "rectangleCornerRadii",
    "effects",
    "opacity",
    "blendMode",
    "fillGeometry",
    "strokeGeometry",
];

fn sorted(value: &Value) -> Value {
    match value {
        Value::Object(fields) => {
            let mut entries: Vec<_> = fields.iter().collect();
            entries.sort_unstable_by(|a, b| a.0.cmp(b.0));
            let mut ordered = Object::new();
            for (key, v) in entries {
                ordered.insert(key.clone(), sorted(v));
            }
            Value::Object(ordered)
        }
        Value::Array(items) => Value::Array(items.iter().map(sorted).collect()),
        other => other.clone(),
    }
}

fn dedup(node: &Value, refs: &[String]) -> Option<String> {
    if !refs.is_empty() {
        let mut ordered: Vec<_> = refs.iter().map(String::as_str).collect();
        ordered.sort_unstable();
        return Some(format!("img:{}", ordered.join(",")));
    }
    let mut signature = Object::new();
    for key in SIGNATURE {
        if let Some(v) = node.get(key) {
            signature.insert((*key).into(), v.clone());
        }
    }
    let bytes = PythonJson::render(&sorted(&Value::Object(signature)), false, true)?;
    Some(format!("vec:{:x}", Sha1::digest(bytes.as_bytes())))
}

fn field(row: &Value, key: &str) -> Value {
    row.get(key)
        .cloned()
        .unwrap_or_else(|| Value::String(String::new()))
}

fn candidate(node: &Value) -> Option<Option<Value>> {
    node.as_object()?;
    let export = node.get("exportSettings").filter(|v| PythonJson::truthy(v));
    let mut refs = Vec::new();
    for key in ["fills", "strokes"] {
        for p in super::paint::Paint::items(&node[key])? {
            if p["type"].as_str() == Some("IMAGE") && PythonJson::truthy(&p["imageRef"]) {
                refs.push(PythonJson::string(&p["imageRef"]));
            }
        }
    }
    let kind = field(node, "type");
    if matches!(kind, Value::Array(_) | Value::Object(_)) {
        return None;
    }
    if export.is_none()
        && refs.is_empty()
        && !matches!(kind.as_str(), Some("VECTOR" | "BOOLEAN_OPERATION"))
    {
        return Some(None);
    }
    let id = Target::offline_id(&PythonJson::string(&field(node, "id")))?;
    let key = dedup(node, &refs)?;
    let mut out = Object::new();
    for (k, v) in [
        ("id", Value::String(id)),
        ("name", field(node, "name")),
        ("type", kind),
        (
            "exportSettings",
            export.cloned().unwrap_or_else(|| Value::Array(Vec::new())),
        ),
        (
            "imageRefs",
            Value::Array(refs.into_iter().map(Value::String).collect()),
        ),
        ("dedupKey", Value::String(key)),
    ] {
        out.insert(k.into(), v);
    }
    Some(Some(Value::Object(out)))
}

fn candidate_rows(nodes: &[Value]) -> Option<Vec<Value>> {
    let mut output = Vec::new();
    let [Value::String(tag), Value::Array(templates), Value::Array(order), Value::Array(ids)] =
        nodes
    else {
        for node in nodes {
            if let Some(row) = candidate(node)? {
                output.push(row);
            }
        }
        return Some(output);
    };
    if tag != "asset-templates"
        || order.len() != ids.len()
        || templates.len() >= ids.len()
        || ids.len() > (32000 - 5) / 2
    {
        return None;
    }
    // The ID is not part of the signature. Compute paint references, export
    // eligibility and the geometry key just once for each distinct definition.
    let mut cache = Vec::new();
    let mut remaining = 1024 * 1024_usize;
    for (slot, raw) in order.iter().zip(ids) {
        let Value::Number(Number::Integer(slot)) = slot else {
            return None;
        };
        let slot = slot.parse::<usize>().ok()?;
        if slot == cache.len() {
            let template = templates.get(slot)?;
            if template.get("id").is_some() {
                return None;
            }
            cache.push(match candidate(template)? {
                Some(row) => {
                    let cost = PythonJson::render(&row, false, false)?.len() + 1;
                    Some((row, cost))
                }
                None => None,
            });
        }
        let raw = raw.as_str()?;
        if let Some((template, cost)) = cache.get(slot)? {
            remaining = remaining.checked_sub(*cost)?.checked_sub(raw.len())?;
            let mut row = template.as_object()?.clone();
            row.insert("id".into(), Value::String(Target::offline_id(raw)?));
            output.push(Value::Object(row));
        }
    }
    (cache.len() == templates.len()).then_some(output)
}

fn screen_documents(packet: &Value) -> Option<Value> {
    let [keys, forest] = packet.as_array()?.as_slice() else {
        return None;
    };
    let keys = keys.as_array()?;
    let roots = super::layout_nodes::forest::restore(forest)?;
    if keys.len() != roots.len() {
        return None;
    }
    let mut documents = Object::new();
    for (key, root) in keys.iter().zip(roots) {
        let key = key.as_str()?;
        if documents.contains_key(key) || !root.is_object() {
            return None;
        }
        documents.insert(key.into(), root);
    }
    Some(Value::Object(documents))
}

fn ancestry_only(input: &Object, ids: &[Value]) -> Option<serde_json::Value> {
    if input.len() != 3 || ids.len() > 32000 {
        return None;
    }
    let restored;
    let documents = if let Some(packet) = input.get("document_forest") {
        restored = screen_documents(packet)?;
        &restored
    } else {
        input.get("documents")?
    };
    let mut rows = Vec::with_capacity(ids.len());
    for id in ids {
        // The candidate pass already normalized these IDs, including duplicates.
        id.as_str()?;
        let mut row = Object::new();
        row.insert("id".into(), id.clone());
        rows.push(Value::Object(row));
    }
    ancestry::enrich(&mut rows, documents, input.get("component_labels")?)?;
    let encoded = PythonJson::render(&Value::Array(rows), false, false)?;
    Some(serde_json::json!({"ancestry_json": encoded}))
}

pub(super) fn summarize(text: &str) -> Option<serde_json::Value> {
    if text.len() > 1024 * 1024 {
        return None;
    }
    let input = PythonJson::parse(text)?;
    let restored;
    let (nodes, provenance) = match &input {
        Value::Array(nodes) => (nodes, None),
        Value::Object(fields) if fields.contains_key("asset_ids") => {
            return ancestry_only(fields, fields.get("asset_ids")?.as_array()?);
        }
        Value::Object(fields) if fields.len() == 3 && fields.contains_key("document_forest") => {
            restored = screen_documents(fields.get("document_forest")?)?;
            (
                fields.get("nodes")?.as_array()?,
                Some((&restored, fields.get("component_labels")?)),
            )
        }
        Value::Object(fields) if fields.len() == 3 => (
            fields.get("nodes")?.as_array()?,
            Some((fields.get("documents")?, fields.get("component_labels")?)),
        ),
        _ => return None,
    };
    let mut output = candidate_rows(nodes)?;
    if let Some((documents, labels)) = provenance {
        ancestry::enrich(&mut output, documents, labels)?;
    }
    let rows = Value::Array(output);
    let encoded = PythonJson::render(&rows, false, false)?;
    let mut reply = serde_json::json!({"assets_json": encoded});
    if let Some(groups) = provenance.and_then(|_| super::asset_inventory::groups::inventory(&rows))
    {
        reply["inventory_json"] = serde_json::Value::String(groups);
    }
    Some(reply)
}

#[test]
fn split_candidate_ids_share_first_seen_ancestry_without_geometry() {
    use serde_json::json;
    let mut input = json!({
        "asset_ids":["3:1","other","3:1"],
        "component_labels":{"9:1":"First"},
        "documents":{"1:1":{"id":"1-1","children":[{"id":"2:1","name":"Card","componentId":"9-1",
            "children":[{"id":"3-1"}]}]},"4:1":{"id":"3:1"}}
    });
    let result = summarize(&input.to_string()).unwrap();
    let rows: serde_json::Value =
        serde_json::from_str(result["ancestry_json"].as_str().unwrap()).unwrap();
    let first = json!({"id":"3:1","nearestComponentName":"First","renderFallbackIds":[{"id":"2:1","name":"Card"}]});
    assert_eq!(rows, json!([first, {"id":"other"}, first]));
    input.as_object_mut().unwrap().remove("documents");
    input["document_forest"] = json!([["1:1","4:1"],{"roots":2,"preorder":[
        [1,{"id":"1-1"}],[1,{"id":"2:1","name":"Card","componentId":"9-1"}],
        [0,{"id":"3-1"}],[0,{"id":"3:1"}]]}]);
    assert_eq!(summarize(&input.to_string()).unwrap(), result);
    input["asset_ids"][2] = json!(false);
    assert!(summarize(&input.to_string()).is_none());
}

#[test]
fn shared_assets_keep_individual_ancestry_and_inventory_order() {
    use serde_json::json;
    let vector = json!({"type":"VECTOR","name":"Vector","size":{"x":2,"y":3}});
    let image = json!({"type":"FRAME","fills":[{"type":"IMAGE","imageRef":"ref"}]});
    let empty = json!({"type":"TEXT"});
    let mut request = json!({
        "documents":{"screen":{"id":"s","children":[
            {"id":"p","componentId":"8-1","children":[{"id":"1:1"}]},
            {"id":"q","componentId":"8-2","children":[{"id":"1:3"}]}]}},
        "component_labels":{"8:1":"One","8:2":"Two"},
        "nodes":[vector,empty,image,vector,image]
    });
    let ids = ["1-1", "1:2", "b", "1:3", "a"];
    for (index, id) in ids.iter().enumerate() {
        request["nodes"][index]["id"] = json!(id);
    }
    let expected = summarize(&request.to_string()).unwrap();
    request["nodes"] = json!([
        "asset-templates",
        [vector, empty, image],
        [0, 1, 2, 0, 2],
        ids
    ]);
    assert_eq!(summarize(&request.to_string()).unwrap(), expected);
    for bad in [
        json!([[{"id":"x"}],[0,0],["a","b"]]),
        json!([[{}], [0, 0], ["a"]]),
        json!([[{}], [0, true], ["a", "b"]]),
        json!([[{}, {}], [1, 0, 0], ["a", "b", "c"]]),
        json!([[{}, {}], [0, 0, 0], ["a", "b", "c"]]),
        json!([[{"type":"VECTOR","name":"x".repeat(524288)}],[0,0],["a","b"]]),
    ] {
        let input = json!(["asset-templates", bad[0], bad[1], bad[2]]);
        assert!(summarize(&input.to_string()).is_none());
    }
}

#[test]
fn forest_keys_exclude_screens_and_keep_first_seen_parent() {
    use serde_json::json;
    let mut request = json!({
        "nodes":[{"id":"3:1","type":"VECTOR"}],
        "component_labels":{"9:1":"First"},
        "documents":{"1:1":{"id":"1-1","children":[{"id":"2:1","componentId":"9-1",
            "children":[{"id":"3-1"}]}]},"4:1":{"id":"3:1"}}
    });
    let expected = summarize(&request.to_string()).unwrap();
    request.as_object_mut().unwrap().remove("documents");
    request["document_forest"] = json!([["1:1","4:1"],{"roots":2,"preorder":[
        [1,{"id":"1-1"}],[1,{"id":"2:1","componentId":"9-1"}],
        [0,{"id":"3-1"}],[0,{"id":"3:1"}]]}]);
    assert_eq!(summarize(&request.to_string()).unwrap(), expected);
    for keys in [json!(["1:1"]), json!(["1:1", "1:1"]), json!([true, "4:1"])] {
        request["document_forest"][0] = keys;
        assert!(summarize(&request.to_string()).is_none());
    }
}

#[test]
fn document_ids_link_asset_ancestors_and_inventory() {
    let mut input = serde_json::json!({
        "nodes":[{"id":"٣-４","type":"VECTOR","fills":{"skip":{}}}],
        "documents":{"1:1":{"id":"1-1","children":[{"id":"２-٢","componentId":"９-1","children":[{"id":"٣:４"}]}]}},
        "component_labels":{"９:1":"Label"}
    });
    let reply = summarize(&input.to_string()).unwrap();
    let rows: serde_json::Value =
        serde_json::from_str(reply["assets_json"].as_str().unwrap()).unwrap();
    assert_eq!(rows[0]["id"], "٣:４");
    assert_eq!(rows[0]["nearestComponentName"], "Label");
    assert_eq!(rows[0]["renderFallbackIds"][0]["id"], "２:٢");
    input["nodes"][0]["fills"] = serde_json::json!(1);
    assert!(summarize(&input.to_string()).is_none());
}
