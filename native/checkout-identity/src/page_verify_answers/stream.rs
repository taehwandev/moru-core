//! owner: offline verdict and checklist array traversal; allowed imports: serde, JSON and collections;
//! forbidden imports: provider, browser, filesystem and network;
//! callers/tests: page_verify_answers and test_page_verify_answer_batches;
//! verification: duplicate selection, malformed tails and Python fallback.

use serde::de::{Error, SeqAccess, Visitor};
use serde::Deserializer;
use serde_json::Value;
use std::collections::HashMap;
use std::rc::Rc;

const ANSWER_LIMIT: usize = 65_536;

fn long(text: &str) -> bool {
    text.len() > ANSWER_LIMIT && text.chars().nth(ANSWER_LIMIT).is_some()
}

// Bound retained decisions across *all* selected IDs. Replacing a stale
// answer releases its charge. Never truncate a citation before grounding.
fn projected_bytes(row: &mut Value, citation: &str) -> Option<Vec<u8>> {
    row.as_object_mut()?
        .retain(|key, _| matches!(key.as_str(), "verdict" | "reason") || key == citation);
    serde_json::to_vec(row).ok()
}

struct Rows<F>(F);

impl<'de, F: FnMut(Value) -> Option<()>> Visitor<'de> for Rows<F> {
    type Value = ();

    fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("an answer array")
    }

    fn visit_seq<A: SeqAccess<'de>>(mut self, mut seq: A) -> Result<(), A::Error> {
        while let Some(row) = seq.next_element::<Value>()? {
            (self.0)(row).ok_or_else(|| A::Error::custom("unsupported answer row"))?;
        }
        Ok(())
    }
}

pub(super) struct AnswerArray<'a>(pub(super) &'a str);

impl AnswerArray<'_> {
    pub(super) fn answer_text(payload: &Value) -> Option<&str> {
        let value = payload.get("answer")?;
        if let Some(text) = value.as_str() {
            return (!long(text)).then_some(text);
        }
        if value.as_object()?.len() != 1
            || !matches!(
                payload["kind"].as_str()?,
                "screen"
                    | "screen-error"
                    | "code"
                    | "code-combined"
                    | "code-repeated"
                    | "checklist-indexed"
            )
        {
            return None;
        }
        let text = value.get("stream")?.as_str()?;
        (text.len() <= 1024 * 1024 && long(text)).then_some(text)
    }

    pub(super) fn visit(self, accept: impl FnMut(Value) -> Option<()>) -> Option<()> {
        let mut input = serde_json::Deserializer::from_str(self.0);
        input.deserialize_seq(Rows(accept)).ok()?;
        input.end().ok()
    }

    pub(super) fn retained_budget(&self) -> Option<usize> {
        long(self.0).then_some(ANSWER_LIMIT)
    }

    pub(super) fn last_answers<'a>(
        self,
        ids: &'a [Value],
        citation: &str,
    ) -> Option<HashMap<&'a str, (Value, usize)>> {
        // The caller bounds the answer text and requested IDs. Hold only one
        // slot per requested key, even for long runs of unrelated or stale rows.
        let mut slots = HashMap::with_capacity(ids.len());
        for id in ids {
            slots.insert(id.as_str()?, (Value::Null, 0));
        }
        let mut budget = self.retained_budget();
        self.visit(|mut row| {
            match row.get("id") {
                Some(Value::String(id)) => {
                    if let Some((slot, bytes)) = slots.get_mut(id.as_str()) {
                        if let Some(limit) = &mut budget {
                            let cost = projected_bytes(&mut row, citation)?.len();
                            *limit = (*limit + *bytes).checked_sub(cost)?;
                            *bytes = cost;
                        }
                        *slot = row;
                    }
                }
                // Python builds the full dictionary before selecting answers.
                // Unhashable IDs anywhere raise, but only final verdicts matter.
                Some(Value::Array(_) | Value::Object(_)) => return None,
                _ => {}
            }
            Some(())
        })?;
        Some(slots)
    }

    pub(super) fn shared_answers(
        self,
        ids: &[Value],
        citation: &str,
    ) -> Option<Vec<(Value, Vec<usize>)>> {
        // Charge the reference for every requested ID and the exact ordered
        // JSON of each live decision once within the same retained limit.
        let references = ids
            .len()
            .checked_mul(std::mem::size_of::<Option<Rc<Vec<u8>>>>())?;
        // The planned merge also shares short arrays that accompany large
        // visual reports, under the very same retained byte bound.
        let mut remaining = ANSWER_LIMIT.checked_sub(references)?;
        let mut positions = HashMap::new();
        for (index, id) in ids.iter().enumerate() {
            if positions.insert(id.as_str()?, index).is_some() {
                return None;
            }
        }
        let mut pool: HashMap<Rc<Vec<u8>>, usize> = HashMap::new();
        let mut order: Vec<Option<Rc<Vec<u8>>>> = vec![None; ids.len()];
        self.visit(|mut row| {
            let index = match row.get("id") {
                Some(Value::String(id)) => positions.get(id.as_str()).copied(),
                Some(Value::Array(_) | Value::Object(_)) => return None,
                _ => None,
            };
            let Some(index) = index else { return Some(()) };
            if let Some(old) = order[index].take() {
                let uses = pool.get_mut(&old)?;
                *uses = uses.checked_sub(1)?;
                if *uses == 0 {
                    pool.remove(&old);
                    remaining += old.len();
                }
            }
            let bytes = projected_bytes(&mut row, citation)?;
            let key = match pool.get_key_value(&bytes) {
                Some((key, _)) => Rc::clone(key),
                None => {
                    remaining = remaining.checked_sub(bytes.len())?;
                    Rc::new(bytes)
                }
            };
            *pool.entry(Rc::clone(&key)).or_default() += 1;
            order[index] = Some(key);
            Some(())
        })?;
        // A missing answer has its own group. An explicit {} is different.
        let mut seen = HashMap::new();
        let mut rows: Vec<(Value, Vec<usize>)> = Vec::new();
        for (index, key) in order.into_iter().enumerate() {
            let slot = *seen.entry(key.clone()).or_insert(rows.len());
            if slot == rows.len() {
                let value = match key {
                    Some(bytes) => serde_json::from_slice(bytes.as_slice()).ok()?,
                    None => Value::Null,
                };
                rows.push((value, Vec::new()));
            }
            rows[slot].1.push(index);
        }
        Some(rows)
    }
}

