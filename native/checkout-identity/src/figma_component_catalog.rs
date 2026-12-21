//! owner: component usage catalog; allowed imports: pure JSON, node IDs and
//! collections; forbidden imports: I/O and providers; callers/tests: FigmaProcess
//! and synthetic catalog fixtures; verification: ordering, overlap and filtering.
use super::target::Target;
use crate::python_json::{Number, Object, PythonJson, Value};
use std::{
    cmp::Reverse,
    collections::{BTreeMap, HashMap, HashSet},
};

#[derive(Default)]
struct Usage<'a> {
    count: usize,
    screens: Vec<&'a str>,
    instances: Vec<String>,
    variants: Object,
    name: String,
}

fn metadata(value: &Value) -> Option<HashMap<String, &Value>> {
    if !PythonJson::truthy(value) {
        return Some(HashMap::new());
    }
    value
        .as_object()?
        .iter()
        .filter(|(_, entry)| entry.is_object())
        .map(|(id, entry)| Some((Target::offline_id(id)?, entry)))
        .collect()
}

fn add_instance<'a>(entry: &mut Usage<'a>, screen: &'a str, details: Option<&Value>, id: String) {
    entry.count += 1;
    if !id.is_empty() {
        entry.instances.push(id);
    }
    if entry.screens.last().copied() != Some(screen) {
        entry.screens.push(screen);
    }
    let Some(node) = details else { return };
    if entry.variants.is_empty() {
        if let Some(props) = node["componentProperties"].as_object() {
            for (name, prop) in props.iter() {
                if prop["type"].as_str() == Some("VARIANT") {
                    entry.variants.insert(name.clone(), prop["value"].clone());
                }
            }
        }
    }
    if entry.name.is_empty() {
        entry.name = node.get("name").map(PythonJson::string).unwrap_or_default();
    }
}

fn catalog_row(
    id: String,
    entry: Usage<'_>,
    meta: &Value,
    sets: &HashMap<String, &Value>,
    remaining: usize,
) -> Option<Value> {
    let string = |value: &str| Value::String(value.to_owned());
    let mut row = Object::default();
    row.insert("componentId".into(), Value::String(id));
    row.insert(
        "name".into(),
        if PythonJson::truthy(&meta["name"]) {
            meta["name"].clone()
        } else {
            Value::String(entry.name)
        },
    );
    row.insert(
        "usageCount".into(),
        Value::Number(Number::Integer(entry.count.to_string())),
    );
    // Screen keys are shared by every instance in a document. Bound expansion
    // before copying the keys into the encoded rows.
    let screen_bytes: usize = entry.screens.iter().map(|screen| screen.len()).sum();
    if screen_bytes > remaining {
        return None;
    }
    row.insert(
        "usedInScreens".into(),
        Value::Array(entry.screens.into_iter().map(string).collect()),
    );
    row.insert(
        "instanceNodeIds".into(),
        Value::Array(entry.instances.into_iter().map(Value::String).collect()),
    );
    if let Some(raw_set) = meta["componentSetId"].as_str().filter(|id| !id.is_empty()) {
        let set_id = Target::offline_id(raw_set)?;
        row.insert("componentSetId".into(), Value::String(set_id.clone()));
        if let Some(set) = sets.get(&set_id) {
            if PythonJson::truthy(&set["name"]) {
                row.insert("componentSetName".into(), set["name"].clone());
            }
        }
    }
    if !entry.variants.is_empty() {
        row.insert("variantProperties".into(), Value::Object(entry.variants));
    }
    if PythonJson::truthy(&meta["description"]) {
        row.insert("description".into(), meta["description"].clone());
    }
    if let Value::Bool(remote) = meta["remote"] {
        row.insert("remote".into(), Value::Bool(remote));
    }
    Some(Value::Object(row))
}

fn instance_cell<'a>(
    row: &'a Value,
    named: bool,
    templates: &[Value],
    slots: &mut Vec<Option<usize>>,
) -> Option<(&'a Value, usize, Option<&'a str>)> {
    let [raw, Value::Number(Number::Integer(slot)), tail @ ..] = row.as_array()?.as_slice() else {
        return None;
    };
    let name = match (named, tail) {
        (false, []) => None,
        (true, [Value::String(name)]) => Some(name.as_str()),
        _ => return None,
    };
    let slot = slot.parse::<usize>().ok()?;
    if slot == slots.len() {
        let node = templates.get(slot)?;
        if node["type"].as_str() != Some("INSTANCE")
            || node.get("id").is_some()
            || node.get("children").is_some()
            || (named && node.get("name").is_some())
        {
            return None;
        }
        slots.push(None);
    }
    Some((raw, slot, name))
}

