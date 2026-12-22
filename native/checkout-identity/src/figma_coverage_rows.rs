//! owner: compact Figma coverage input; allowed imports: bundle coverage, ordered JSON;
//! forbidden imports: I/O and providers; callers/tests: bundle projection and fixtures below;
//! verification: section shape, first-wins assets, signed counts and fallback isolation.
use super::{index, string, HashSet, Number, Py, Value};

pub(super) fn project(kind: &str, data: &Value) -> Option<Vec<Value>> {
    let compact = match kind {
        "coverage-rows" => true,
        "coverage-batch" => false,
        _ => return coverage_section(kind, data, false),
    };
    let sections = data.as_object()?;
    if sections.is_empty() || sections.len() > 5 {
        return None;
    }
    let mut results = Vec::new();
    let mut remaining = 32000usize;
    for (key, payload) in sections.iter() {
        if compact {
            remaining = remaining.checked_sub(row_cost(key, payload)?)?;
        }
        let counts = coverage_section(key, payload, compact);
        // Single-section callers expect counts directly, not tagged results.
        if compact && sections.len() == 1 {
            return counts;
        }
        let result = counts.map(Value::Array).unwrap_or(Value::Null);
        results.push(Value::Array(vec![string(key), result]));
    }
    Some(results)
}

// A column costs its logical row count even when encoded as one JSON string.
// Malformed sections still decline independently in coverage_section.
fn row_cost(kind: &str, data: &Value) -> Option<usize> {
    let count = |v: &Value, width: usize| {
        v.as_str()
            .map_or_else(|| v.as_array().map_or(0, |a| a.len()), |s| s.len() / width)
    };
    match kind {
        "layout-coverage" | "implementation-coverage" => {
            if let Some([rows, extra]) = data.as_array().map(|a| a.as_slice()) {
                let width = if kind == "layout-coverage" { 6 } else { 1 };
                return count(rows, width).checked_add(count(extra, 1));
            }
            Some(0)
        }
        "asset-coverage" if data.is_object() => Some(count(&data["ids"], 1)),
        "component-coverage" if data.is_object() => Some(count(&data["usage"], 1)),
        "icon-coverage" => Some(count(data, 2)),
        _ => Some(count(data, 1)),
    }
}

// Positional rows borrow wire values directly without rebuilding a map or
// copying each node. Missing object fields index as null.
fn cells<'a, const N: usize>(
    row: &'a Value,
    compact: bool,
    fields: [&str; N],
) -> Option<[&'a Value; N]> {
    if compact {
        let values = row.as_array()?;
        return (values.len() == N).then(|| std::array::from_fn(|i| &values[i]));
    }
    row.as_object()?;
    Some(fields.map(|key| &row[key]))
}

// The compact stream retains three states per cell. Borrow representatives
// so both input forms use the same null and Python truthiness predicates.
fn state_rows<const N: usize>(
    text: &str,
) -> Option<impl Iterator<Item = [&'static Value; N]> + '_> {
    static STATES: [Value; 3] = [Value::Null, Value::Bool(false), Value::Bool(true)];
    if text.len() > 32000 * N
        || text.len() % N != 0
        || !text.bytes().all(|b| matches!(b, b'0'..=b'2'))
    {
        return None;
    }
    Some(
        text.as_bytes()
            .chunks_exact(N)
            .map(|row| std::array::from_fn(|i| &STATES[usize::from(row[i] - b'0')])),
    )
}

fn component_totals<'a>(
    instances: Option<i128>,
    usage: impl Iterator<Item = &'a Value>,
    variants: usize,
) -> Option<Vec<Value>> {
    // Replay floats and overflowing integers in original order under the bound Python profile.
    let total = match instances {
        Some(n) => Value::Number(Number::Integer(n.to_string())),
        None => crate::python_sum::PythonSum::sum(usage)?,
    };
    match &total {
        Value::Number(Number::Integer(n)) if !n.starts_with('-') => {}
        Value::Number(Number::Float(n)) if n.is_finite() && *n >= 0.0 => {}
        _ => return None,
    }
    Some(vec![total, index(variants)])
}

