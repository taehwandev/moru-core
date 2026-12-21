//! Shared Figma paint projection for rendered nodes, paint and effect candidates.
use super::number::round_number;
use crate::python_json::{Number, Object, PythonJson, Value};

fn rounded(value: &Value) -> Option<Value> {
    match value {
        Value::Number(number) => Some(Value::Number(round_number(number)?)),
        _ => Some(Value::Null),
    }
}

fn channel(value: &Value, default: f64) -> Option<f64> {
    match value {
        Value::Number(number) => number.as_float().filter(|n| n.is_finite()),
        Value::Bool(value) => Some(u8::from(*value) as f64),
        Value::String(text) => {
            let number = crate::python_float::PythonFloat::parse(text).unwrap_or(default);
            number.is_finite().then_some(number)
        }
        _ => Some(default),
    }
}

fn byte(value: f64) -> Option<u8> {
    let scaled = value * 255.0;
    scaled
        .is_finite()
        .then(|| scaled.round_ties_even().clamp(0.0, 255.0) as u8)
}

fn hex(color: &Value, opacity: f64) -> Option<Option<String>> {
    let (Some(r), Some(g), Some(b)) = (color.get("r"), color.get("g"), color.get("b")) else {
        return Some(None);
    };
    let mut text = format!(
        "#{:02X}{:02X}{:02X}",
        byte(channel(r, 0.0)?)?,
        byte(channel(g, 0.0)?)?,
        byte(channel(b, 0.0)?)?
    );
    let alpha = opacity * channel(&color["a"], 1.0)?;
    if alpha < 0.995 {
        text.push_str(&format!("{:02X}", byte(alpha)?));
    }
    Some(Some(text))
}

fn coordinate(handle: &Value, axis: &str) -> Option<f64> {
    let Value::Number(number) = &handle[axis] else {
        return None;
    };
    number.as_float()
}

fn gradient(paint: &Value, kind: &str) -> Option<Value> {
    let alpha = channel(&paint["opacity"], 1.0)?;
    let mut stops = Vec::new();
    for stop in Paint::items(&paint["gradientStops"])?
        .iter()
        .filter(|v| v.is_object())
    {
        let mut row = Object::new();
        row.insert("position".into(), rounded(&stop["position"])?);
        row.insert(
            "hex".into(),
            hex(&stop["color"], alpha)?
                .map(Value::String)
                .unwrap_or(Value::Null),
        );
        stops.push(Value::Object(row));
    }
    let mut handles = Vec::new();
    for handle in Paint::items(&paint["gradientHandlePositions"])?
        .iter()
        .filter(|v| v.is_object())
    {
        let mut row = Object::new();
        for axis in ["x", "y"] {
            row.insert(axis.into(), rounded(&handle[axis])?);
        }
        handles.push(Value::Object(row));
    }
    let mut result = Object::new();
    result.insert("type".into(), Value::String(kind.into()));
    result.insert("stops".into(), Value::Array(stops));
    let mut angle = None;
    if kind == "GRADIENT_LINEAR" && handles.len() >= 2 {
        let [x, y, u, v] = [
            coordinate(&handles[0], "x"),
            coordinate(&handles[0], "y"),
            coordinate(&handles[1], "x"),
            coordinate(&handles[1], "y"),
        ];
        if let (Some(x), Some(y), Some(u), Some(v)) = (x, y, u, v) {
            let (dx, dy) = (u - x, v - y);
            if dx.abs() >= 1e-6 || dy.abs() >= 1e-6 {
                angle = Some(round_number(&Number::Float(
                    (dx.atan2(-dy).to_degrees() + 360.0) % 360.0,
                ))?);
            }
        } else if handles[..2].iter().all(|h| {
            ["x", "y"]
                .iter()
                .all(|k| matches!(&h[*k], Value::Number(_)))
        }) {
            return None;
        }
    }
    result.insert("handlePositions".into(), Value::Array(handles));
    if let Some(angle) = angle {
        result.insert("angleDegrees".into(), Value::Number(angle));
    }
    Some(Value::Object(result))
}

pub(super) struct Paint;

impl Paint {
    pub(super) const SOURCE_LIMIT: usize = 8;

    /// Keep the first distinct source labels in global encounter order. Once
    /// eight names occur on one template, every paint on it has eight distinct
    /// labels and every effect has at least five nonblank names. Later uses
    /// only change counts. No paint tree is cloned for a renamed occurrence.
    pub(super) fn candidate_sources(
        nodes: &[Value],
    ) -> Option<impl Iterator<Item = (&Value, usize, String)>> {
        let mut ordinary = nodes;
        let mut samples: Vec<(&Value, usize, Option<&str>)> = Vec::new();
        if let [Value::String(tag), Value::Array(templates), Value::Array(order), Value::Array(names)] =
            nodes
        {
            if tag != "paint-sources"
                || names.len() != order.len()
                || order.len() * 2 + 5 > 32000
                || templates.len() >= order.len()
                || templates
                    .iter()
                    .any(|t| !t.is_object() || t.get("name").is_some())
            {
                return None;
            }
            ordinary = &[];
            let mut groups: Vec<(usize, Vec<&str>)> = Vec::new();
            for (slot, name) in order.iter().zip(names) {
                let Value::Number(Number::Integer(text)) = slot else {
                    return None;
                };
                let i = text.parse::<usize>().ok()?;
                let template = templates.get(i)?;
                let name = name.as_str()?;
                if i == groups.len() {
                    groups.push((samples.len(), Vec::new()));
                }
                let (first, labels) = groups.get_mut(i)?;
                if labels.len() < Self::SOURCE_LIMIT && !labels.contains(&name) {
                    labels.push(name);
                    samples.push((template, 1, Some(name)));
                } else {
                    samples[*first].1 += 1;
                }
            }
            if groups.len() != templates.len() {
                return None;
            }
        }
        Some(
            Self::observations(ordinary)?
                .map(|(row, count)| (row, count, None))
                .chain(samples)
                .map(|(node, weight, label)| {
                    let name = label.map(str::to_owned).unwrap_or_else(|| {
                        node.get("name").map(PythonJson::string).unwrap_or_default()
                    });
                    (node, weight, name)
                }),
        )
    }

