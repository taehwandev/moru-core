//! owner: marketing numeric run segmentation; allowed imports: PythonText, JSON, claim verifier;
//! forbidden imports: providers, files, campaign prose; callers/tests: copy and profile ledgers;
//! verification: Unicode widths, ambiguous punctuation, expanded budget and rejection order.
use super::{check_claim_tokens, claim_slots, PythonText};
use serde_json::{json, Value};

fn segment(
    run: &Value,
    wire_remaining: &mut usize,
    remaining: &mut usize,
    tokens: &mut Vec<Value>,
    widths: &mut Vec<usize>,
) -> Option<()> {
    // Keep the compact single-claim charge. Wider series pay per group
    // as we read them, without a Python list or an intermediate split Vec.
    if let Some(raw) = run.as_str() {
        let len = raw.chars().take(43).count();
        if len == 0 {
            return None;
        }
        let series = len > 42 || (len > 32 && raw.chars().filter(|&c| c != ',').count() > 32);
        if !series {
            *wire_remaining = wire_remaining.checked_sub(1 + usize::from(len > 32))?;
        }
        return segment_parts(
            raw.split_inclusive([',', '.']).map(Some),
            series.then_some(wire_remaining),
            remaining,
            tokens,
            widths,
        );
    }
    // Earlier bridges send one fragment per group with its separator attached.
    let groups = run.as_array()?;
    if groups.len() < 2 {
        return None;
    }
    segment_parts(
        groups.iter().map(Value::as_str),
        Some(wire_remaining),
        remaining,
        tokens,
        widths,
    )
}

fn segment_parts<'a>(
    parts: impl Iterator<Item = Option<&'a str>>,
    mut group_budget: Option<&mut usize>,
    remaining: &mut usize,
    tokens: &mut Vec<Value>,
    widths: &mut Vec<usize>,
) -> Option<()> {
    let mut token = String::new();
    let mut separator = None;
    for part in parts {
        if let Some(left) = group_budget.as_deref_mut() {
            *left = left.checked_sub(1)?;
        }
        let part = part?;
        let suffix = part.chars().next_back().filter(|&c| matches!(c, ',' | '.'));
        let digits = &part[..part.len() - usize::from(suffix.is_some())];
        let width = digits.chars().take(33).count();
        if !(1..=32).contains(&width) || !digits.chars().all(PythonText::decimal) {
            return None;
        }
        if let Some(mark) = separator {
            if !token.contains('.') && (mark == '.' || width == 3) {
                token.push(mark);
            } else {
                push(&token, remaining, tokens, widths)?;
                token.clear();
            }
        } else if !token.is_empty() {
            return None;
        }
        token.push_str(digits);
        if token.chars().nth(42).is_some() {
            return None;
        }
        separator = suffix;
    }
    if separator.is_some() {
        return None;
    }
    push(&token, remaining, tokens, widths)
}

fn push(
    token: &str,
    remaining: &mut usize,
    tokens: &mut Vec<Value>,
    widths: &mut Vec<usize>,
) -> Option<()> {
    *remaining = remaining.checked_sub(1)?;
    tokens.push(Value::String(token.to_owned()));
    widths.push(token.chars().count());
    Some(())
}

pub(super) struct NumericRuns {
    remaining: usize,
    wire_remaining: usize,
}

impl NumericRuns {
    pub(super) fn new(limit: usize) -> Self {
        Self {
            remaining: limit,
            wire_remaining: limit,
        }
    }

    pub(super) fn expand(&mut self, runs: &Value) -> Option<(Vec<Value>, Vec<usize>)> {
        let mut tokens = Vec::new();
        let mut widths = Vec::new();
        for run in runs.as_array()? {
            segment(
                run,
                &mut self.wire_remaining,
                &mut self.remaining,
                &mut tokens,
                &mut widths,
            )?;
        }
        Some((tokens, widths))
    }

