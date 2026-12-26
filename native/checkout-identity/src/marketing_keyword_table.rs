//! owner: keyword table output; allowed imports: std, serde_json;
//! forbidden imports: providers, filesystem, process, environment;
//! callers/tests: marketing_policy, test_marketing_policy_native;
//! verification: rustfmt and compact table parity fixtures.

use serde_json::{json, Value};

pub(super) struct KeywordTable;

impl KeywordTable {
    pub(super) fn line(arch: &str, tier: &str, lang: &str, kw: &str, utm: &str) -> Option<String> {
        // Leave Unicode case expansion to the Python reference.
        if !arch.is_ascii() {
            return None;
        }
        Some(format!(
            "[{}|{tier}|{lang}] {kw} -> {utm}",
            arch.to_ascii_uppercase()
        ))
    }

    pub(super) fn render(payload: &Value) -> Option<Value> {
        let rows = payload.get("rows")?.as_array()?;
        if payload.as_object()?.len() != 1 {
            return None;
        }
        let mut stdout = String::new();
        for row in rows {
            let [arch, tier, lang, kw, utm] = row.as_array()?.as_slice() else {
                return None;
            };
            stdout.push_str(&Self::line(
                arch.as_str()?,
                tier.as_str()?,
                lang.as_str()?,
                kw.as_str()?,
                utm.as_str()?,
            )?);
            stdout.push('\n');
        }
        Some(json!({"stdout": stdout}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn table_shape_and_terminators() {
        assert_eq!(
            KeywordTable::render(&json!({"rows": []})),
            Some(json!({"stdout": ""}))
        );
        let row = json!(["saas", "workflow", "ko", "사용법", "url"]);
        assert_eq!(
            KeywordTable::render(&json!({"rows": [row, row]})),
            Some(json!({"stdout": "[SAAS|workflow|ko] 사용법 -> url\n".repeat(2)}))
        );
        assert!(KeywordTable::render(&json!({"rows": [["short"]]})).is_none());
        assert!(KeywordTable::line("ß", "", "", "", "").is_none());
    }
}
