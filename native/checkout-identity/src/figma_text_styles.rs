//! owner: ordered Figma text style frequencies and representative samples;
//! allowed imports: pure text style projection, Python JSON and counters;
//! forbidden imports: I/O and providers; callers/tests: guarded style summary.
use crate::python_json::{Number, Object, PythonJson, Value};
use std::{cmp::Reverse, collections::HashMap};

struct Group {
    style: Object,
    count: usize,
    samples: Vec<String>,
}
struct Styles {
    indices: HashMap<String, usize>,
    groups: Vec<Group>,
    remaining: usize,
}
impl Styles {
    fn intern(&mut self, base: &Object, overrides: Option<&Object>) -> Option<usize> {
        let style = super::text_style::project(base, overrides)?;
        // The projector emits a fixed key order. For scalar fields this groups
        // exactly the same rows as Python's sort_keys=True serialization.
        if style.iter().any(|(_, v)| v.is_object() || v.is_array()) {
            return None;
        }
        let value = Value::Object(style);
        let key = PythonJson::render(&value, false, false)?;
        self.remaining = self.remaining.checked_sub(key.len())?;
        let Value::Object(style) = value else {
            return None;
        };
        let index = match self.indices.entry(key) {
            std::collections::hash_map::Entry::Occupied(entry) => *entry.get(),
            std::collections::hash_map::Entry::Vacant(entry) => {
                let index = self.groups.len();
                entry.insert(index);
                self.groups.push(Group {
                    style,
                    count: 0,
                    samples: Vec::new(),
                });
                index
            }
        };
        Some(index)
    }
    fn definitions(&mut self, node: &Value) -> Option<Vec<usize>> {
        node.as_object()?;
        let Some(base) = node["style"].as_object() else {
            return Some(Vec::new());
        };
        let mut indices = vec![self.intern(base, None)?];
        if let Some(table) = node["styleOverrideTable"].as_object() {
            for (_, v) in table.iter() {
                if let Some(overrides) = v.as_object() {
                    indices.push(self.intern(base, Some(overrides))?);
                }
            }
        }
        Some(indices)
    }
    fn observe(&mut self, indices: &[usize], sample: &str, weight: usize) {
        let mut chars = sample.chars();
        let prefix = chars
            .by_ref()
            .take(80)
            .collect::<String>()
            .replace('\n', " ");
        let longer = chars.next().is_some();
        for &index in indices {
            let group = &mut self.groups[index];
            group.count += weight;
            // Python compares the original sample to stored prefixes. A long
            // sample can never equal one, even for duplicate style overrides.
            if !prefix.is_empty()
                && group.samples.len() < 5
                && (longer || !group.samples.contains(&prefix))
            {
                let copies = if longer {
                    weight.min(5 - group.samples.len())
                } else {
                    1
                };
                group.samples.extend((0..copies).map(|_| prefix.clone()));
            }
        }
    }
    fn repeated(&mut self, input: &Value, templates: &[Value]) -> Option<()> {
        let order = input["order"].as_array()?;
        let samples = input["samples"].as_array()?;
        let weights = match input.get("weights") {
            Some(values) if values.as_array()?.len() == order.len() => Some(values.as_array()?),
            Some(_) => return None,
            None => None,
        };
        if order.len() > 32000 || order.len() != samples.len() || templates.len() > order.len() {
            return None;
        }
        let mut observations = 0usize;
        let mut cache: Vec<(Vec<usize>, usize)> = Vec::new();
        for (position, (slot, sample)) in order.iter().zip(samples).enumerate() {
            let weight = match weights {
                Some(values) => {
                    let Value::Number(Number::Integer(n)) = &values[position] else {
                        return None;
                    };
                    n.parse::<usize>().ok()?
                }
                None => 1,
            };
            observations = observations.checked_add(weight)?;
            if weight == 0 || observations > 32000 {
                return None;
            }
            let Value::Number(Number::Integer(slot)) = slot else {
                return None;
            };
            let index = slot.parse::<usize>().ok()?;
            let fresh = index == cache.len();
            if fresh {
                let before = self.remaining;
                let indices = self.definitions(templates.get(index)?)?;
                cache.push((indices, before - self.remaining));
            }
            // The first definition was charged once by intern.
            let (indices, cost) = cache.get(index)?;
            let additional = weight - usize::from(fresh);
            self.remaining = self.remaining.checked_sub(cost.checked_mul(additional)?)?;
            self.observe(indices, sample.as_str()?, weight);
        }
        (cache.len() == templates.len() && templates.len() < observations).then_some(())
    }
    fn node(&mut self, node: &Value) -> Option<()> {
        node.as_object()?;
        if node["type"].as_str() == Some("TEXT") && node["style"].is_object() {
            let indices = self.definitions(node)?;
            let sample = node
                .get("characters")
                .or_else(|| node.get("name"))
                .map(PythonJson::string)
                .unwrap_or_default();
            self.observe(&indices, &sample, 1);
        }
        Some(())
    }
}
pub(super) fn summarize(text: &str) -> Option<serde_json::Value> {
    if text.len() > 1024 * 1024 {
        return None;
    }
    let input = PythonJson::parse(text)?;
    let mut styles = Styles {
        indices: HashMap::new(),
        groups: Vec::new(),
        remaining: 8 * 1024 * 1024,
    };
    let blocked = input.get("blockedNodes");
    let run_nodes = if let Some(templates) = input.get("styleTemplates") {
        let runs = input.get("runNodes");
        if input.as_object()?.len()
            != 3 + usize::from(runs.is_some()) + usize::from(input.get("weights").is_some())
        {
            return None;
        }
        styles.repeated(&input, templates.as_array()?)?;
        runs
    } else {
        let nodes = blocked.or_else(|| input.get("nodes")).unwrap_or(&input);
        for node in nodes.as_array()? {
            styles.node(node)?;
        }
        input.is_object().then_some(nodes)
    };
    // Stable sort retains the first observation for equal frequencies.
    styles.groups.sort_by_key(|g| Reverse(g.count));
    let mut rows = Vec::new();
    for mut group in styles.groups {
        group.style.insert(
            "count".into(),
            Value::Number(Number::Integer(group.count.to_string())),
        );
        group.style.insert(
            "samples".into(),
            Value::Array(group.samples.into_iter().map(Value::String).collect()),
        );
        rows.push(Value::Object(group.style));
    }
    let encoded = PythonJson::render(&Value::Array(rows), false, false)?;
    if let Some(nodes) = run_nodes {
        let runs = super::text_runs::projection::project(nodes.as_array()?, blocked.is_some());
        Some(serde_json::json!({"rows_json":encoded,"runs_json":runs}))
    } else {
        Some(serde_json::json!({"rows_json":encoded}))
    }
}