    pub(super) fn check_copy(payload: &Value) -> Option<Value> {
        let verified = payload.get("verified")?.as_array()?;
        let input = payload.get("claims")?;
        let count = payload.get("fields")?.as_array()?.len();
        let mut slots = claim_slots(count, verified.len())?;
        let mut groups = None;
        let by_field = payload["version"] == 7;
        let by_part = payload["version"] == 8;
        let by_column = payload["version"] == 9;
        let mut width = 3;
        let claims = if by_column {
            let blocks = input.get("blocks")?.as_array()?;
            let order = input.get("order")?.as_array()?;
            slots = slots.checked_sub(order.len())?;
            if count < 2
                || input.as_object()?.len() != 2
                || blocks.len() >= order.len()
                || order.len() % count != 0
                || order.len() / count < 4
            {
                return None;
            }
            width = order.len() / count;
            groups = Some(claim_groups(order, blocks.len())?);
            column_layout(blocks, order, width)?;
            blocks
        } else if by_part {
            let parts = input.get("parts")?.as_array()?;
            if count < 2
                || input.as_object()?.len() != 1
                || parts.len() != count + 2
                || (parts.first()?.as_array()?.is_empty() && parts.last()?.as_array()?.is_empty())
            {
                return None;
            }
            // One direct middle per variant. Both shared references are
            // charged even if only the prefix or only the suffix is present.
            slots = slots.checked_sub(2 * count)?;
            groups = Some(part_groups(count));
            parts
        } else if payload["version"] == 6 || by_field {
            let references = if by_field {
                count.checked_mul(3)?
            } else {
                count
            };
            slots = slots.checked_sub(references)?;
            let templates = input.get("templates")?.as_array()?;
            let order = input.get("order")?.as_array()?;
            if input.as_object()?.len() != 2
                || order.len() != references
                || templates.len() >= references
            {
                return None;
            }
            groups = Some(claim_groups(order, templates.len())?);
            templates
        } else {
            input.as_array()?
        };
        let mut batch = Self::new(slots);
        let mut rows = Vec::new();
        let mut widths = Vec::new();
        for runs in claims {
            let (tokens, sizes) = batch.expand(runs)?;
            rows.push(Value::Array(tokens));
            widths.push(sizes);
        }
        // Reuse exact membership, masked ledger handling and the shared frame
        // charge on the expanded occurrences, including wide grouped numbers.
        let mut result = check_claim_tokens(&rows, verified, true, true, slots)?;
        if let Some(groups) = groups {
            if by_field || by_part || by_column {
                let plan = rejected_fields(&groups, result["rejected"].as_array()?, count, width)?;
                result["rejected_fields"] = json!(plan);
            } else {
                result["groups"] = json!(groups);
            }
        }
        result["widths"] = json!(widths);
        Some(result)
    }
}

// Compare raw run counts before splitting punctuation. Each column is
// either shared by all variants or carries their individual numeric runs.
fn column_layout(blocks: &[Value], order: &[Value], width: usize) -> Option<()> {
    let mut previous = None;
    for column in 0..width {
        let first = order[column].as_u64()?;
        let mut shared = true;
        let mut length = None;
        for slot in order[column..].iter().step_by(width) {
            let index = slot.as_u64()?;
            let size = blocks.get(usize::try_from(index).ok()?)?.as_array()?.len();
            if size == 0 || length.is_some_and(|n| n != size) {
                return None;
            }
            length = Some(size);
            shared &= index == first;
        }
        if previous == Some(shared) {
            return None;
        }
        previous = Some(shared);
    }
    Some(())
}

fn part_groups(count: usize) -> Vec<Vec<usize>> {
    let mut groups = Vec::with_capacity(count + 2);
    groups.push((0..count).map(|i| 3 * i).collect());
    groups.extend((0..count).map(|i| vec![3 * i + 1]));
    groups.push((0..count).map(|i| 3 * i + 2).collect());
    groups
}

