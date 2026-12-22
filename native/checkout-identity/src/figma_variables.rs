//! owner: offline Figma variable collections and alias resolution;
//! allowed imports: sibling paint projection, ordered Python JSON and std collections; forbidden: I/O and providers;
//! callers/tests: guarded Figma variables probe and variable extraction fixtures.
use crate::python_json::{Number, Object, PythonJson, Value};
use std::collections::HashMap;

fn object<const N: usize>(pairs: [(&str, Value); N]) -> Value {
    let mut out = Object::new();
    for (k, v) in pairs {
        out.insert(k.into(), v);
    }
    Value::Object(out)
}
fn field(row: &Value, k: &str) -> Value {
    row.get(k)
        .cloned()
        .unwrap_or_else(|| Value::String(String::new()))
}
fn values<'a>(row: &'a Value, k: &str) -> impl Iterator<Item = &'a Value> {
    row.get(k)
        .and_then(Value::as_object)
        .into_iter()
        .flat_map(|o| o.iter().map(|(_, v)| v))
}
fn hex(raw: &Value) -> Option<Value> {
    Some(
        super::paint::Paint::solid(raw, &Value::Null)?
            .map(Value::String)
            .unwrap_or(Value::Null),
    )
}
fn collection(row: &Value) -> Option<Value> {
    row.as_object()?;
    let mut modes = Vec::new();
    if let Some(raw) = row.get("modes") {
        let items = match raw {
            Value::Array(items) => items.as_slice(),
            // Iterating either yields strings, which the reference skips.
            Value::Object(_) | Value::String(_) => &[],
            _ => return None,
        };
        for m in items.iter().filter(|m| m.is_object()) {
            modes.push(object([
                ("modeId", field(m, "modeId")),
                ("name", field(m, "name")),
            ]));
        }
    }
    Some(object([
        ("id", field(row, "id")),
        ("name", field(row, "name")),
        ("modes", Value::Array(modes)),
        ("defaultModeId", field(row, "defaultModeId")),
    ]))
}
fn variable(row: &Value) -> Option<Value> {
    row.as_object()?;
    let mut modes = Object::new();
    if let Some(raw) = row.get("valuesByMode") {
        for (mode, v) in raw.as_object()?.iter() {
            let projected = if v["type"].as_str() == Some("VARIABLE_ALIAS") {
                let id = field(v, "id");
                object([("alias", id.clone()), ("aliasId", id)])
            } else if v.is_object() && row["resolvedType"].as_str() == Some("COLOR") {
                object([("hex", hex(v)?), ("raw", v.clone())])
            } else {
                if v.get("aliasId").is_some_and(PythonJson::truthy) {
                    return None;
                }
                v.clone()
            };
            modes.insert(mode.clone(), projected);
        }
    }
    Some(object([
        ("id", field(row, "id")),
        ("name", field(row, "name")),
        ("resolvedType", field(row, "resolvedType")),
        ("collectionId", field(row, "variableCollectionId")),
        ("valuesByMode", Value::Object(modes)),
    ]))
}
struct Lookup<'a> {
    variables: HashMap<String, (usize, &'a Value)>,
    resolved: HashMap<(usize, &'a str), (usize, &'a Value)>,
    unresolved: HashMap<(usize, &'a str), usize>,
    collections: HashMap<String, String>,
    defaults: HashMap<String, String>,
    hops: usize,
}
impl<'a> Lookup<'a> {
    fn new(vars: &'a [Value], collections: &[Value]) -> Self {
        let mut lookup = Self {
            variables: HashMap::new(),
            resolved: HashMap::new(),
            unresolved: HashMap::new(),
            collections: HashMap::new(),
            defaults: HashMap::new(),
            hops: 65536,
        };
        for c in collections {
            let id = PythonJson::string(&c["id"]);
            lookup
                .collections
                .insert(id.clone(), PythonJson::string(&c["name"]));
            if PythonJson::truthy(&c["id"]) {
                lookup
                    .defaults
                    .insert(id, PythonJson::string(&c["defaultModeId"]));
            }
        }
        for (index, v) in vars.iter().enumerate() {
            if PythonJson::truthy(&v["id"]) {
                lookup
                    .variables
                    .insert(PythonJson::string(&v["id"]), (index, v));
            }
        }
        lookup
    }
    fn name(&self, id: &str) -> String {
        let Some((_, v)) = self.variables.get(id) else {
            return id.into();
        };
        let collection = self
            .collections
            .get(&PythonJson::string(&v["collectionId"]))
            .map(String::as_str)
            .unwrap_or("");
        let name = PythonJson::string(&v["name"]);
        let display = [collection, &name]
            .into_iter()
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>()
            .join("/");
        if display.is_empty() {
            id.into()
        } else {
            display
        }
    }
    fn record_unresolved(&mut self, path: &[usize], mode: &'a str, mut distance: usize) {
        for &index in path.iter().rev() {
            distance += 1;
            self.unresolved.insert((index, mode), distance);
        }
    }

    fn terminal(&mut self, mut id: String, mode: &'a str) -> Option<Option<&'a Value>> {
        let mut seen = HashMap::new();
        let mut path = Vec::new();
        let (mut distance, target) = loop {
            self.hops = self.hops.checked_sub(1)?;
            let Some((index, v)) = self.variables.get(&id).copied() else {
                // A missing ID consumes the last lookup, unlike a repeated cycle node.
                if path.len() >= 512 {
                    return None;
                }
                self.record_unresolved(&path, mode, 1);
                return Some(None);
            };
            if let Some(start) = seen.insert(index, path.len()) {
                // Every entry into this cycle visits exactly one full rotation.
                // Only its incoming prefix adds depth. Never cache a declined walk.
                let period = path.len() - start;
                for &member in &path[start..] {
                    self.unresolved.insert((member, mode), period);
                }
                self.record_unresolved(&path[..start], mode, period);
                return Some(None);
            }
            if path.len() == 512 {
                return None;
            }
            if let Some(&distance) = self.unresolved.get(&(index, mode)) {
                if path.len() + distance > 512 {
                    return None;
                }
                self.record_unresolved(&path, mode, distance);
                return Some(None);
            }
            if let Some(&(distance, target)) = self.resolved.get(&(index, mode)) {
                // A cached suffix still counts against the per-chain depth limit.
                if path.len() + distance > 512 {
                    return None;
                }
                break (distance, target);
            }
            path.push(index);
            let modes = v["valuesByMode"].as_object()?;
            let default = self.defaults.get(&PythonJson::string(&v["collectionId"]));
            let chosen = modes
                .get(mode)
                .filter(|v| !matches!(v, Value::Null))
                .or_else(|| {
                    modes
                        .get(default.filter(|k| !k.is_empty())?)
                        .filter(|v| !matches!(v, Value::Null))
                })
                .or_else(|| modes.iter().next().map(|(_, value)| value));
            let Some(value) = chosen else {
                self.record_unresolved(&path, mode, 0);
                return Some(None);
            };
            if !PythonJson::truthy(&value["aliasId"]) {
                break (0, value);
            }
            id = PythonJson::string(&value["aliasId"]);
        };
        // Only complete acyclic paths are reusable. Each inserted entry consumed
        // a hop and borrows its mode and value from this document.
        for index in path.into_iter().rev() {
            distance += 1;
            self.resolved.insert((index, mode), (distance, target));
        }
        Some(Some(target))
    }
}

fn project_rows(
    rows: Vec<Value>,
    keys: &[&str],
    extract: fn(&Value) -> Option<Value>,
) -> Option<Vec<Value>> {
    let mut result = Vec::with_capacity(rows.len());
    for row in rows {
        let Value::Array(cells) = row else {
            return None;
        };
        if cells.len() != keys.len() {
            return None;
        }
        let mut fields = Object::new();
        for (key, cell) in keys.iter().zip(cells) {
            fields.insert((*key).into(), cell);
        }
        result.push(extract(&Value::Object(fields))?);
    }
    Some(result)
}

fn variable_slots(rows: Vec<Value>, collections: usize) -> Option<Vec<Value>> {
    let parts: [Value; 2] = rows.try_into().ok()?;
    let [Value::Array(templates), Value::Array(refs)] = parts else {
        return None;
    };
    if templates.is_empty() || templates.len() >= refs.len() || refs.len() + collections > 32000 {
        return None;
    }
    // Precompute paints and ordered raw modes once per template. Resolve
    // aliases only after every occurrence has its original header back.
    let mut projected = Vec::with_capacity(templates.len());
    for template in templates {
        let fields = template.as_object()?;
        if fields.len() != 3
            || !["resolvedType", "variableCollectionId", "valuesByMode"]
                .iter()
                .all(|key| fields.contains_key(key))
        {
            return None;
        }
        let row = variable(&template)?;
        let bytes = PythonJson::render(&row, false, false)?.len();
        projected.push((row, bytes));
    }
    let mut result = Vec::with_capacity(refs.len());
    let mut remaining = 1024usize * 1024;
    let mut next = 0usize;
    for item in refs {
        let Value::Array(cells) = item else {
            return None;
        };
        let cells: [Value; 3] = cells.try_into().ok()?;
        let [id, name, Value::Number(Number::Integer(slot))] = cells else {
            return None;
        };
        let index = slot.parse::<usize>().ok()?;
        if index > next {
            return None;
        }
        next += usize::from(index == next);
        let (row, bytes) = projected.get(index)?;
        remaining = remaining.checked_sub(*bytes)?;
        result.push(object([
            ("id", id),
            ("name", name),
            ("resolvedType", row["resolvedType"].clone()),
            ("collectionId", row["collectionId"].clone()),
            ("valuesByMode", row["valuesByMode"].clone()),
        ]));
    }
    (next == projected.len()).then_some(result)
}

fn project(input: Value) -> Option<(Vec<Value>, Vec<Value>)> {
    if let Value::Array(packet) = input {
        let packet: [Value; 3] = packet.try_into().ok()?;
        let [Value::String(tag), Value::Array(groups), Value::Array(rows)] = packet else {
            return None;
        };
        if !matches!(tag.as_str(), "variableRows" | "variableSlots") || groups.len() > 32000 {
            return None;
        }
        // Preserve all embedded IDs in input order. Lookup applies last-wins
        // semantics only after projection, including for cross-collection aliases.
        let collections = project_rows(
            groups,
            &["id", "name", "modes", "defaultModeId"],
            collection,
        )?;
        if tag == "variableSlots" {
            let vars = variable_slots(rows, collections.len())?;
            return Some((collections, vars));
        }
        if collections.len() + rows.len() > 32000 {
            return None;
        }
        let vars = project_rows(
            rows,
            &[
                "id",
                "name",
                "resolvedType",
                "variableCollectionId",
                "valuesByMode",
            ],
            variable,
        )?;
        return Some((collections, vars));
    }
    input.as_object()?;
    let empty = Value::Object(Object::new());
    let meta = input.get("meta").unwrap_or(&empty);
    meta.as_object()?;
    let collections = values(meta, "variableCollections")
        .map(collection)
        .collect::<Option<Vec<_>>>()?;
    let vars = values(meta, "variables")
        .map(variable)
        .collect::<Option<Vec<_>>>()?;
    Some((collections, vars))
}

pub(super) fn parse(text: &str) -> Option<serde_json::Value> {
    if text.len() > 1024 * 1024 {
        return None;
    }
    let (collections, vars) = project(PythonJson::parse(text)?)?;
    let mut lookup = Lookup::new(&vars, &collections);
    let mut annotated = Vec::with_capacity(vars.len());
    let mut budget = 1024usize * 1024;
    for v in &vars {
        let mut modes = Object::new();
        for (key, value) in v["valuesByMode"].as_object()?.iter() {
            let mut value = value.clone();
            if PythonJson::truthy(&value["aliasId"]) {
                let id = PythonJson::string(&value["aliasId"]);
                let name = lookup.name(&id);
                budget = budget.checked_sub(name.len())?;
                let Value::Object(ref mut fields) = value else {
                    return None;
                };
                fields.insert("aliasName".into(), Value::String(name));
                if let Some(target) = lookup.terminal(id, key)? {
                    for (src, dst) in [("hex", "resolvedHex"), ("aliasName", "resolvedAliasName")] {
                        if PythonJson::truthy(&target[src]) {
                            let resolved = &target[src];
                            let size = match resolved {
                                Value::String(text) => text.len(),
                                _ => PythonJson::render(resolved, false, false)?.len(),
                            };
                            budget = budget.checked_sub(size)?;
                            fields.insert(dst.into(), resolved.clone());
                            break;
                        }
                    }
                }
            }
            modes.insert(key.clone(), value);
        }
        // Copy the projected header only. Large raw modes already reside
        // in the annotated map and must not be cloned a second time.
        let mut entry = Object::new();
        for (key, item) in v.as_object()?.iter() {
            if key != "valuesByMode" {
                entry.insert(key.clone(), item.clone());
            }
        }
        entry.insert("valuesByMode".into(), Value::Object(modes));
        annotated.push(Value::Object(entry));
    }
    let output = object([
        ("collections", Value::Array(collections)),
        ("variables", Value::Array(annotated)),
    ]);
    let encoded = PythonJson::render(&output, false, false)?;
    Some(serde_json::json!({"variables_json":encoded}))
}

#[test]
fn shared_modes_preserve_alias_order_and_bound_expansion() {
    let header = serde_json::json!({"resolvedType":"COLOR","variableCollectionId":"c",
        "valuesByMode":{"m":{"type":"VARIABLE_ALIAS","id":"b"}}});
    let color = serde_json::json!({"resolvedType":"COLOR","variableCollectionId":"c",
        "valuesByMode":{"d":{"r":0,"g":0,"b":1}}});
    let groups = serde_json::json!([["c", "Palette", [], "d"]]);
    let mut data = serde_json::json!([
        "variableSlots",
        groups,
        [
            [header, color],
            [
                ["a", "A", 0],
                ["b", "Old", 0],
                ["b", "Blue", 1],
                ["d", "D", 0]
            ]
        ]
    ]);
    let rows = serde_json::json!([
        "variableRows",
        groups,
        [
            ["a", "A", "COLOR", "c", header["valuesByMode"]],
            ["b", "Old", "COLOR", "c", header["valuesByMode"]],
            ["b", "Blue", "COLOR", "c", color["valuesByMode"]],
            ["d", "D", "COLOR", "c", header["valuesByMode"]]
        ]
    ]);
    let expected = parse(&rows.to_string()).unwrap();
    assert_eq!(parse(&data.to_string()).unwrap(), expected);
    for bad in [
        serde_json::json!(1),
        serde_json::json!(false),
        serde_json::json!(-1),
        serde_json::json!(3),
    ] {
        data[2][1][0][2] = bad;
        assert!(parse(&data.to_string()).is_none());
    }
    data[2][1][0][2] = serde_json::json!(0);
    data[2][0][0]["valuesByMode"]["x"] = serde_json::json!("x".repeat(360000));
    assert!(parse(&data.to_string()).is_none());
}

#[test]
fn ordered_variable_rows_match_full_alias_graph() {
    let full = r#"{"meta":{"variableCollections":{"1":{"id":"c","name":"Palette",
        "modes":[{"modeId":"d","name":"Dark"}],"defaultModeId":"d"}},"variables":{
        "a":{"id":"a","valuesByMode":{"m":{"type":"VARIABLE_ALIAS","id":"b"}}},
        "b":{"id":"b","name":"Old"},
        "c":{"id":"b","name":"Ink","resolvedType":"COLOR","variableCollectionId":"c",
            "valuesByMode":{"other":{"r":1,"g":0,"b":0},"d":{"r":0,"g":0,"b":1}}}}}}"#;
    let rows = r#"["variableRows",[["c","Palette",[{"modeId":"d","name":"Dark"}],"d"]],[
        ["a","","","",{"m":{"type":"VARIABLE_ALIAS","id":"b"}}],["b","Old","","",{}],
        ["b","Ink","COLOR","c",{"other":{"r":1,"g":0,"b":0},"d":{"r":0,"g":0,"b":1}}]]]"#;
    let receipt = parse(rows).unwrap();
    assert_eq!(receipt, parse(full).unwrap());
    let result: serde_json::Value =
        serde_json::from_str(receipt["variables_json"].as_str().unwrap()).unwrap();
    let mode = &result["variables"][0]["valuesByMode"]["m"];
    assert_eq!(mode["aliasName"], "Palette/Ink");
    assert_eq!(mode["resolvedHex"], "#0000FF");
    for bad in [
        r#"["other",[],[]]"#,
        r#"["variableRows",[[]],[]]"#,
        r#"["variableRows",[],[["id","name","type","c"]]]"#,
        r#"["variableRows",[],[["id","name","type","c",null]]]"#,
    ] {
        assert!(parse(bad).is_none());
    }
}

