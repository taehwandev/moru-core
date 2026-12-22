//! owner: offline page failure line and message projection; allowed imports: typed JSON and verdict selection;
//! forbidden imports: rendering effects, browser, providers and local state;
//! callers/tests: feedback_text and remaining_text through failing_lines;
//! verification: distinct contradicted, unverified and unchecked output.

use serde_json::{json, Value};

pub(super) fn project(input: &super::Row) -> Option<Value> {
    let message = match (input.len(), input.get("message")) {
        (1, None) => None,
        (2, Some(mode)) => Some(mode.as_str()?),
        _ => return None,
    };
    if let Some(bases) = input.get("bases") {
        template(bases.as_array()?, message)
    } else {
        lines(input.get("results")?.as_array()?, message)
    }
}

// Each slot represents one local string. User text never enters the template,
// so even NULs in a claim or reason cannot change the field boundaries.
fn template(bases: &[Value], message: Option<&str>) -> Option<Value> {
    if !(1..=4096).contains(&bases.len()) {
        return None;
    }
    let mut failures = Vec::new();
    let mut unchecked = Vec::new();
    let mut blocking = false;
    for value in bases {
        let basis = match value {
            Value::Null => {
                blocking = true;
                None
            }
            Value::String(s) if s == "unchecked" => {
                unchecked.push("\0");
                continue;
            }
            Value::String(s) if s == "unverified" => Some("unverified"),
            _ => return None,
        };
        failures.push(failure_line(basis, "\0", "\0", "\0"));
    }
    match message {
        Some("retry" | "final") if !blocking => Some(json!({"text": ""})),
        Some(mode @ ("retry" | "final")) => {
            Some(json!({"text": render(&failures, &unchecked, mode)}))
        }
        None => Some(json!({"lines": failures, "unchecked": unchecked})),
        _ => None,
    }
}

fn failure_line(basis: Option<&str>, id: &str, claim: &str, reason: &str) -> String {
    if basis == Some("unverified") {
        format!("- {id}: {claim} Could not be confirmed ({reason}); report this as unverified rather than claiming it passed.")
    } else {
        format!("- {id}: {claim} Observed: {reason}")
    }
}

fn lines(results: &[Value], message: Option<&str>) -> Option<Value> {
    if let Some(mode) = message {
        if !matches!(mode, "retry" | "final") {
            return None;
        }
        if !super::blocking::flags(results)?
            .into_iter()
            .any(|blocking| blocking)
        {
            return Some(json!({"text": ""}));
        }
    }
    let mut lines = Vec::new();
    let mut unchecked = Vec::new();
    let mut remaining = 400_000usize;
    for (index, result) in results.iter().enumerate() {
        let row = result.as_object()?;
        if row.get("verdict")?.as_str()? != "fail" {
            continue;
        }
        let id = row.get("id")?.as_str()?;
        let basis = row.get("basis").and_then(Value::as_str);
        if basis == Some("unchecked") {
            unchecked.push(id);
            continue;
        }
        let claim = row.get("claim")?.as_str()?;
        let reason = match (row.get("reason"), row.get("reason_ref")) {
            (Some(value), None) => value.as_str()?,
            (None, Some(reference)) => {
                let position = usize::try_from(reference.as_u64()?).ok()?;
                let origin = results.get(..index)?.get(position)?;
                if origin.get("verdict")?.as_str()? != "fail"
                    || origin.get("basis").is_some_and(|v| v == "unchecked")
                {
                    return None;
                }
                let value = origin.get("reason")?.as_str()?;
                remaining = remaining.checked_sub(value.len())?;
                value
            }
            _ => return None,
        };
        lines.push(failure_line(basis, id, claim, reason));
    }
    if let Some(mode) = message {
        Some(json!({"text": render(&lines, &unchecked, mode)}))
    } else {
        Some(json!({"lines": lines, "unchecked": unchecked}))
    }
}

fn render(lines: &[String], unchecked: &[&str], mode: &str) -> String {
    let (head, skipped, end) = if mode == "retry" {
        (
            "An independent check of the finished page in a real browser, against criteria derived from the original request, found these items failing:\n",
            "Not checked yet because a basic check failed",
            "\nFix the cause of each failing item in the project, rebuild so the built output reflects the fix, and say in your final report what you changed and what you could not verify.",
        )
    } else {
        (
            "The independent check run after your fix still reports these items failing:\n",
            "Not checked because a basic check was still failing",
            "\nDo not call the page complete. State these plainly in your final report as not fixed, with what you tried and what you could not verify.",
        )
    };
    let mut body = lines.join("\n");
    if !unchecked.is_empty() {
        body.push_str(&format!("\n{skipped}: {}.", unchecked.join(", ")));
    }
    format!("{head}{body}{end}")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn template_matches_literal_layout_and_checks_every_basis() {
        let bases = [Value::Null, json!("unchecked"), json!("unverified")];
        let rows: Vec<_> = bases.iter().map(|basis| {
            json!({"id":"\0","verdict":"fail","basis":basis,"claim":"\0","reason":"\0"})
        }).collect();
        for mode in [None, Some("retry"), Some("final")] {
            assert_eq!(template(&bases, mode), lines(&rows, mode));
            assert_eq!(template(&bases[1..], mode), lines(&rows[1..], mode));
        }
        assert!(template(&bases, Some("other")).is_none());
        let mixed = json!({"bases": bases, "results": rows});
        assert!(project(mixed.as_object().unwrap()).is_none());
        let packet = json!({"bases": bases, "message": "final"});
        assert_eq!(
            project(packet.as_object().unwrap()),
            lines(&rows, Some("final"))
        );
        for invalid in [json!("pass"), json!(0), json!(false)] {
            assert!(template(&[json!("unchecked"), invalid], Some("final")).is_none());
        }
        assert!(template(&[], None).is_none());
        assert!(template(&vec![json!("unverified"); 4096], None).is_some());
        assert!(template(&vec![Value::Null; 4097], None).is_none());
    }

    #[test]
    fn reused_reason_keeps_independent_claims_and_rejects_chains() {
        let mut rows = vec![
            json!({"id":"a","verdict":"fail","claim":"A","reason":"shared"}),
            json!({"id":"b","verdict":"fail","claim":"B","reason_ref":0}),
            json!({"id":"c","verdict":"fail","claim":"C","reason_ref":0}),
        ];
        assert_eq!(
            lines(&rows, None).unwrap()["lines"][2],
            "- c: C Observed: shared"
        );
        for invalid in [json!(1), json!(2), json!(-1), json!(true)] {
            rows[2]["reason_ref"] = invalid;
            assert!(lines(&rows, None).is_none());
        }
    }

    #[test]
    fn renders_both_modes_only_when_evidence_blocks() {
        let unverified = json!({"id": "maybe", "verdict": "fail", "basis": "unverified"});
        assert_eq!(
            lines(&[unverified], Some("retry")),
            Some(json!({"text": ""}))
        );
        let rows = [
            json!({"id": "button", "verdict": "fail", "claim": "Button works", "reason": "blocked"}),
            json!({"id": "later", "verdict": "fail", "basis": "unchecked"}),
        ];
        for (mode, text) in [
            (
                "retry",
                "Not checked yet because a basic check failed: later.",
            ),
            (
                "final",
                "Not checked because a basic check was still failing: later.",
            ),
        ] {
            let result = lines(&rows, Some(mode)).unwrap();
            let output = result["text"].as_str().unwrap();
            assert!(output.contains("- button: Button works Observed: blocked"));
            assert!(output.contains(text));
        }
        assert_eq!(lines(&rows, Some("unknown")), None);
    }
}