// Restore field or prefix/middle/suffix order without expanding the rejected
// token list once per occurrence of a shared field.
fn rejected_fields(
    groups: &[Vec<usize>],
    rejected: &[Value],
    count: usize,
    width: usize,
) -> Option<Vec<Vec<usize>>> {
    let mut fields = vec![vec![None; width]; count];
    for (slot, positions) in groups.iter().enumerate() {
        if !rejected.get(slot)?.as_array()?.is_empty() {
            for &index in positions {
                fields.get_mut(index / width)?[index % width] = Some(slot);
            }
        }
    }
    Some(
        fields
            .into_iter()
            .map(|row| row.into_iter().flatten().collect())
            .collect(),
    )
}

fn claim_groups(order: &[Value], size: usize) -> Option<Vec<Vec<usize>>> {
    let mut groups = Vec::with_capacity(size);
    for (index, slot) in order.iter().enumerate() {
        let slot = usize::try_from(slot.as_u64()?).ok()?;
        if slot == groups.len() && slot < size {
            groups.push(Vec::new());
        }
        groups.get_mut(slot)?.push(index);
    }
    (groups.len() == size).then_some(groups)
}

#[cfg(test)]
mod tests {
    use super::super::probe;
    use serde_json::json;

    #[test]
    fn shared_parts_require_the_exact_versioned_envelope() {
        let op = "marketing-copy-claims";
        let request = json!({"version":8, "verified":["7"],
            "claims":{"parts":[["7"],["1"],["2"],[]]},
            "fields":vec![[1,1,-1,-1,-1,-1,-1,-1];2]});
        let result = probe(op, &request).unwrap();
        assert_eq!(result["rejected_fields"], json!([[1], [2]]));
        for key in ["version", "fields", "claims", "verified"] {
            let mut missing = request.clone();
            missing.as_object_mut().unwrap().remove(key);
            assert!(probe(op, &missing).is_none());
        }
        for wrong in [
            json!(2),
            json!(7),
            json!(9),
            json!(true),
            json!("8"),
            json!(8.0),
        ] {
            let mut input = request.clone();
            input["version"] = wrong;
            assert!(probe(op, &input).is_none());
        }
        let mut extra = request;
        extra["unexpected"] = json!([]);
        assert!(probe(op, &extra).is_none());
    }

    #[test]
    fn shared_ends_segment_once_and_bind_rejections_in_message_order() {
        let op = "marketing-copy-claims";
        let mut data = json!({"version":8, "verified":["١٢٣٤","5"],
            "claims":{"parts":[["١,٢٣٤","7"],["5"],["1.2.3"],["7"]]},
            "fields":[[1,1,-1,-1,-1,-1,-1,-1],[1,0,-1,-1,-1,-1,-1,-1]]});
        assert_eq!(
            probe(op, &data).unwrap(),
            json!({
                "issues":[0,2],"widths":[[5,1],[1],[3,1],[1]],
                "rejected":[[1],[],[0,1],[0]],"rejected_fields":[[0,3],[0,2,3]]
            })
        );
        data["verified"] = json!(vec!["5"; 4342]);
        assert!(probe(op, &data).is_some());
        data["verified"] = json!(vec!["5"; 4343]);
        assert!(probe(op, &data).is_none());
        data["verified"] = json!([]);
        for bad in [
            json!([[], ["1"], ["2"], []]),
            json!([["1"], ["2"], []]),
            json!([["1"], [true], [], []]),
        ] {
            data["claims"]["parts"] = bad;
            assert!(probe(op, &data).is_none());
        }
    }

