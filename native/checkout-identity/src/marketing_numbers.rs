//! owner: marketing numeric run segmentation; allowed imports: PythonText, JSON, claim verifier;
//! forbidden imports: providers, files, campaign prose; callers/tests: copy and profile ledgers;
//! verification: Unicode widths, ambiguous punctuation, expanded budget and rejection order.
use super::{copy_claims, PythonText};
use serde_json::{json, Value};

fn segment(
    run: &str,
    remaining: &mut usize,
    tokens: &mut Vec<Value>,
    widths: &mut Vec<usize>,
) -> Option<()> {
    if run.chars().nth(42).is_some() {
        return None;
    }
    let mut start = 0;
    let mut fraction = false;
    let mut parts = run.split([',', '.']);
    let first = parts.next()?;
    if first.is_empty() || !first.chars().all(PythonText::decimal) {
        return None;
    }
    let mut end = first.len();
    for part in parts {
        if part.is_empty() || !part.chars().all(PythonText::decimal) {
            return None;
        }
        let dot = run.as_bytes()[end] == b'.';
        if !fraction && (dot || part.chars().count() == 3) {
            fraction = dot;
        } else {
            push(&run[start..end], remaining, tokens, widths)?;
            start = end + 1;
            fraction = false;
        }
        end += 1 + part.len();
    }
    push(&run[start..], remaining, tokens, widths)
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
}

impl NumericRuns {
    pub(super) fn new(limit: usize) -> Self {
        Self { remaining: limit }
    }

    pub(super) fn expand(&mut self, runs: &Value) -> Option<(Vec<Value>, Vec<usize>)> {
        let mut tokens = Vec::new();
        let mut widths = Vec::new();
        for run in runs.as_array()? {
            segment(run.as_str()?, &mut self.remaining, &mut tokens, &mut widths)?;
        }
        Some((tokens, widths))
    }

    pub(super) fn check_copy(payload: &Value) -> Option<Value> {
        let verified = payload.get("verified")?.as_array()?;
        if verified.len() > 4351 {
            return None;
        }
        let mut batch = Self::new(4096);
        let mut rows = Vec::new();
        let mut widths = Vec::new();
        for runs in payload["claims"].as_array()? {
            let (tokens, sizes) = batch.expand(runs)?;
            rows.push(Value::Array(tokens));
            widths.push(sizes);
        }
        // Reuse exact membership, masked ledger handling and the shared frame
        // charge on the expanded occurrences, including wide grouped numbers.
        let mut result = copy_claims(&json!({
            "version":4, "claims":rows, "verified":verified
        }))?;
        result["widths"] = json!(widths);
        Some(result)
    }
}

#[cfg(test)]
mod tests {
    use super::super::probe;
    use serde_json::json;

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