fn components(data: &Value, compact: bool) -> Option<Vec<Value>> {
    let mut instances = Some(0i128);
    let mut add = |value: &Value| match value {
        Value::Number(Number::Integer(n)) => {
            instances = instances.and_then(|sum| sum.checked_add(n.parse::<i128>().ok()?));
        }
        Value::Number(_) => instances = None,
        _ => {}
    };
    if compact && data.is_object() {
        let usage = data["usage"].as_array()?;
        let states = data["states"].as_str()?;
        if data.as_object()?.len() != 2 || usage.len() != states.len() {
            return None;
        }
        for value in usage {
            if !matches!(value, Value::Number(_) | Value::Null) {
                return None;
            }
            add(value);
        }
        let variants = state_rows::<1>(states)?.filter(|[v]| Py::truthy(v)).count();
        return component_totals(instances, usage.iter(), variants);
    }
    let rows = data.as_array()?;
    let mut variants = 0usize;
    for item in rows {
        let [value, properties] = cells(item, compact, ["usageCount", "variantProperties"])?;
        add(value);
        variants += usize::from(Py::truthy(properties));
    }
    let usage = rows.iter().filter_map(|item| {
        if compact {
            item.as_array()?.first()
        } else {
            item.get("usageCount")
        }
    });
    component_totals(instances, usage, variants)
}

fn coverage_section(kind: &str, data: &Value, compact: bool) -> Option<Vec<Value>> {
    Some(match kind {
        "component-coverage" => components(data, compact)?,
        "implementation-coverage" => {
            let [ids, excluded] = data.as_array()?.as_slice() else {
                return None;
            };
            let ids = ids.as_array()?;
            let rendered: HashSet<_> = ids.iter().filter_map(Value::as_str).collect();
            let omitted = if compact && excluded.as_str().is_some() {
                let bits = excluded.as_str()?;
                if ids.len().checked_add(bits.len())? > 32000
                    || !bits.bytes().all(|b| matches!(b, b'0' | b'1'))
                {
                    return None;
                }
                bits.bytes().filter(|b| *b == b'1').count()
            } else {
                excluded
                    .as_array()?
                    .iter()
                    .filter(|row| row.as_object().is_some())
                    .count()
            };
            vec![index(rendered.len()), index(omitted)]
        }
        "layout-coverage" => {
            let [nodes, warnings] = data.as_array()?.as_slice() else {
                return None;
            };
            let mut counts = [0usize; 8];
            let fields = [
                "renderedPaints",
                "opacity",
                "strokeWeight",
                "rotation",
                "absoluteRenderBounds",
                "constraints",
            ];
            let mut count_node = |row: [&Value; 6]| {
                counts[0] += usize::from(Py::truthy(row[0]));
                for i in 1..row.len() {
                    counts[i] += usize::from(!matches!(row[i], Value::Null));
                }
            };
            if compact && nodes.as_str().is_some() {
                state_rows(nodes.as_str()?)?.for_each(count_node);
            } else {
                for node in nodes.as_array()? {
                    count_node(cells(node, compact, fields)?);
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
            let mut counts = [0usize; 3];
            let mut count_icon = |[flag, name]: [&Value; 2]| {
                counts[0] += 1;
                if Py::truthy(flag) {
                    counts[1] += 1;
                    counts[2] += usize::from(Py::truthy(name));
                }
            };
            if compact && data.as_str().is_some() {
                state_rows(data.as_str()?)?.for_each(count_icon);
            } else {
                for row in data.as_array()? {
                    count_icon(cells(
                        row,
                        compact,
                        ["nameUnclear", "nearestComponentName"],
                    )?);
                }
            }
            counts.into_iter().map(index).collect()
        }
        "asset-coverage" => asset_coverage(data, compact)?,
        _ => return None,
    })
}

fn asset_coverage<'a>(data: &'a Value, compact: bool) -> Option<Vec<Value>> {
    let mut seen = HashSet::new();
    let mut counts = [0usize; 6];
    let mut count_asset = |id: &'a Value, [path, image, fallback, component]: [&Value; 4]| {
        let Some(id) = id.as_str() else {
            return;
        };
        if id.is_empty() || !seen.insert(id) {
            return;
        }
        let path = Py::truthy(path);
        let image = Py::truthy(image);
        let flags = [
            true,
            path,
            image,
            image && path,
            Py::truthy(fallback),
            Py::truthy(component),
        ];
        for (count, flag) in counts.iter_mut().zip(flags) {
            *count += usize::from(flag);
        }
    };
    if compact && data.is_object() {
        let ids = data["ids"].as_array()?;
        let text = data["states"].as_str()?;
        if data.as_object()?.len() != 2 || ids.len().checked_mul(4)? != text.len() {
            return None;
        }
        for (id, flags) in ids.iter().zip(state_rows(text)?) {
            count_asset(id, flags);
        }
    } else {
        let fields = [
            "id",
            "assetPath",
            "imageRefs",
            "renderFallbackIds",
            "nearestComponentName",
        ];
        for row in data.as_array()? {
            if !compact && !row.is_object() {
                continue;
            }
            let [id, path, image, fallback, component] = cells(row, compact, fields)?;
            count_asset(id, [path, image, fallback, component]);
        }
    }
    Some(counts.into_iter().map(index).collect())
}