#[test]
fn variable_suffixes_keep_requested_modes_and_depth_limits() {
    let vars: Vec<_> = (0..513).map(|i| {
        let mode = if i == 512 { serde_json::json!({"hex":"red"}) }
                   else { serde_json::json!({"aliasId":(i + 1).to_string()}) };
        Value::from(serde_json::json!({"id":i.to_string(),"valuesByMode":{"a":mode,"b":{"hex":"blue"}}}))
    }).collect();
    let mut lookup = Lookup::new(&vars, &[]);
    assert_eq!(
        lookup.terminal("1".into(), "a").unwrap().unwrap()["hex"].as_str(),
        Some("red")
    );
    let remaining = lookup.hops;
    assert!(lookup.terminal("2".into(), "a").unwrap().is_some());
    assert_eq!(lookup.hops, remaining - 1);
    assert!(lookup.terminal("0".into(), "a").is_none());
    assert_eq!(
        lookup.terminal("1".into(), "b").unwrap().unwrap()["hex"].as_str(),
        Some("blue")
    );
}

#[test]
fn unresolved_paths_preserve_mode_depth_and_the_total_hop_limit() {
    let vars: Vec<_> = (0..513)
        .map(|i| {
            let next = (i + 1).to_string();
            let cycle = if i == 512 { "129" } else { &next };
            let modes = serde_json::json!({
                "cycle":{"aliasId":cycle}, "missing":{"aliasId":next}, "paint":{"hex":"red"}
            });
            Value::from(serde_json::json!({"id":i.to_string(),"valuesByMode":modes}))
        })
        .collect();
    let mut lookup = Lookup::new(&vars, &[]);
    for i in 129..=512 {
        assert!(lookup.terminal(i.to_string(), "cycle").unwrap().is_none());
    }
    assert_eq!(lookup.hops, 65536 - 385 - 383);
    assert_eq!(lookup.unresolved[&(512, "cycle")], 384);
    assert!(lookup.terminal("1".into(), "cycle").unwrap().is_none());
    assert!(lookup.terminal("0".into(), "cycle").is_none());
    assert!(lookup.terminal("2".into(), "missing").unwrap().is_none());
    assert!(lookup.terminal("1".into(), "missing").is_none());
    assert_eq!(
        lookup.terminal("1".into(), "paint").unwrap().unwrap()["hex"].as_str(),
        Some("red")
    );
    lookup.hops = 0;
    assert!(lookup.terminal("129".into(), "cycle").is_none());
    let mut cold = Lookup::new(&vars, &[]);
    assert!(cold.terminal("0".into(), "cycle").is_none());
    assert!(cold.terminal("1".into(), "missing").is_none());
    assert!(cold.unresolved.is_empty());
    assert!(cold.terminal("1".into(), "cycle").unwrap().is_none());
    assert_eq!(cold.unresolved[&(1, "cycle")], 512);
    assert_eq!(cold.unresolved[&(129, "cycle")], 384);
}

#[test]
fn variable_cycles_do_not_create_partial_cache_entries() {
    let vars = [Value::from(
        serde_json::json!({"id":"x","valuesByMode":{"m":{"aliasId":"x"}}}),
    )];
    let mut lookup = Lookup::new(&vars, &[]);
    assert!(lookup.terminal("x".into(), "m").unwrap().is_none());
    assert!(lookup.resolved.is_empty());
}
