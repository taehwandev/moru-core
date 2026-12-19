use super::{verdict, Row};

pub(crate) struct FloorEvidence<'a> {
    pub(crate) steps: &'a [Row],
    pub(crate) first_console_error: Option<&'a str>,
    pub(crate) invisible_blockers: &'a [String],
    pub(crate) has_primary_action: bool,
    pub(crate) has_secondary_controls: bool,
}

impl FloorEvidence<'_> {
    pub(crate) fn floor_results(&self, items: &[Row]) -> Option<Vec<Row>> {
        let evidence = self;
        let mut failures = Vec::new();
        if let (Some(error), Some(last)) = (evidence.first_console_error, evidence.steps.last()) {
            append_failures(
                items,
                &mut failures,
                &["loads-clean", "no-console-errors"],
                || {
                    Some(format!(
                        "{}: console error {}",
                        last.get("label")?.as_str()?,
                        error.chars().take(160).collect::<String>()
                    ))
                },
            )?;
        }
        if !evidence.invisible_blockers.is_empty() {
            append_failures(items, &mut failures, &["input-reaches-controls"], || {
                Some(
                    evidence
                        .invisible_blockers
                        .iter()
                        .enumerate()
                        .flat_map(|(i, text)| {
                            let separator = if i == 0 { "" } else { "; " };
                            separator.chars().chain(text.chars())
                        })
                        .take(400)
                        .collect(),
                )
            })?;
        }
        if (evidence.steps.len() > 1024
            || (evidence.has_primary_action
                && evidence.has_secondary_controls
                && evidence.steps.len() > 1))
            && !valid_frames(evidence.steps)
        {
            return None;
        }
        if let [first, rest @ .., last] = evidence.steps {
            if evidence.has_primary_action
                && evidence.has_secondary_controls
                && rest.iter().chain(std::iter::once(last)).all(|step| {
                    ["text", "shotHash"].iter().all(|key| {
                        step.get(*key).unwrap_or(&serde_json::Value::Null)
                            == first.get(*key).unwrap_or(&serde_json::Value::Null)
                    })
                })
            {
                append_failures(items, &mut failures, &["action-responds"], || {
                    Some(format!(
                    "{}: neither the page text nor the picture changed after the main action was used twice",
                    last.get("label")?.as_str()?
                ))
                })?;
            }
        }
        Some(failures)
    }
}

fn append_failures(
    items: &[Row],
    failures: &mut Vec<Row>,
    ids: &[&str],
    reason: impl Fn() -> Option<String>,
) -> Option<()> {
    // The two console checks share one bounded message. Unrequested
    // checks must not require a label or construct a reason.
    let start = failures.len();
    for item in items {
        if ids.contains(&item.get("id")?.as_str()?) {
            let message = match failures.get(start) {
                Some(first) => first.get("reason")?.as_str()?.to_owned(),
                None => reason()?,
            };
            failures.push(verdict(item, "fail", message));
        }
    }
    Some(())
}

// Legacy rows carry text and screenshot hashes. Compact rows instead carry
// the first recording index for each value, independently in both columns.
fn valid_frames(steps: &[Row]) -> bool {
    let keys = ["text", "shotHash"];
    if steps
        .first()
        .and_then(|row| row.get("text"))
        .is_some_and(|v| v.is_number())
    {
        return steps.len() <= 4096
            && steps.iter().enumerate().all(|(index, row)| {
                if steps.len() > 1024
                    && row.len()
                        != 2 + usize::from(index + 1 == steps.len() && row.contains_key("label"))
                {
                    return false;
                }
                keys.iter().all(|key| {
                    let Some(first) = row.get(*key).and_then(|value| value.as_u64()) else {
                        return false;
                    };
                    first <= index as u64 && steps[first as usize].get(*key) == row.get(*key)
                })
            });
    }
    steps.len() <= 1024
        && steps.iter().all(|row| {
            keys.iter()
                .all(|key| row.get(*key).is_none_or(|v| v.is_null() || v.is_string()))
        })
}

#[test]
fn long_histories_only_admit_bounded_frame_references() {
    use serde_json::json;
    let frame = json!({"text":0,"shotHash":0}).as_object().unwrap().clone();
    let mut steps = vec![frame; 4096];
    assert!(valid_frames(&steps));
    steps[4095].insert("shotHash".into(), json!(4095));
    assert!(valid_frames(&steps));
    steps[4095].insert("shotHash".into(), json!(4096));
    assert!(!valid_frames(&steps));
    steps[4095].insert("shotHash".into(), json!(0));
    steps.push(steps[0].clone());
    assert!(!valid_frames(&steps));
}

#[test]
fn compact_frames_check_both_columns_and_reject_forward_or_indirect_references() {
    use serde_json::json;
    let mut input = json!({
        "items":[{"id":"action-responds"}],
        "steps":[{"text":0,"shotHash":0},{"text":0,"shotHash":0},{"text":0,"shotHash":0,"label":"end"}],
        "first_console_error":null,"invisible_blockers":[],
        "has_primary_action":true,"has_secondary_controls":true
    });
    let op = "page-verify-floor-results";
    assert_eq!(
        super::probe(op, &input).unwrap()["rows"][0]["verdict"],
        "fail"
    );
    for key in ["text", "shotHash"] {
        input["steps"][1][key] = json!(1);
        assert_eq!(super::probe(op, &input).unwrap()["rows"], json!([]));
        input["steps"][1][key] = json!(2);
        assert!(super::probe(op, &input).is_none());
        input["steps"][1][key] = json!(0);
        input["steps"][2][key] = json!(1);
        assert!(super::probe(op, &input).is_none());
        input["steps"][2][key] = json!(0);
    }
}
