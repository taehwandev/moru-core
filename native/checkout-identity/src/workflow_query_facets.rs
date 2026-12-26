//! owner: normalized ASCII React stack and coverage matching plus facet candidate scores;
//! allowed imports: workflow query terms, metadata, JSON and standard collections;
//! forbidden imports: filesystem, environment, commands and document contents;
//! callers/tests: workflow_query_process, workflow_search_facets and test_workflow_search_facets;
//! verification: word boundaries, independent conjunctions, ordered expansions and overlap scores.
use super::{metadata::WorkflowQueryMetadata, terms};
use serde_json::{json, Value};
use std::collections::HashMap;

fn word(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || byte == b'_'
}

fn matches(text: &str, kind: &str) -> Option<bool> {
    let any = |phrases: &[&str]| {
        phrases.iter().any(|phrase| {
            text.match_indices(*phrase).any(|(i, hit)| {
                (i == 0 || !word(text.as_bytes()[i - 1]))
                    && !text.as_bytes().get(i + hit.len()).is_some_and(|b| word(*b))
            })
        })
    };
    Some(match kind {
        "matched" => true,
        "stack" => {
            any(&["react native", "rn", "expo"])
                && any(&["python", "fastapi", "pydantic", "starlette"])
                && any(&[
                    "web service",
                    "webservice",
                    "api",
                    "backend",
                    "server",
                    "endpoint",
                    "skill",
                    "skills",
                    "pack",
                    "card",
                ])
        }
        "coverage" => {
            any(&["react", "rn", "expo"])
                && any(&[
                    "external skill",
                    "external skills",
                    "agent skill",
                    "agent skills",
                    "skill bundle",
                    "source coverage",
                    "source manifest",
                    "skill snapshot",
                ])
        }
        _ => return None,
    })
}

pub(super) fn project(payload: &Value) -> Option<Value> {
    let raw = payload.get("raw")?.as_str()?;
    let rows = payload.get("rows")?.as_array()?;
    let weight = payload.get("weight")?.as_i64()?;
    if payload.as_object()?.len() != 3 || !raw.is_ascii() || raw.len() > 8192 || rows.len() > 32 {
        return None;
    }
    let text = raw.to_ascii_lowercase();
    let mut selected = Vec::new();
    let mut expansions = Vec::new();
    let mut slots = HashMap::new();
    let mut facets = Vec::new();
    for (index, row) in rows.iter().enumerate() {
        let [kind, expansion, docs] = row.as_array()?.as_slice() else {
            return None;
        };
        if !matches(&text, kind.as_str()?)? {
            continue;
        }
        selected.push(index);
        expansions.push(expansion.as_str()?);
        // Rebase after filtering so skipped facets cannot leave holes in the scorer.
        let mut members = Vec::new();
        for doc in docs.as_array()? {
            let next = slots.len();
            members.push(*slots.entry(doc.as_u64()?).or_insert(next));
        }
        facets.push((weight, members));
    }
    let scores = WorkflowQueryMetadata::merge_concern_boosts(&json!({
        "facets": facets, "groups": [], "rank_base": 0, "rank_step": 0
    }))?;
    let expanded = expansions.join(" ");
    if !expanded.is_ascii() || expanded.len() > 8192 {
        return None;
    }
    let normalized =
        terms::normalize(&json!({"raw":raw,"expanded":expanded,"unicode_version":""}))?;
    Some(json!({"matched":selected,"scores":scores,"terms":normalized}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn conjunctions_do_not_cross_word_boundaries() {
        let mut input = json!({"weight":30,"raw":"RN Python API external skills",
            "rows":[["stack","RN api",[0,1]],["coverage","rn skills",[1,2]]]});
        let result = project(&input).unwrap();
        assert_eq!(result["scores"], json!([30, 60, 30]));
        assert_eq!(result["terms"]["expanded"], json!(["rn", "api", "skills"]));
        input["raw"] = json!("RN Python api_key external skill");
        assert_eq!(project(&input).unwrap()["matched"], json!([1]));
        input["raw"] = json!("modern Python api external skill");
        assert_eq!(project(&input).unwrap()["matched"], json!([]));
        input["raw"] = json!("리액트");
        assert!(project(&input).is_none());
    }
}