    /// Identical nodes contribute new counts but no new sources or bindings.
    /// First-use order is the tie breaker for every candidate distribution.
    pub(super) fn observations(nodes: &[Value]) -> Option<impl Iterator<Item = (&Value, usize)>> {
        let mut weights = Vec::<usize>::new();
        let rows = if let [Value::String(tag), Value::Array(templates), Value::Array(order)] = nodes
        {
            if tag != "paint-templates" || order.len() > 32000 || templates.len() >= order.len() {
                return None;
            }
            for slot in order {
                let Value::Number(Number::Integer(text)) = slot else {
                    return None;
                };
                let index = text.parse::<usize>().ok()?;
                if index == weights.len() && index < templates.len() {
                    weights.push(0);
                }
                *weights.get_mut(index)? += 1;
            }
            if weights.len() != templates.len() || templates.iter().any(|node| !node.is_object()) {
                return None;
            }
            templates.as_slice()
        } else {
            nodes
        };
        Some(
            rows.iter()
                .enumerate()
                .map(move |(i, node)| (node, weights.get(i).copied().unwrap_or(1))),
        )
    }

    pub(super) fn items(value: &Value) -> Option<&[Value]> {
        if !PythonJson::truthy(value) {
            return Some(&[]);
        }
        match value {
            Value::Array(items) => Some(items),
            // Python iterates mapping keys and string characters, then skips them.
            Value::Object(_) | Value::String(_) => Some(&[]),
            _ => None,
        }
    }

    /// Python `round_number` over a JSON value: numbers round, anything else is `None`.
    pub(super) fn rounded(value: &Value) -> Option<Value> {
        rounded(value)
    }

    pub(super) fn solid(color: &Value, opacity: &Value) -> Option<Option<String>> {
        hex(color, channel(opacity, 1.0)?)
    }

    pub(super) fn gradient(paint: &Value) -> Option<Option<Value>> {
        if !paint.is_object() || matches!(&paint["visible"], Value::Bool(false)) {
            return Some(None);
        }
        match &paint["type"] {
            Value::String(kind)
                if matches!(
                    kind.as_str(),
                    "GRADIENT_LINEAR" | "GRADIENT_RADIAL" | "GRADIENT_ANGULAR" | "GRADIENT_DIAMOND"
                ) =>
            {
                Some(Some(gradient(paint, kind)?))
            }
            Value::Object(_) | Value::Array(_) => None,
            _ => Some(None),
        }
    }
}

#[test]
fn renamed_sources_match_expanded_color_gradient_and_effect_distributions() {
    use super::{color_candidates, effect_candidates, gradient_candidates};
    use serde_json::json;
    let templates: Vec<_> = ["v1", "v2"]
        .into_iter()
        .map(|id| {
            json!({
                "fills":[{"type":"SOLID","color":{"r":1,"g":0,"b":0}},{"type":"GRADIENT_RADIAL"}],
                "boundVariables":{"fills":[id]}, "effects":[{"type":"LAYER_BLUR","radius":3}]
            })
        })
        .collect();
    let order: Vec<usize> = (0..40).map(|n| n % 2).collect();
    let names: Vec<_> = (0..40)
        .map(|n| {
            if n < 3 {
                String::new()
            } else {
                format!("N{n}")
            }
        })
        .collect();
    let direct: Vec<_> = order
        .iter()
        .zip(&names)
        .map(|(&i, name)| {
            let mut node = templates[i].clone();
            node["name"] = json!(name);
            Value::from(node)
        })
        .collect();
    let batch = Value::from(json!(["paint-sources", templates, order, names]));
    let nodes = batch.as_array().unwrap();
    let labels = Value::Object(Object::new());
    let render = |input: &[Value]| {
        let colors = color_candidates::summarize(input, &labels).unwrap();
        let gradients = gradient_candidates::summarize(input).unwrap();
        let effects = effect_candidates::summarize(input).unwrap();
        [colors, gradients, effects]
            .map(|rows| PythonJson::render(&Value::Array(rows), false, false).unwrap())
    };
    assert_eq!(render(nodes), render(&direct));
    assert_eq!(Paint::candidate_sources(nodes).unwrap().count(), 16);
    for bad in [
        json!(["paint-sources", [{}], [0, 0], ["a"]]),
        json!(["paint-sources", [{}, {}], [1, 0, 1], ["a", "b", "c"]]),
        json!(["paint-sources", [{}], [0, 0], ["a", false]]),
        json!(["paint-sources",[{"name":"stale"}],[0,0],["a","b"]]),
    ] {
        assert!(Paint::candidate_sources(Value::from(bad).as_array().unwrap()).is_none());
    }
}

#[test]
fn paint_iteration_skips_strings_and_mapping_keys_but_not_truthy_scalars() {
    use serde_json::json;
    for raw in [json!("x"), json!({"nested":{}}), json!(false), json!(0)] {
        assert!(Paint::items(&Value::from(raw)).unwrap().is_empty());
    }
    for raw in [json!(true), json!(1)] {
        assert!(Paint::items(&Value::from(raw)).is_none());
    }
    let mixed = Value::from(json!([false,{"type":"SOLID"}]));
    assert_eq!(Paint::items(&mixed).unwrap().len(), 2);
}