fn repeated_usage<'a>(
    input: &'a Value,
    included: Option<&HashSet<&str>>,
) -> Option<(BTreeMap<String, Usage<'a>>, Option<usize>)> {
    if input.get("documents").is_some() || input.get("screenRows").is_some() {
        return None;
    }
    let (screens, named) = match (
        input.get("instanceScreens"),
        input.get("namedInstanceScreens"),
    ) {
        (Some(rows), None) => (rows.as_object()?, false),
        (None, Some(rows)) => (rows.as_object()?, true),
        _ => return None,
    };
    let templates = input["instanceTemplates"].as_array()?;
    if templates.is_empty() || templates.len() > 32000 || screens.len() > 32000 {
        return None;
    }
    let mut seen = HashSet::new();
    let mut slots = Vec::new();
    let mut positions = BTreeMap::new();
    let mut groups = Vec::new();
    let mut observations = 0;
    let mut remaining = 32000_usize;
    for (screen, rows) in screens.iter() {
        let rows = rows.as_array()?;
        remaining = remaining.checked_sub(rows.len())?;
        observations += rows.len();
        for row in rows {
            if let Some(raw) = row.as_str() {
                let id = Target::offline_id(raw)?;
                if !id.is_empty() {
                    seen.insert(id);
                }
                continue;
            }
            remaining = remaining.checked_sub(if named { 3 } else { 2 })?;
            let (raw, slot, name) = instance_cell(row, named, templates, &mut slots)?;
            let position = slots.get_mut(slot)?;
            let id = Target::offline_id(&PythonJson::string(raw))?;
            if (!id.is_empty() && !seen.insert(id.clone()))
                || included.is_some_and(|ids| !ids.contains(id.as_str()))
            {
                continue;
            }
            // Only the first eligible occurrence can contribute a new name or
            // variant from this template. Never expand properties per instance.
            let details = if position.is_none() {
                let node = templates.get(slot)?;
                let component = node["componentId"].as_str().filter(|s| !s.is_empty())?;
                let index = positions
                    .entry(Target::offline_id(component)?)
                    .or_insert_with(|| {
                        groups.push(Usage::default());
                        groups.len() - 1
                    });
                *position = Some(*index);
                Some(node)
            } else {
                None
            };
            let entry = groups.get_mut((*position)?)?;
            add_instance(entry, screen, details, id);
            if let Some(name) = name.filter(|_| entry.name.is_empty()) {
                entry.name = name.to_owned();
            }
        }
    }
    if slots.len() != templates.len() {
        return None;
    }
    let usage = positions
        .into_iter()
        .map(|(key, index)| (key, std::mem::take(&mut groups[index])))
        .collect();
    Some((usage, Some(observations)))
}