#[test]
fn repeated_definitions_preserve_first_seen_groups_and_duplicate_prefixes() {
    use serde_json::json;
    let long = "🙂".repeat(81);
    let a = json!({"style":{"fontSize":15},"styleOverrideTable":{"1":{},"2":{"fontSize":18}}});
    let b = json!({"style":{"fontSize":20}});
    let mut first = a.clone();
    first["type"] = json!("TEXT");
    first["characters"] = json!(long);
    first["characterStyleOverrides"] = json!([2]);
    let mut next = a.clone();
    next["type"] = json!("TEXT");
    next["name"] = json!("a\nb");
    let plain =
        json!([first,{"type":"TEXT","style":b["style"]},next,{"type":"TEXT","style":b["style"]}]);
    let mut packet =
        json!({"styleTemplates":[a,b],"order":[0,1,0,1],"samples":[long,"","a\nb",""]});
    assert_eq!(
        summarize(&packet.to_string()).unwrap(),
        summarize(&plain.to_string()).unwrap()
    );
    packet["runNodes"] = json!([first]);
    assert_eq!(
        summarize(&packet.to_string()).unwrap(),
        summarize(&json!({"nodes":plain}).to_string()).unwrap()
    );
    for order in [
        json!([0, 1, 1]),
        json!([1, 0, 1, 0]),
        json!([0, 0, 0, 0]),
        json!([0, 1, true, 0]),
        json!([0, 1, 2, 0]),
    ] {
        packet["order"] = order;
        assert!(summarize(&packet.to_string()).is_none());
    }
}

#[test]
fn weighted_samples_match_duplicate_and_short_prefix_behavior_with_bounded_expansion() {
    use serde_json::json;
    let long = "🙂".repeat(81);
    let prefix = "🙂".repeat(80);
    let mut first = json!({"style":{"fontSize":14},"styleOverrideTable":{"1":{}}});
    let mut packet = json!({"styleTemplates":[first],"order":[0,0,0],
        "samples":[long,prefix,"a\nb"],"weights":[2,1,4]});
    first["type"] = json!("TEXT");
    let mut plain = Vec::new();
    for (sample, weight) in [(long, 2), (prefix, 1), ("a\nb".to_owned(), 4)] {
        first["characters"] = json!(sample);
        plain.extend(vec![first.clone(); weight]);
    }
    let result = summarize(&packet.to_string()).unwrap();
    assert_eq!(result, summarize(&json!(plain).to_string()).unwrap());
    for weights in [
        json!([]),
        json!([2, true, 1]),
        json!([1, 0, 3]),
        json!([1, 1, 31999]),
        json!([1, -1, 1]),
    ] {
        packet["weights"] = weights;
        assert!(summarize(&packet.to_string()).is_none());
    }
    let mut single = json!({"styleTemplates":[{"style":{"fontSize":20}}],"order":[0],"samples":["short"],"weights":[16000]});
    assert!(summarize(&single.to_string()).is_some());
    single["styleTemplates"][0]["style"]["fontFamily"] = json!("x".repeat(500));
    assert!(summarize(&single.to_string()).is_none());
    single["styleTemplates"][0] = json!({});
    single["weights"] = json!([32000]);
    assert!(summarize(&single.to_string()).is_some());
    single["weights"] = json!([32001]);
    assert!(summarize(&single.to_string()).is_none());
}

#[test]
fn paired_text_uses_the_same_rows_as_the_individual_projections() {
    let nodes = serde_json::json!([{"type":"TEXT","id":"1-2","characters":"한🙂z","style":{},
        "characterStyleOverrides":[0,1,1],"styleOverrideTable":{"1":{"fontSize":17}}}]);
    let styles = summarize(&nodes.to_string()).unwrap();
    let runs = super::text_runs::summarize(&nodes.to_string()).unwrap();
    assert!(styles.get("runs_json").is_none());
    let mut request = serde_json::json!({"nodes":nodes});
    let combined = summarize(&request.to_string()).unwrap();
    assert_eq!(combined["rows_json"], styles["rows_json"]);
    assert_eq!(combined["runs_json"], runs["rows_json"]);
    request["nodes"][0]["characterStyleOverrides"] = serde_json::json!([{}, 1]);
    let partial = summarize(&request.to_string()).unwrap();
    assert_eq!(partial["rows_json"], styles["rows_json"]);
    assert!(partial["runs_json"].is_null());
}
