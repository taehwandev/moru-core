//! owner: unverified page report text; allowed imports: serde_json and string formatting;
//! forbidden imports: I/O and provider APIs; callers/tests: verifier and offline caller fixtures;
//! verification: ordered disclosure text and rejection of malformed rows.

use serde_json::{json, Value};
use std::fmt::Write;

#[path = "disclosure_slots.rs"]
mod slots;
pub(crate) use slots::disclosure_slots;

const HEADER: &str = "Reported unverified items (not blocking):\n";
const FOOTER: &str =
    "Do not claim these items passed; state them plainly as unverified in your final report.";

pub(super) fn project(input: &super::Row) -> Option<Value> {
    if input.len() == 1 {
        return render(input.get("report_rows")?.as_array()?);
    }
    let rows = input.get("disclosure")?.as_array()?;
    let presence = input.get("presence")?.as_str()?.as_bytes();
    if input.len() != 2 || presence.len() != rows.len() {
        return None;
    }
    let mut plan = super::unverified_plan::plan(rows)?;
    let indices = plan.get_mut("indices")?.take();
    let text = disclosure_slots(indices.as_array()?, Some(presence))?;
    let mut report = json!({});
    report["indices"] = indices;
    report["text"] = Value::String(text);
    Some(report)
}

fn render(rows: &[Value]) -> Option<Value> {
    if rows.is_empty() || rows.len() > 4096 {
        return None;
    }
    let mut text = String::from(HEADER);
    let mut referenced = false;
    for (index, row) in rows.iter().enumerate() {
        let row = row.as_object()?;
        if row.len() != 3 {
            return None;
        }
        let id = row.get("id")?.as_str()?;
        let claim = row.get("claim")?.as_str()?;
        let reason = if let Some(slot) = row.get("reason_ref") {
            referenced = true;
            let source = usize::try_from(slot.as_u64()?).ok()?;
            // Only earlier literal rows can be referenced. Never follow chains.
            rows[..index].get(source)?.get("reason")?.as_str()?
        } else {
            row.get("reason")?.as_str()?
        };
        writeln!(text, "- {id}: {claim} ({reason})").ok()?;
        if (referenced || rows.len() > 1024) && text.len() > 400_000 {
            return None;
        }
    }
    text.push_str(FOOTER);
    Some(json!({"text": text}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn slots_match_literal_rows_and_reject_invalid_positions() {
        for count in [4, 4096] {
            let indices: Vec<_> = (0..count).map(|i| json!(i)).collect();
            let codes = b"0123".repeat(count / 4);
            for presence in [None, Some(codes.as_slice())] {
                let rows: Vec<_> = (0..count)
                    .map(|i| {
                        let mask = presence.map_or(3, |p| p[i] - b'0');
                        let claim = if mask & 1 == 0 { "" } else { "\0" };
                        let reason = if mask & 2 == 0 { "unverified" } else { "\0" };
                        json!({"id":"\0","claim":claim,"reason":reason})
                    })
                    .collect();
                let text = disclosure_slots(&indices, presence).unwrap();
                assert_eq!(render(&rows).unwrap()["text"], text);
            }
        }
        for invalid in [
            json!([]),
            json!([0, 0]),
            json!([1, 0]),
            json!([false]),
            json!([2]),
        ] {
            assert!(disclosure_slots(invalid.as_array().unwrap(), Some(b"00")).is_none());
        }
        assert!(disclosure_slots(&[json!(0)], Some(b"01")).is_none());
    }

    #[test]
    fn disclosure_selects_failed_unverified_rows_before_applying_defaults() {
        let mut input = json!({"disclosure":[[false,true],[true,true],[true,false],[true,true]],
            "presence":"0003"});
        let report = project(input.as_object().unwrap()).unwrap();
        assert_eq!(report["indices"], json!([1, 3]));
        let literal = render(&[
            json!({"id":"\0","claim":"","reason":"unverified"}),
            json!({"id":"\0","claim":"\0","reason":"\0"}),
        ])
        .unwrap();
        assert_eq!(report["text"], literal["text"]);
        for bad in ["1003", "000", "0004", "00003", "00한"] {
            input["presence"] = json!(bad);
            assert!(project(input.as_object().unwrap()).is_none());
        }
        let mut full =
            json!({"disclosure":vec![json!([true,true]);4096],"presence":"3".repeat(4096)});
        let result = project(full.as_object().unwrap()).unwrap();
        assert_eq!(result["indices"][4095], 4095);
        full["disclosure"]
            .as_array_mut()
            .unwrap()
            .push(json!([true, true]));
        full["presence"] = json!("3".repeat(4097));
        assert!(project(full.as_object().unwrap()).is_none());
    }

    #[test]
    fn expands_only_prior_literals_and_bounds_repeated_output() {
        let first = json!({"id":"a","claim":"","reason":"확인"});
        let next = json!({"id":"b","claim":"","reason_ref":0});
        let mut rows = vec![first.clone()];
        rows.extend(vec![next.clone(); 4095]);
        let report = render(&rows).unwrap();
        assert_eq!(
            report["text"].as_str().unwrap().matches("(확인)").count(),
            4096
        );
        rows.push(next.clone());
        assert!(render(&rows).is_none());
        rows.pop();
        rows[0]["reason"] = json!("x".repeat(100));
        assert!(render(&rows).is_none());
        assert!(render(&[next.clone()]).is_none());
        assert!(render(&[first, next, json!({"id":"c","claim":"","reason_ref":1})]).is_none());
    }

    #[test]
    fn reports_unverified_items_in_order_and_keeps_the_disclosure() {
        let rows = json!([
            {"id": "first", "claim": "Moves", "reason": "unverified"},
            {"id": "last", "claim": "", "reason": "Not seen"}
        ]);
        assert_eq!(
            render(rows.as_array().unwrap()),
            Some(json!({"text": concat!(
                "Reported unverified items (not blocking):\n",
                "- first: Moves (unverified)\n",
                "- last:  (Not seen)\n",
                "Do not claim these items passed; state them plainly as unverified in your final report."
            )}))
        );
        assert!(render(&[json!({"id": "bad", "claim": "", "reason": false})]).is_none());
    }
}