fn collect_usage<'a>(
    input: &'a Value,
    included: Option<&HashSet<&str>>,
) -> Option<(BTreeMap<String, Usage<'a>>, Option<usize>)> {
    if input.get("instanceScreens").is_some()
        || input.get("instanceTemplates").is_some()
        || input.get("namedInstanceScreens").is_some()
    {
        return repeated_usage(input, included);
    }
    let (documents, flat) = match (input.get("documents"), input.get("screenRows")) {
        (Some(documents), None) => (documents.as_object()?, false),
        (None, Some(rows)) => (rows.as_object()?, true),
        _ => return None,
    };
    let mut usage = BTreeMap::new();
    let mut seen = HashSet::new();
    let mut observations = 0usize;
    for (screen, document) in documents.iter() {
        let mut pending = Vec::new();
        let rows = if flat {
            let rows = document.as_array()?;
            observations = observations.checked_add(rows.len())?;
            if observations > 32000 {
                return None;
            }
            rows.as_slice()
        } else {
            pending.push(document);
            &[]
        };
        let mut rows = rows.iter();
        while let Some(node) = pending.pop().or_else(|| rows.next()) {
            if flat {
                if let Some(raw) = node.as_str() {
                    let id = Target::offline_id(raw)?;
                    if !id.is_empty() {
                        seen.insert(id);
                    }
                    continue;
                }
                if node["type"].as_str() != Some("INSTANCE") || node.get("children").is_some() {
                    return None;
                }
            } else {
                if !node.is_object() {
                    continue;
                }
                match &node["children"] {
                    Value::Array(children) => pending.extend(children.iter().rev()),
                    // Python iterates characters or object keys, which cannot be nodes.
                    Value::String(_) | Value::Object(_) => {}
                    other if !PythonJson::truthy(other) => {}
                    _ => return None,
                }
            }
            let instance = node["type"].as_str() == Some("INSTANCE");
            if !instance && node.get("id").is_none() {
                continue;
            }
            let raw_id = node.get("id").map(PythonJson::string).unwrap_or_default();
            let id = Target::offline_id(&raw_id)?;
            if !id.is_empty() && !seen.insert(id.clone()) {
                continue;
            }
            if instance && included.is_none_or(|ids| ids.contains(id.as_str())) {
                if let Some(component) = node["componentId"].as_str().filter(|id| !id.is_empty()) {
                    let entry = usage.entry(Target::offline_id(component)?).or_default();
                    add_instance(entry, screen, Some(node), id);
                }
            }
        }
    }
    Some((usage, flat.then_some(observations)))
}

pub(super) fn summarize(text: &str) -> Option<serde_json::Value> {
    let input = PythonJson::parse(text)?;
    let index = &input["index"];
    if PythonJson::truthy(index) {
        index.as_object()?;
    }
    let components = metadata(&index["components"])?;
    let sets = metadata(&index["componentSets"])?;
    let included = match &input["included"] {
        Value::Null => None,
        value => Some(
            value
                .as_array()?
                .iter()
                .map(Value::as_str)
                .collect::<Option<HashSet<_>>>()?,
        ),
    };
    let (usage, observations) = collect_usage(&input, included.as_ref())?;
    let mut entries: Vec<_> = usage.into_iter().collect();
    entries.sort_by_key(|(_, entry)| Reverse(entry.count));
    let mut remaining: usize = 1024 * 1024;
    let mut rows = Vec::new();
    let mut labels = matches!(input.get("includeLabels"), Some(Value::Bool(true))).then(Vec::new);
    for (id, entry) in entries {
        let meta = components.get(&id).copied().unwrap_or(&Value::Null);
        let row = catalog_row(id, entry, meta, &sets, remaining)?;
        let encoded = PythonJson::render(&row, false, false)?;
        remaining = remaining.checked_sub(encoded.len() + 1)?;
        rows.push(encoded);
        if let Some(names) = &mut labels {
            let label = ["componentSetName", "name"]
                .into_iter()
                .filter_map(|key| row.get(key))
                .find(|v| PythonJson::truthy(v));
            if let Some(text) = label.map_or(Some(""), Value::as_str) {
                names.push(text.to_owned());
            } else {
                labels = None;
            }
        }
    }
    let mut receipt = serde_json::json!({"rows_json": format!("[{}]", rows.join(","))});
    if let Some(count) = observations {
        receipt["observations"] = count.into();
    }
    if let Some(names) = labels {
        let encoded = serde_json::to_string(&names).ok()?;
        if encoded.len() <= remaining {
            receipt["labels_json"] = encoded.into();
        }
    }
    Some(receipt)
}

#[cfg(test)]
mod tests {
    use super::summarize;
    use serde_json::{json, Value};

