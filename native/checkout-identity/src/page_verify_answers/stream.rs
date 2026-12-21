//! owner: offline verdict and checklist array traversal; allowed imports: serde, JSON and collections;
//! forbidden imports: provider, browser, filesystem and network;
//! callers/tests: page_verify_answers and test_page_verify_answer_batches;
//! verification: duplicate selection, malformed tails and Python fallback.

use serde::de::{Error, SeqAccess, Visitor};
use serde::Deserializer;
use serde_json::Value;
use std::collections::HashMap;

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
    pub(super) fn visit(self, accept: impl FnMut(Value) -> Option<()>) -> Option<()> {
        let mut input = serde_json::Deserializer::from_str(self.0);
        input.deserialize_seq(Rows(accept)).ok()?;
        input.end().ok()
    }

    pub(super) fn last_answers(self, ids: &[Value]) -> Option<HashMap<&str, Value>> {
        // The caller bounds the answer text and requested IDs. Hold only one
        // slot per requested key, even for long runs of unrelated or stale rows.
        let mut slots = HashMap::with_capacity(ids.len());
        for id in ids {
            slots.insert(id.as_str()?, Value::Null);
        }
        self.visit(|row| {
            match row.get("id") {
                Some(Value::String(id)) => {
                    if let Some(slot) = slots.get_mut(id.as_str()) {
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
}

#[cfg(test)]
mod tests {
    use super::super::probe;
    use serde_json::json;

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