    #[test]
    fn interleaved_columns_validate_raw_shape_and_replay_every_rejection() {
        let op = "marketing-copy-claims";
        let mut data = json!({"version":9, "verified":["١٢٣٤", "1.2"],
            "claims":{"blocks":[["7"],["100"],["١,٢٣٤","1.2.3"],["500"],["101"],["501"]],
                      "order":[0,1,2,3,0,0,4,2,5,0]},
            "fields":[[1,0,-1,-1,-1,-1,-1,-1],[1,1,-1,-1,-1,-1,-1,-1]]});
        assert_eq!(
            probe(op, &data).unwrap(),
            json!({
                "issues":[2,0],"widths":[[1],[3],[5,3,1],[3],[3],[3]],
                "rejected":[[0],[0],[2],[0],[0],[0]],"rejected_fields":[[0,1,2,3,0],[0,4,2,5,0]]
            })
        );
        for bad in [
            json!([0, 1, 2, 3, 0, 0, 4, 2, 5]),
            json!([0, 1, 2, 3, 0, 0, 4, 2, 5, true]),
            json!([0, 1, 2, 3, 0, 0, 1, 2, 4, 5]),
            json!([0, 1, 2, 3, 0, 0, 5, 2, 4, 0]),
        ] {
            let mut broken = data.clone();
            broken["claims"]["order"] = bad;
            assert!(probe(op, &broken).is_none());
        }
        for bad in [json!([]), json!(["102", "103"])] {
            let mut broken = data.clone();
            broken["claims"]["blocks"][4] = bad;
            assert!(probe(op, &broken).is_none());
        }
        data["verified"] = json!(vec!["7"; 4334]);
        assert!(probe(op, &data).is_some());
        data["verified"] = json!(vec!["7"; 4335]);
        assert!(probe(op, &data).is_none());
    }

    #[test]
    fn numeric_bodies_between_variable_ends_use_existing_field_plans() {
        let op = "marketing-copy-claims";
        let templates = json!([
            ["100"],
            ["١,٢٣٤", "1.2.3", "7"],
            ["500"],
            ["101", "801"],
            ["501"]
        ]);
        let mut input = json!({"version":7,"verified":["١٢٣٤","1.2",null],
            "claims":{"templates":templates,"order":[0,1,2,3,1,4]},
            "fields":[[1,1,-1,-1,-1,-1,-1,-1],[1,0,-1,-1,-1,-1,-1,-1]]});
        assert_eq!(
            probe(op, &input).unwrap(),
            json!({
                "issues":[0,2],"widths":[[3],[5,3,1,1],[3],[3,3],[3]],
                "rejected":[[0],[2,3],[0],[0,1],[0]],"rejected_fields":[[0,1,2],[3,1,4]]
            })
        );
        // Six references and nine segmented tokens, even though only eight
        // raw runs were transmitted.
        input["verified"] = json!(vec!["7"; 4337]);
        assert!(probe(op, &input).is_some());
        input["verified"] = json!(vec!["7"; 4338]);
        assert!(probe(op, &input).is_none());
    }

    #[test]
    fn field_rejections_preserve_order_repeats_and_distinct_variant_masks() {
        let op = "marketing-copy-claims";
        let mut data = json!({"version":7,"verified":["١٢٣٤"],
            "claims":{"templates":[["7"],["١,٢٣٤","8"],["١,٢٣٤"]],"order":[0,1,0,2,1,0]},
            "fields":[[1,1,-1,-1,-1,-1,-1,-1],[1,1,0,-1,-1,-1,-1,-1]]});
        assert_eq!(
            probe(op, &data).unwrap(),
            json!({
                "issues":[0,4],"widths":[[1],[5,1],[5]],"rejected":[[0],[1],[]],
                "rejected_fields":[[0,1,0],[1,0]]
            })
        );
        for order in [
            json!([0, 1]),
            json!([0, 1, 0, 2, 1, false]),
            json!([0, 1, 0, 1, 1, 0]),
            json!([0, 2, 1, 2, 1, 0]),
        ] {
            let mut bad = data.clone();
            bad["claims"]["order"] = order;
            assert!(probe(op, &bad).is_none());
        }
        data["verified"] = json!(vec!["7"; 4342]);
        assert!(probe(op, &data).is_some());
        data["verified"] = json!(vec!["7"; 4343]);
        assert!(probe(op, &data).is_none());
    }

