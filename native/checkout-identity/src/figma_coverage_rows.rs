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
    for (key, payload) in sections.iter() {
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

fn coverage_section(kind: &str, data: &Value, compact: bool) -> Option<Vec<Value>> {
    Some(match kind {
        "component-coverage" => {
            let mut instances = Some(0i128);
            let mut variants = 0usize;
            for item in data.as_array()? {
                let [usage, properties] =
                    cells(item, compact, ["usageCount", "variantProperties"])?;
                match usage {
                    Value::Number(Number::Integer(n)) => {
                        instances =
                            instances.and_then(|sum| sum.checked_add(n.parse::<i128>().ok()?));
                    }
                    Value::Number(_) => instances = None,
                    _ => {}
                }
                variants += usize::from(Py::truthy(properties));
            }
            // Replay mixed floats and overflowing integers with the bound Python sum profile.
            let total = match instances {
                Some(n) => Value::Number(Number::Integer(n.to_string())),
                None => {
                    crate::python_sum::PythonSum::sum(data.as_array()?.iter().filter_map(|item| {
                        if compact {
                            item.as_array()?.first()
                        } else {
                            item.get("usageCount")
                        }
                    }))?
                }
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
            let rows = data.as_array()?;
            let mut unclear = 0;
            let mut named = 0;
            for row in rows {
                let [flag, name] = cells(row, compact, ["nameUnclear", "nearestComponentName"])?;
                if Py::truthy(flag) {
                    unclear += 1;
                    named += usize::from(Py::truthy(name));
                }
            }
            vec![index(rows.len()), index(unclear), index(named)]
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
        assert_eq!(compute(single).as_deref(), Some("[2,0]"));
    }

    #[test]
    fn malformed_columns_decline_only_the_affected_section() {
        let bad = r#"["coverage-rows",{"icon-coverage":[[true]]}]"#;
        assert!(compute(bad).is_none());
        let mixed = r#"["coverage-rows",{"icon-coverage":[[true]],"component-coverage":[[4,0]]}]"#;
        assert_eq!(
            compute(mixed).as_deref(),
            Some(r#"[["icon-coverage",null],["component-coverage",[4,0]]]"#)
        );
    }
}