    #[test]
    fn component_catalog_deduplicates_and_orders_visible_usage() {
        let instance = json!({"type":"INSTANCE","id":"3-1","componentId":"9-1","name":"Button",
            "componentProperties":{"State":{"type":"VARIANT","value":"On"},"Label":{"type":"TEXT","value":"A"}}});
        let input = json!({
            "documents": {
                "first":{"children":[instance, {"type":"INSTANCE","id":"3:2","componentId":"8:1","name":"Icon"}]},
                "second":{"children":[{"type":"INSTANCE","id":"3:1","componentId":"9:1"},
                    {"type":"INSTANCE","id":"3:3","componentId":"9:1"},
                    {"type":"INSTANCE","id":"hidden","componentId":"7:1"}]}
            },
            "index":{"components":{"9-1":{"name":"Primary","componentSetId":"4-2","remote":false}},
                     "componentSets":{"4:2":{"name":"Buttons"}}},
            "included":["3:1","3:2","3:3"]
        });
        let result = summarize(&input.to_string()).unwrap();
        assert!(result.get("labels_json").is_none());
        let mut labeled = input.clone();
        labeled["includeLabels"] = json!(true);
        let combined = summarize(&labeled.to_string()).unwrap();
        assert_eq!(combined["rows_json"], result["rows_json"]);
        assert_eq!(combined["labels_json"], r#"["Buttons","Icon"]"#);
        let rows: Value = serde_json::from_str(result["rows_json"].as_str().unwrap()).unwrap();
        assert_eq!(
            rows,
            json!([
                {"componentId":"9:1","name":"Primary","usageCount":2,"usedInScreens":["first","second"],
                 "instanceNodeIds":["3:1","3:3"],"componentSetId":"4:2","componentSetName":"Buttons",
                 "variantProperties":{"State":"On"},"remote":false},
                {"componentId":"8:1","name":"Icon","usageCount":1,"usedInScreens":["first"],"instanceNodeIds":["3:2"]}
            ])
        );
    }

    #[test]
    fn flat_screens_share_preorder_deduplication_filters_and_labels() {
        let instance = json!({"type":"INSTANCE","id":"3-1","componentId":"9-1","name":"Card",
            "componentProperties":{"Size":{"type":"VARIANT","value":"S"}}});
        let second = json!({"type":"INSTANCE","id":"3:2","componentId":"9:1"});
        let shadow = json!({"type":"INSTANCE","id":"1:8","componentId":"8:1"});
        let anonymous = json!({"type":"INSTANCE","componentId":"9:1"});
        let mut legacy = json!({"documents":{
            "first":{"id":"1-8","children":[instance, anonymous]},
            "second":{"children":[shadow,instance,second,anonymous]}},
            "includeLabels":true,"index":{"components":{"9-1":{"name":"Primary"}}}});
        let mut flat = json!({"screenRows":{
            "first":["1-8",instance,anonymous],"second":[shadow,instance,second,anonymous]},
            "includeLabels":true,"index":legacy["index"]});
        for filter in [json!(null), json!(["1:8", "3:2"]), json!([])] {
            legacy["included"] = filter.clone();
            flat["included"] = filter;
            let mut expected = summarize(&legacy.to_string()).unwrap();
            expected["observations"] = json!(7);
            assert_eq!(summarize(&flat.to_string()), Some(expected));
        }
    }

    #[test]
    fn shared_instances_preserve_first_eligible_details_and_screen_order() {
        let a = json!({"type":"INSTANCE","componentId":"9-1","name":"A"});
        let b = json!({"type":"INSTANCE","componentId":"9:1","name":"B",
            "componentProperties":{"Mode":{"type":"VARIANT","value":"On"}}});
        let mut shared = json!({"instanceTemplates":[a,b],"includeLabels":true,
            "instanceScreens":{"Z":["3-1",["3:1",0],["3-2",1]],"A":[["",0],["3:3",0],["3-4",1]]}});
        let mut flat = json!({"includeLabels":true,"screenRows":{"Z":["3-1",a,b],"A":[a,a,b]}});
        flat["screenRows"]["Z"][1]["id"] = json!("3:1");
        flat["screenRows"]["Z"][2]["id"] = json!("3-2");
        flat["screenRows"]["A"][1]["id"] = json!("3:3");
        flat["screenRows"]["A"][2]["id"] = json!("3-4");
        for filter in [json!(null), json!([]), json!(["3:1", "3:3", "3:4"])] {
            shared["included"] = filter.clone();
            flat["included"] = filter;
            assert_eq!(
                summarize(&shared.to_string()).unwrap(),
                summarize(&flat.to_string()).unwrap()
            );
        }
    }

    #[test]
    fn renamed_instances_keep_first_eligible_name_independent_of_variants() {
        let template = json!({"type":"INSTANCE","componentId":"9:1",
            "componentProperties":{"Mode":{"type":"VARIANT","value":"On"}}});
        let mut input = json!({"instanceTemplates":[template],"includeLabels":true,
            "included":["1:1","1:2","1:4","1:5"],"namedInstanceScreens":{
            "Z":["1:1",["1-1",0,"duplicate"],["1:2",0,""]],
            "A":[["1:3",0,"hidden"],["1:4",0,"카드"],["1:5",0,"later"]]}});
        let result = summarize(&input.to_string()).unwrap();
        let rows: Value = serde_json::from_str(result["rows_json"].as_str().unwrap()).unwrap();
        assert_eq!(result["observations"], 6);
        assert_eq!(rows[0]["name"], "카드");
        assert_eq!(rows[0]["variantProperties"]["Mode"], "On");
        assert_eq!(rows[0]["instanceNodeIds"], json!(["1:2", "1:4", "1:5"]));
        assert_eq!(rows[0]["usedInScreens"], json!(["Z", "A"]));
        for cell in [
            json!(["1:2", 0]),
            json!(["1:2", 0, null]),
            json!(["1:2", 1, "x"]),
        ] {
            input["namedInstanceScreens"]["Z"][2] = cell;
            assert!(summarize(&input.to_string()).is_none());
        }
        input["namedInstanceScreens"]["Z"][2] = json!(["1:2", 0, "ok"]);
        input["instanceTemplates"][0]["name"] = json!("conflict");
        assert!(summarize(&input.to_string()).is_none());
    }

    #[test]
    fn invalid_slots_or_conflicting_sources_decline_the_entire_catalog() {
        let template = json!({"type":"INSTANCE","componentId":"9:1"});
        let mut packet = json!({"instanceTemplates":[template]});
        for rows in [
            json!([]),
            json!([["a", 0], ["a", 1]]),
            json!([["", true]]),
            json!([["", 0, 0]]),
        ] {
            packet["instanceScreens"] = json!({"s":rows});
            assert!(summarize(&packet.to_string()).is_none());
        }
        packet["instanceScreens"] = json!({"s":[["a",0]]});
        packet["documents"] = json!({});
        assert!(summarize(&packet.to_string()).is_none());
    }

    #[test]
    fn mixed_tree_and_row_inputs_cannot_hide_nodes() {
        for packet in [
            json!({"documents":{},"screenRows":{}}),
            json!({"screenRows":{"s":[null]}}),
            json!({"screenRows":{"s":[{"id":"a"}]}}),
            json!({"screenRows":{"s":[{"type":"INSTANCE","children":[]}]}}),
            json!({"screenRows":{"s":vec!["a";32001]}}),
        ] {
            assert!(summarize(&packet.to_string()).is_none());
        }
    }

    #[test]
    fn catalog_skips_non_node_iterables_but_defers_invalid_scalars() {
        let mut input = json!({"documents":{"screen":{"type":"INSTANCE","id":"1:2",
            "componentId":"3:4","children":[]}},"index":null,"included":null});
        let expected = summarize(&input.to_string()).unwrap();
        for children in [
            json!("abc"),
            json!({"key":{"type":"INSTANCE","componentId":"9:1"}}),
            json!(0),
        ] {
            input["documents"]["screen"]["children"] = children;
            assert_eq!(summarize(&input.to_string()), Some(expected.clone()));
        }
        for children in [json!(1), json!(true)] {
            input["documents"]["screen"]["children"] = children;
            assert!(summarize(&input.to_string()).is_none());
        }
    }

    #[test]
    fn component_catalog_preserves_unicode_digits_and_handles_empty_filter() {
        let mut input = json!({"documents":{"screen":{"id":"١-٢","type":"INSTANCE","componentId":"3:4"}},
                               "index":null,"included":null});
        let result = summarize(&input.to_string()).unwrap();
        let rows: serde_json::Value =
            serde_json::from_str(result["rows_json"].as_str().unwrap()).unwrap();
        assert_eq!(rows[0]["instanceNodeIds"][0], "١:٢");
        input["documents"]["screen"]["id"] = json!("1:2");
        input["included"] = json!([]);
        assert_eq!(
            summarize(&input.to_string()),
            Some(json!({"rows_json":"[]"}))
        );
    }
}