    #[test]
    fn template_groups_keep_masks_separate_and_charge_positions_before_segmentation() {
        let op = "marketing-copy-claims";
        let mut data = json!({"version":6,"verified":["١٢٣٤",null],
            "claims":{"templates":[["١,٢٣٤","7","7"],["1.2.3"]],"order":[0,1,0]},
            "fields":[[9,3,-1,-1,-1,-1,-1,-1],[5,3,-1,-1,-1,-1,-1,-1],[9,0,2,-1,-1,-1,-1,-1]]});
        assert_eq!(
            probe(op, &data).unwrap(),
            json!({"issues":[0,0,6],"widths":[[5,1,1],[3,1]],
            "rejected":[[1,2],[0,1]],"groups":[[0,2],[1]]})
        );
        for order in [
            json!([1, 0, 1]),
            json!([0, 1]),
            json!([0, 0, 0]),
            json!([0, true, 0]),
            json!([0, 1, 2]),
        ] {
            let mut bad = data.clone();
            bad["claims"]["order"] = order;
            assert!(probe(op, &bad).is_none());
        }
        data["verified"] = json!(vec!["7"; 4344]);
        assert!(probe(op, &data).is_some());
        data["verified"] = json!(vec!["7"; 4345]);
        assert!(probe(op, &data).is_none());
    }

    #[test]
    fn raw_series_and_legacy_groups_share_the_same_checked_stream() {
        let raw = ["١٢"; 13].join(".");
        let mut groups = vec!["١٢."; 12];
        groups.push("١٢");
        let op = "marketing-copy-claims";
        let mut data = json!({"version":5,"verified":["١٢.١٢"],"claims":[[raw]],
            "fields":[[38,3,-1,-1,-1,-1,-1,-1]]});
        let expected = json!({"issues":[0],"rejected":[[6]],"widths":[[5,5,5,5,5,5,2]]});
        assert_eq!(probe(op, &data).unwrap(), expected);
        data["verified"] = json!(vec!["١٢.١٢"; 4340]);
        assert!(probe(op, &data).is_none());
        data["claims"] = json!([[groups]]);
        assert!(probe(op, &data).is_none());
        data["verified"] = json!(["١٢.١٢"]);
        assert_eq!(probe(op, &data).unwrap(), expected);
        for tail in ["", "²", "1..2", "1,", "123456789012345678901234567890123"] {
            data["claims"] = json!([[format!("{raw}.{tail}")]]);
            assert!(probe(op, &data).is_none());
        }
    }

    #[test]
    fn dense_numeric_table_counts_expanded_tokens_and_refuses_the_last_excess_group() {
        let op = "marketing-profile-ledger";
        let ledger = json!({"defaults":["8"],"runs":[format!("{}٣","7,".repeat(4096))]});
        assert!(probe(op, &ledger).is_none());
        let mut data = json!({"version":7,"prefixes":".|","url_masks":"",
            "markers":[true,true,false,false,false,false,false,false,true,false,false],
            "evidence":vec![false;12],"ledger":ledger});
        let result = probe(op, &data).unwrap();
        assert_eq!(result["selected"], json!([1, 0, 4097]));
        assert_eq!(result["widths"], json!(vec![1; 4097]));
        assert_eq!(result["signals"][0], true);
        data["ledger"]["runs"] = json!([format!("{}٣", "7,".repeat(16384))]);
        assert!(probe(op, &data).is_none());
    }

