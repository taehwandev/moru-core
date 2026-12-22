//! Owner: group Figma asset candidates for the deduplicated inventory.
//! Allowed imports: Python JSON/text semantics and read-free case conversion.
//! Forbidden: filesystem access, network and exports. Callers/tests: Figma asset analysis.
use crate::{
    discovery_fs::DiscoveryFs,
    python_json::{Number, Object, PythonJson, Value},
    python_text::PythonText,
};
use serde_json::json;
use std::collections::HashMap;
#[path = "figma_asset_groups.rs"]
pub(super) mod groups;

const GENERIC: &[&str] = &[
    "vector",
    "rectangle",
    "group",
    "union",
    "ellipse",
    "subtract",
    "frame",
    "mask",
    "shape",
    "path",
    "intersect",
    "exclude",
    "line",
];

fn generic(name: &str) -> Option<bool> {
    let text = name.trim_matches(PythonText::whitespace);
    if text.is_empty() {
        return Some(true);
    }
    // Only the first nine characters can affect a prefix match.
    let prefix: String = text.chars().take(9).collect();
    let lower = DiscoveryFs::lower(&prefix)?;
    Some(GENERIC.iter().any(|prefix| lower.starts_with(prefix)))
}

fn present<'a>(row: &'a Value, key: &str) -> Option<&'a Value> {
    row.get(key).filter(|value| PythonJson::truthy(value))
}

struct Group {
    kind: Value,
    image_refs: Option<Value>,
    ids: Vec<Value>,
    first_name: Option<String>,
    specific_name: Option<String>,
    nearest_name: Option<String>,
}

impl Group {
    fn new(candidate: &Value) -> Self {
        Self {
            kind: candidate
                .get("type")
                .cloned()
                .unwrap_or_else(|| Value::String(String::new())),
            image_refs: present(candidate, "imageRefs").cloned(),
            ids: Vec::new(),
            first_name: None,
            specific_name: None,
            nearest_name: None,
        }
    }

    fn add(&mut self, candidate: &Value) -> Option<()> {
        if let Some(id) = present(candidate, "id") {
            self.ids.push(id.clone());
        }
        if self.specific_name.is_none() {
            if let Some(value) = present(candidate, "name") {
                let name = PythonJson::string(value);
                if !generic(&name)? {
                    self.specific_name = Some(name);
                } else if self.first_name.is_none() {
                    self.first_name = Some(name);
                }
            }
        }
        if self.nearest_name.is_none() {
            self.nearest_name = present(candidate, "nearestComponentName").map(PythonJson::string);
        }
        Some(())
    }

    fn finish(self, key: &str) -> Value {
        let mut row = Object::new();
        let unclear = self.specific_name.is_none();
        let representative = self
            .specific_name
            .or_else(|| self.nearest_name.clone())
            .or(self.first_name)
            .unwrap_or_default();
        row.insert("dedupKey".into(), Value::String(key.to_owned()));
        row.insert("name".into(), Value::String(representative));
        row.insert("type".into(), self.kind);
        row.insert(
            "usageCount".into(),
            Value::Number(Number::Integer(self.ids.len().to_string())),
        );
        row.insert("nodeIds".into(), Value::Array(self.ids));
        row.insert("nameUnclear".into(), Value::Bool(unclear));
        if let Some(refs) = self.image_refs {
            row.insert("imageRefs".into(), refs);
        }
        if let Some(nearest) = self.nearest_name {
            row.insert("nearestComponentName".into(), Value::String(nearest));
        }
        Value::Object(row)
    }
}

#[derive(Default)]
struct Occurrences {
    members: Vec<usize>,
    uses: usize,
    specific: Option<usize>,
    nearest: Option<usize>,
    first: Option<usize>,
}

fn ranked(input: &Value) -> Option<serde_json::Value> {
    let rows = input.get("occurrences")?.as_array()?;
    if input.as_object()?.len() != 1 || rows.is_empty() || 4 * rows.len() + 3 > 32000 {
        return None;
    }
    let mut groups = HashMap::<&str, Occurrences>::new();
    for (index, row) in rows.iter().enumerate() {
        let fields = row.as_array()?;
        if fields.len() != 3 {
            return None;
        }
        let key = fields[0].as_str()?;
        let name = fields[1].as_str()?;
        let Value::Number(Number::Integer(bits)) = &fields[2] else {
            return None;
        };
        let bits = bits.parse::<u8>().ok()?;
        if key.is_empty() || bits > 3 {
            return None;
        }
        let group = groups.entry(key).or_default();
        group.members.push(index);
        group.uses += usize::from(bits & 1);
        if bits & 2 != 0 {
            group.nearest.get_or_insert(index);
        }
        if !name.is_empty() {
            group.first.get_or_insert(index);
            if group.specific.is_none() && !generic(name)? {
                group.specific = Some(index);
            }
        }
    }
    let mut ordered: Vec<_> = groups.into_iter().collect();
    ordered.sort_by(|(ka, a), (kb, b)| b.uses.cmp(&a.uses).then_with(|| ka.cmp(kb)));
    let plans: Vec<_> = ordered
        .into_iter()
        .map(|(_, g)| (g.members, g.specific, g.nearest, g.first))
        .collect();
    Some(json!({"groups": plans}))
}

pub(super) fn build(text: &str) -> Option<serde_json::Value> {
    let input = PythonJson::parse(text)?;
    if input.get("occurrences").is_some() {
        return ranked(&input);
    }
    Some(json!({"assets_json":groups::inventory(&input)?}))
}

#[test]
fn occurrences_rank_by_nonempty_id_and_keep_nameless_and_missing_ids() {
    let text = r#"{"occurrences":[["b","Vector",3],["a","",1],["b","Save",0],["z","",0]]}"#;
    assert_eq!(
        build(text).unwrap(),
        json!({"groups":[
            [[1],null,null,null],[[0,2],2,0,0],[[3],null,null,null]
        ]})
    );
    for row in [
        json!(["", "", 0]),
        json!(["x", null, 0]),
        json!(["x", "", true]),
        json!(["x", "", 4]),
    ] {
        assert!(build(&json!({"occurrences":[row]}).to_string()).is_none());
    }
}

#[test]
fn parsed_and_standalone_grouping_agree_with_missing_keys() {
    let text = r#"[{"id":"1:2"},{"dedupKey":"","id":"1:2"},{}]"#;
    let parsed = PythonJson::parse(text).unwrap();
    let rows = groups::inventory(&parsed).unwrap();
    assert_eq!(
        build(text).unwrap()["assets_json"].as_str(),
        Some(rows.as_str())
    );
    let inventory: serde_json::Value = serde_json::from_str(&rows).unwrap();
    assert_eq!(inventory[0]["usageCount"], 2);
    assert_eq!(inventory[1]["dedupKey"], "");
}