#[cfg(test)]
mod tests {
    use super::super::compute;
    use serde_json::json;

    #[test]
    fn dense_inventory_keeps_usage_order_and_truthiness_across_sections() {
        let packed = json!(["coverage-rows", {
            "component-coverage": {"usage":[-1.5,3,null],"states":"012"},
            "icon-coverage": "122220",
            "implementation-coverage": [["a","a","",false],"1010"]
        }]);
        let rows = json!(["coverage-rows", {
            "component-coverage": [[-1.5,null],[3,[]],[true,{"a":1}]],
            "icon-coverage": [[[],true],[1,"name"],[1,null]],
            "implementation-coverage": [["a","a","",false],[{},null,{},1]]
        }]);
        assert_eq!(
            compute(&packed.to_string()).unwrap(),
            compute(&rows.to_string()).unwrap()
        );
        let max = json!(["coverage-rows", {"icon-coverage":"22".repeat(32000)}]);
        assert_eq!(
            compute(&max.to_string()).as_deref(),
            Some("[32000, 32000, 32000]")
        );
        for bad in [
            json!({"component-coverage":{"usage":[1],"states":"22"}}),
            json!({"component-coverage":{"usage":[true],"states":"2"}}),
            json!({"component-coverage":{"usage":[1],"states":"3"}}),
            json!({"icon-coverage":"22".repeat(32000), "implementation-coverage":[[],"0"]}),
            json!({"icon-coverage":"121"}),
            json!({"implementation-coverage":[["a"],"120"]}),
        ] {
            assert!(compute(&json!(["coverage-rows", bad]).to_string()).is_none());
        }
    }

    #[test]
    fn dense_coverage_matches_positional_rows_and_rejects_bad_columns() {
        let packed = json!(["coverage-rows", {
            "layout-coverage": ["111012222000", ["Variables not renderable standalone"]],
            "asset-coverage": {"ids": ["a","a",null,"b"], "states": "1200200000002222"}
        }]);
        let rows = json!(["coverage-rows", {
            "layout-coverage": [[[{},0,false,null,{},["x"]],[[1],1,1,null,null,null]], ["Variables not renderable standalone"]],
            "asset-coverage": [["a","",[1],null,null],["a","later",null,null,null],[null,null,null,null,null],["b",1,1,1,1]]
        }]);
        assert_eq!(
            compute(&packed.to_string()).unwrap(),
            compute(&rows.to_string()).unwrap()
        );
        for bad in [
            json!({"layout-coverage":["123000",[]]}),
            json!({"layout-coverage":["0".repeat(32001*6),[]]}),
            json!({"layout-coverage":["11",[]]}),
            json!({"asset-coverage":{"ids":["a","b"],"states":"2000"}}),
        ] {
            assert!(compute(&json!(["coverage-rows", bad]).to_string()).is_none());
        }
    }

    #[test]
    fn all_sections_preserve_counts_and_single_section_shape() {
        let data = json!(["coverage-rows", {
            "asset-coverage":[["a",null,[null],null,null],["a","ignored",null,null,null]],
            "component-coverage":[[-1.5,null],[3,[null]]],
            "icon-coverage":[[true,"Menu"]],
            "implementation-coverage":[["a","a",null],[{},null]],
            "layout-coverage":[[[null,0,false,null,{},[]]],["Variables not renderable standalone"]]
        }]);
        let result = compute(&data.to_string()).unwrap();
        let rows: Vec<(String, serde_json::Value)> = serde_json::from_str(&result).unwrap();
        let counts: std::collections::HashMap<_, _> = rows.into_iter().collect();
        assert_eq!(counts["asset-coverage"], json!([1, 0, 1, 0, 0, 0]));
        assert_eq!(counts["component-coverage"], json!([1.5, 1]));
        assert_eq!(counts["icon-coverage"], json!([1, 1, 1]));
        assert_eq!(counts["implementation-coverage"], json!([1, 1]));
        assert_eq!(counts["layout-coverage"], json!([0, 1, 1, 0, 1, 1, 1, 1]));
        let single = r#"["coverage-rows",{"component-coverage":[[4,[]],[-2,{}]]}]"#;
        assert_eq!(compute(single).as_deref(), Some("[2, 0]"));
    }

    #[test]
    fn malformed_columns_decline_only_the_affected_section() {
        let bad = r#"["coverage-rows",{"icon-coverage":[[true]]}]"#;
        assert!(compute(bad).is_none());
        let mixed = r#"["coverage-rows",{"icon-coverage":[[true]],"component-coverage":[[4,0]]}]"#;
        assert_eq!(
            compute(mixed).as_deref(),
            Some(r#"[["icon-coverage", null], ["component-coverage", [4, 0]]]"#)
        );
    }
}
