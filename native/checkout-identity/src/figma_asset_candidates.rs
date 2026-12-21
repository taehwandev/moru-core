//! owner: ordered Figma asset candidate extraction and vector geometry hashing;
//! allowed imports: ordered Python JSON, Figma inventory, paints, node IDs and SHA-1; forbidden
//! imports: filesystem and network; callers/tests: guarded asset candidate probe
//! and offline extraction fixtures.
use super::target::Target;
use crate::python_json::{Object, PythonJson, Value};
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

pub(super) fn summarize(text: &str) -> Option<serde_json::Value> {
    if text.len() > 1024 * 1024 {
        return None;
    }
    let input = PythonJson::parse(text)?;
    let restored;
    let (nodes, provenance) = match &input {
        Value::Array(nodes) => (nodes, None),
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
    let mut output = Vec::new();
    for node in nodes {
        if let Some(row) = candidate(node)? {
            output.push(row)
        }
    }
    if let Some((documents, labels)) = provenance {
        ancestry::enrich(&mut output, documents, labels)?;
    }
    let rows = Value::Array(output);
    let encoded = PythonJson::render(&rows, false, false)?;
    let mut reply = serde_json::json!({"assets_json": encoded});
    if let Some(groups) =
        provenance.and_then(|_| super::asset_inventory::groups::inventory(rows.as_array()?))
    {
        reply["inventory_json"] = serde_json::Value::String(groups);
    }
    Some(reply)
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