    #[test]
    fn grouped_series_crosses_decimal_and_thousands_boundaries_in_both_consumers() {
        let mut parts = ["1,", "234.", "50,", "٦٧,"].repeat(5);
        *parts.last_mut().unwrap() = "٦٧";
        let widths = [8, 2].repeat(5);
        let ledger = json!({"defaults":["1234.50"], "runs":[parts]});
        assert_eq!(
            probe("marketing-profile-ledger", &ledger).unwrap(),
            json!({"selected":[0,2],"widths":widths})
        );
        let mut copy = json!({"version":5,"verified":["1234.50"],"claims":[[parts]],
            "fields":[[60,3,-1,-1,-1,-1,-1,-1]]});
        assert_eq!(
            probe("marketing-copy-claims", &copy).unwrap(),
            json!({"issues":[0],"rejected":[[1,3,5,7,9]],"widths":[widths]})
        );
        copy["verified"] = json!(vec!["0"; 4333]);
        assert!(probe("marketing-copy-claims", &copy).is_none());
        for bad in [
            json!([]),
            json!(["1,", ""]),
            json!(["1", "2"]),
            json!(["1.", "2,"]),
            json!(["1,", "²"]),
            json!(["1,", false]),
            json!(["1,", "2,3"]),
            json!(["1".repeat(30) + ",", "000"]),
        ] {
            let payload = json!({"defaults":["1"],"runs":[bad]});
            assert!(probe("marketing-profile-ledger", &payload).is_none());
        }
    }

    #[test]
    fn ranks_expanded_occurrences_and_uses_distinct_numbers_for_table_evidence() {
        let op = "marketing-profile-ledger";
        let ledger = json!({"defaults":["8"],"runs":["1.23.٤,567","8,9","1.23.٤,567"]});
        let ranked = probe(op, &ledger).unwrap();
        assert_eq!(ranked, json!({"selected":[1,0,4,2],"widths":[4,5,1,1,4,5]}));
        let mut request = json!({"version":6,"prefixes":".|","url_masks":[],
            "markers":[true,true,false,false,false,false,false,false,false,false,false],
            "evidence":vec![false;12],"ledger":ledger});
        let result = probe(op, &request).unwrap();
        assert_eq!(result["signals"][0], true);
        assert_eq!(result["widths"], ranked["widths"]);
        assert_eq!(result["selected"], ranked["selected"]);
        request["ledger"]["runs"] = json!(["8,8,9"]);
        assert_eq!(probe(op, &request).unwrap()["signals"][0], false);
    }

    #[test]
    fn enforces_ledger_capacity_after_splitting_and_rejects_mixed_formats() {
        let op = "marketing-profile-ledger";
        let ledger = json!({"defaults":["8"],"runs":vec!["1,2";2049]});
        assert!(probe(op, &ledger).is_none());
        assert!(probe(op, &json!({"defaults":["8"],"tokens":["1"],"runs":["2"]})).is_none());
        assert!(probe(op, &json!({"defaults":["8"],"runs":["1x2"]})).is_none());
    }

    #[test]
    fn greedily_groups_before_fraction_and_preserves_unicode_positions() {
        let request = json!({"version":5,"verified":["1234.50","3","١٢٣٤",null],
            "fields":[[30,2,-1,-1,-1,-1,-1,-1],[20,0,-1,-1,-1,-1,-1,-1]],
            "claims":[["1,234.50,٦٧","1.2.3","١,٢٣٤"],["3,12,345","3,12,345"]]});
        assert_eq!(
            probe("marketing-copy-claims", &request),
            Some(json!({
                "issues":[0,2],"rejected":[[1,2],[1,3]],"widths":[[8,2,3,1,5],[1,6,1,6]]
            }))
        );
    }

    #[test]
    fn refuses_non_numeric_runs_and_excess_occurrences_after_splitting() {
        let mut input = json!({"version":5,"verified":[],
            "fields":[[10,1,-1,-1,-1,-1,-1,-1]],"claims":[[]]});
        for bad in ["", ".1", "3.", "3..4", "3,²", "3x", "3-4"] {
            input["claims"] = json!([[bad]]);
            assert!(probe("marketing-copy-claims", &input).is_none());
        }
        input["claims"] = json!([["1,2"]]);
        input["verified"] = json!(vec!["1"; 4351]);
        assert!(probe("marketing-copy-claims", &input).is_none());
    }
}
