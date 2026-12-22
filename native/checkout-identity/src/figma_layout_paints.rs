//! owner: repeated Figma layout paints and properties; allowed imports: ordered JSON and sibling paint renderer;
//! forbidden imports: process, IO and providers; callers/tests: layout_nodes and offline forest fixtures;
//! verification: compare ordered snapshots and decline invalid references or excessive expansion.
use crate::python_json::{Number, Object, PythonJson, Value};

enum Kind {
    Paint,
    Property,
}

pub(super) struct Shared {
    fields: &'static [&'static str],
    rows: Vec<Value>,
    order: std::vec::IntoIter<usize>,
}

impl Shared {
    pub(super) fn properties(node: &Value) -> Value {
        let mut flat = Object::new();
        if let Some(props) = node["componentProperties"].as_object() {
            for (key, prop) in props.iter() {
                if prop.is_object() {
                    flat.insert(key.clone(), prop["value"].clone());
                }
            }
        }
        Value::Object(flat)
    }

    pub(super) fn parse(packet: &Value) -> Option<(Option<Self>, Option<Self>)> {
        let mut remaining = 1024_usize * 1024;
        let mut paints = None;
        let mut properties = None;
        let count = packet.as_object()?.len();
        if packet.get("propertyForest").is_some() {
            properties = Some(Self::table(packet, Kind::Property, &mut remaining)?);
        }
        if properties.is_none() || packet.get("paintRows").is_some() {
            paints = Some(Self::table(packet, Kind::Paint, &mut remaining)?);
        }
        let tables = usize::from(paints.is_some()) + usize::from(properties.is_some());
        (count == 1 + 2 * tables).then_some((paints, properties))
    }

    fn table(packet: &Value, kind: Kind, remaining: &mut usize) -> Option<Self> {
        let (rows_key, order_key, fields): (&str, &str, &'static [&'static str]) = match kind {
            Kind::Paint => (
                "paintRows",
                "paintOrder",
                &["background", "backgroundColor", "fills", "strokes"],
            ),
            Kind::Property => ("propertyRows", "propertyOrder", &["componentProperties"]),
        };
        let templates = packet[rows_key].as_array()?;
        let slots = packet[order_key].as_array()?;
        if templates.len() >= slots.len() || slots.len() > 32000 {
            return None;
        }
        let mut rows = Vec::new();
        let mut costs = Vec::new();
        for template in templates {
            for (key, _) in template.as_object()?.iter() {
                if !fields.contains(&key.as_str()) {
                    return None;
                }
            }
            let row = match kind {
                Kind::Paint => Value::Object(super::paints::render(template)?),
                Kind::Property => Self::properties(template),
            };
            let input = PythonJson::render(template, false, true)?.len();
            let output = PythonJson::render(&row, false, true)?.len();
            costs.push(input.max(output));
            rows.push(row);
        }
        // All tables share one expansion budget, even for overlaps.
        let mut order = Vec::new();
        for slot in slots {
            let Value::Number(Number::Integer(text)) = slot else {
                return None;
            };
            let index = text.parse::<usize>().ok()?;
            *remaining = remaining.checked_sub(*costs.get(index)?)?;
            order.push(index);
        }
        Some(Self {
            fields,
            rows,
            order: order.into_iter(),
        })
    }

    pub(super) fn take(&mut self, node: &Value) -> Option<&Value> {
        if self.fields.iter().any(|field| node.get(field).is_some()) {
            return None;
        }
        self.rows.get(self.order.next()?)
    }

    pub(super) fn exhausted(&self) -> bool {
        self.order.len() == 0
    }
}

#[test]
fn property_tables_preserve_first_instances_and_independent_paint_order() {
    use super::summarize;
    use serde_json::json;
    let props = json!({"Size":{"value":"L"},"Visible":{"value":false},"empty":{},"ignored":1});
    let fills = json!([{"type":"IMAGE","imageRef":"asset"}]);
    let raw = json!({"sourcePaths":true,"includeMetrics":true,"documents":[
        {"id":"2-1","componentProperties":props,"fills":fills},
        {"id":"2:1","visible":false,"fills":fills},
        {"id":"3:1","componentProperties":props}
    ]});
    let packet = json!({"sourcePaths":true,"includeMetrics":true,"documents":{
        "propertyForest":{"roots":3,"shapes":[["id"],["id","visible"]],
            "preorder":[[0,0,"2-1"],[0,1,"2:1",false],[0,0,"3:1"]]},
        "propertyRows":[{"componentProperties":props},{}],"propertyOrder":[0,1,0],
        "paintRows":[{"fills":fills},{}],"paintOrder":[0,0,1]
    }});
    assert_eq!(
        summarize(&packet.to_string()).unwrap(),
        summarize(&raw.to_string()).unwrap()
    );
    let mut plain = packet["documents"].clone();
    plain.as_object_mut().unwrap().remove("paintRows");
    plain.as_object_mut().unwrap().remove("paintOrder");
    let mut expected = raw["documents"].clone();
    for row in expected.as_array_mut().unwrap() {
        row.as_object_mut().unwrap().remove("fills");
    }
    assert_eq!(
        summarize(&plain.to_string()).unwrap(),
        summarize(&expected.to_string()).unwrap()
    );
    for order in [
        json!([0, 1]),
        json!([0, 1, 0, 0]),
        json!([0, 2, 0]),
        json!([0, false, 0]),
    ] {
        let mut broken = plain.clone();
        broken["propertyOrder"] = order;
        assert!(summarize(&broken.to_string()).is_none());
    }
    let mut broken = plain.clone();
    broken["propertyRows"][0] = json!({"fills":[]});
    assert!(summarize(&broken.to_string()).is_none());
    plain["propertyForest"]["shapes"][1][1] = json!("componentProperties");
    assert!(summarize(&plain.to_string()).is_none());
    let mut expanded = packet;
    expanded["documents"]["propertyRows"][0] =
        json!({"componentProperties":{"x":{"value":"a".repeat(300000)}}});
    expanded["documents"]["paintRows"][0] = json!({"background":"a".repeat(300000)});
    assert!(summarize(&expanded.to_string()).is_none());
}
