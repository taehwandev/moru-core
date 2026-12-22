//! owner: repeated Figma layout paint stacks; allowed imports: ordered JSON and sibling paint renderer;
//! forbidden imports: process, IO and providers; callers/tests: layout_nodes and offline forest fixtures;
//! verification: compare ordered snapshots and decline invalid references or excessive expansion.
use crate::python_json::{Number, PythonJson, Value};

const FIELDS: [&str; 4] = ["background", "backgroundColor", "fills", "strokes"];

pub(super) struct Shared {
    rows: Vec<Value>,
    order: std::vec::IntoIter<usize>,
}

impl Shared {
    pub(super) fn parse(packet: &Value) -> Option<Self> {
        let templates = packet["paintRows"].as_array()?;
        let slots = packet["paintOrder"].as_array()?;
        if packet.as_object()?.len() != 3 || templates.len() >= slots.len() || slots.len() > 32000 {
            return None;
        }
        let mut rows = Vec::new();
        let mut costs = Vec::new();
        for template in templates {
            for (key, _) in template.as_object()?.iter() {
                if !FIELDS.contains(&key.as_str()) {
                    return None;
                }
            }
            let row = Value::Object(super::paints::render(template)?);
            let input = PythonJson::render(template, false, true)?.len();
            let output = PythonJson::render(&row, false, true)?.len();
            costs.push(input.max(output));
            rows.push(row);
        }
        // Charge expanded bytes before cloning a repeated stack, even for overlaps.
        let mut remaining = 1024_usize * 1024;
        let mut order = Vec::new();
        for slot in slots {
            let Value::Number(Number::Integer(text)) = slot else {
                return None;
            };
            let index = text.parse::<usize>().ok()?;
            remaining = remaining.checked_sub(*costs.get(index)?)?;
            order.push(index);
        }
        Some(Self {
            rows,
            order: order.into_iter(),
        })
    }

    pub(super) fn take(&mut self, node: &Value) -> Option<&Value> {
        if FIELDS.iter().any(|field| node.get(field).is_some()) {
            return None;
        }
        self.rows.get(self.order.next()?)
    }

    pub(super) fn exhausted(&self) -> bool {
        self.order.len() == 0
    }
}
