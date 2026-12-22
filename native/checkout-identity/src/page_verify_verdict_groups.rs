//! owner: offline verdict grouping; allowed imports: page settlement, std collections and JSON;
//! forbidden imports: I/O, browser, providers; callers/tests: page_verify_output, fixtures below;
//! verification: first occurrence order, full position coverage and pointer priority.
use super::settle_and_normalize;
use serde_json::{json, Value};
use std::collections::HashMap;

pub(super) fn resolve(payload: &Value) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    let blocked = payload["mode"] == "blocked_verdicts";
    if rows.is_empty() || rows.len() > 4096 || (!blocked && rows.len() <= 128) {
        return None;
    }
    // Two roles x three verdicts x four basis states. Unique reasons never
    // consume a verdict slot. Normalization produces just their shared prefix.
    let mut groups = HashMap::new();
    let mut decisions = Vec::new();
    let mut positions: Vec<Vec<usize>> = Vec::new();
    for (index, row) in rows.iter().enumerate() {
        let [role, status, basis] = row.as_array()?.as_slice() else {
            return None;
        };
        let pointer = role.as_bool()?;
        let verdict = status.as_str()?;
        if !matches!(verdict, "pass" | "fail" | "unobserved") {
            return None;
        }
        let basis = match basis {
            Value::Null => None,
            Value::String(s)
                if matches!(s.as_str(), "unchecked" | "unverified" | "contradicted") =>
            {
                Some(s.as_str())
            }
            _ => return None,
        };
        let slot = *groups.entry((pointer, verdict, basis)).or_insert_with(|| {
            let slot = decisions.len();
            let id = if pointer {
                "input-reaches-controls".to_owned()
            } else {
                slot.to_string()
            };
            let mut row = json!({"id":id, "verdict":verdict, "reason":""});
            if let Some(basis) = basis {
                row["basis"] = json!(basis);
            }
            decisions.push(row);
            positions.push(Vec::new());
            slot
        });
        positions[slot].push(index);
    }
    let mut result = if blocked {
        if !decisions
            .iter()
            .any(|row| row["id"] == "input-reaches-controls")
        {
            return None;
        }
        let report = super::offline(
            "page-verify-pointer-occlusion",
            &json!({"report":payload.get("report")?}),
        )?;
        if report.get("count")?.as_u64()? == 0 {
            return None;
        }
        // Settle the captured failure first. The caller binds its local
        // coordinates only after checking every position and template.
        let mut result = settle_and_normalize(
            &decisions,
            &json!({"probed":payload.get("probed")?.as_bool()?, "invisible_blockers":["\0"]}),
        )?;
        result["report"] = report;
        result
    } else {
        settle_and_normalize(&decisions, payload)?
    };
    let finalized = result.get_mut("rows")?.as_array_mut()?;
    if finalized.len() != positions.len() {
        return None;
    }
    for (row, indices) in finalized.iter_mut().zip(positions) {
        row["indices"] = json!(indices);
    }
    Some(result)
}

#[cfg(test)]
mod tests {
    use super::super::probe;
    use serde_json::{json, Value};

    fn request(size: usize) -> Value {
        let rows = vec![json!([false, "unobserved", null]); size];
        json!({"mode":"verdict_groups","rows":rows,"invisible_blockers":[],"probed":true})
    }

    #[test]
    fn repeated_roles_share_settlement_and_keep_original_positions() {
        let mut input = request(4096);
        input["rows"][1] = json!([true, "fail", "unchecked"]);
        input["rows"][2] = json!([false, "fail", null]);
        input["rows"][4095] = input["rows"][1].clone();
        let result = probe(&input).unwrap();
        let rows = result["rows"].as_array().unwrap();
        assert_eq!(rows.len(), 3);
        assert_eq!(rows[0]["indices"].as_array().unwrap().len(), 4093);
        assert_eq!(rows[0]["reason"], "unverified: ");
        assert_eq!(rows[1]["verdict"], "pass");
        assert_eq!(rows[1]["basis"], "unchecked");
        assert_eq!(rows[1]["indices"], json!([1, 4095]));
        assert_eq!(rows[2]["basis"], "contradicted");
        input["invisible_blockers"] = json!(["mobile"]);
        assert_eq!(probe(&input).unwrap()["rows"][1]["reason"], "mobile");
        input["invisible_blockers"] = json!([]);
        input["groups"] = json!(["1", "", "", "", "", "2"]);
        assert!(probe(&input).is_none());
    }

    #[test]
    fn blocked_round_requires_real_hits_and_pointer_coverage() {
        let mut packet = json!({"mode":"blocked_verdicts","probed":false,
            "rows":[[true,"pass","unchecked"],[false,"unobserved",null],[true,"pass","unchecked"]],
            "report":["","","","2","",""]});
        let result = probe(&packet).unwrap();
        assert_eq!(result["report"]["count"], 1);
        assert_eq!(
            result["rows"][0],
            json!({"id":"input-reaches-controls","verdict":"fail",
            "basis":"unchecked","reason":"\0","indices":[0,2]})
        );
        assert_eq!(result["rows"][1]["reason"], "unverified: ");
        for masks in [json!("1"), json!("4"), json!("2".repeat(16385)), json!([])] {
            packet["report"][3] = masks;
            assert!(probe(&packet).is_none());
        }
        packet["report"][3] = json!("2");
        packet["rows"] = json!([[false, "pass", null]]);
        assert!(probe(&packet).is_none());
    }

    #[test]
    fn malformed_and_out_of_range_rows_never_return_partial_groups() {
        assert!(probe(&request(128)).is_none());
        assert!(probe(&request(4097)).is_none());
        for bad in [
            json!([0, "pass", null]),
            json!([true, "maybe", null]),
            json!([true, "fail", "other"]),
            json!([true, "fail", null, "private"]),
        ] {
            let mut input = request(129);
            input["rows"][128] = bad;
            assert!(probe(&input).is_none());
        }
    }
}