#[cfg(test)]
mod tests {
    use super::super::probe;
    use serde_json::json;

    #[test]
    fn shared_replacements_refund_only_the_final_live_reference() {
        let first = json!({"id":"a","reason":"x".repeat(40000)});
        let second = json!({"id":"b","reason":"x".repeat(40000)});
        let large = json!({"id":"a","reason":"y".repeat(40000)});
        let ids = [json!("a"), json!("b")];
        let held = json!([first, second, large]).to_string();
        assert!(super::AnswerArray(&held)
            .shared_answers(&ids, "evidence")
            .is_none());
        let freed = json!([first, second, {"id":"b"}, large]).to_string();
        let groups = super::AnswerArray(&freed)
            .shared_answers(&ids, "evidence")
            .unwrap();
        assert_eq!(groups.len(), 2);
        assert_eq!(groups[0].0["reason"], large["reason"]);
    }

    #[test]
    fn streamed_replacements_keep_only_requested_decisions_and_validate_the_tail() {
        let stale = json!({"id":"a","reason":"x".repeat(40000),"verdict":[]});
        let last = json!({"id":"a","reason":{"z":1,"a":false},"verdict":"fail",
            "contradicting_step":"late","evidence":".".repeat(310) + " file.js:4",
            "ignored":"x".repeat(70000)});
        let packet = |tail| {
            json!({"kind":"code","answer":{"stream":
            json!([stale, stale, last, tail]).to_string()},"ids":["b","a"]})
        };
        let mut input = packet(json!(null));
        let rows = probe(&input).unwrap();
        assert_eq!(rows["rows"][0]["verdict"], "unobserved");
        assert_eq!(rows["rows"][1]["verdict"], "fail");
        assert_eq!(rows["rows"][1]["reason"], "{'z': 1, 'a': False}");
        assert_eq!(rows["rows"][1]["evidence"], ".".repeat(300));
        input["kind"] = json!("screen");
        input["observer_error"] = json!(null);
        input["labels"] = json!(["late"]);
        input["has_timeline"] = json!(false);
        assert_eq!(probe(&input).unwrap()["rows"][1]["verdict"], "fail");
        for bad in [
            json!({"id":{}}),
            json!({"id":"a","verdict":[]}),
            json!({"id":"b","reason":"x".repeat(65536)}),
        ] {
            assert!(probe(&packet(bad)).is_none());
        }
        let mut malformed = packet(json!(null));
        let answer = malformed["answer"]["stream"].as_str().unwrap().to_string();
        malformed["answer"] = json!({"stream": format!("{answer} []")});
        assert!(probe(&malformed).is_none());
        malformed["answer"] = json!(answer);
        assert!(probe(&malformed).is_none());
    }

    #[test]
    fn dense_verdicts_validate_all_ids_and_only_selected_final_verdicts() {
        let noise = r#"{"id":"other","verdict":[]},"#.repeat(1500);
        let answer = |last: &str| format!(r#"[{{"id":"a","verdict":[]}},{}{}]"#, noise, last);
        let reply = answer(r#"{"id":"a","verdict":"fail","evidence":"a.rs:4"}"#);
        let mut input = json!({"kind":"code","answer":reply,"ids":["a","missing"]});
        let rows = probe(&input).unwrap();
        assert_eq!(rows["rows"][0]["verdict"], "fail");
        assert_eq!(rows["rows"][1]["verdict"], "unobserved");
        for bad in [r#"{"id":[]}"#, r#"{"id":"a","verdict":{}}"#, "1] [2", ""] {
            input["answer"] = json!(answer(bad));
            assert!(probe(&input).is_none());
        }
        let combined = json!({"kind":"code-combined","answer":reply,"ids":["a"],
                              "screens":[["pass","ok"]]});
        assert_eq!(probe(&combined).unwrap()["rows"][0]["verdict"], "fail");
        let screen = json!({"kind":"screen","answer":reply,"ids":["a"],
                            "labels":[],"has_timeline":false,"observer_error":null});
        assert_eq!(probe(&screen).unwrap()["rows"][0]["verdict"], "unobserved");
    }
}
