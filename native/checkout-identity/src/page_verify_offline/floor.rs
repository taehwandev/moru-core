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
                        .join("; ")
                        .chars()
                        .take(400)
                        .collect(),
                )
            })?;
        }
        if evidence.has_primary_action
            && evidence.has_secondary_controls
            && evidence.steps.len() > 1
            && evidence.steps.iter().any(|step| {
                ["text", "shotHash"].iter().any(|key| {
                    step.get(*key)
                        .is_some_and(|value| !value.is_null() && !value.is_string())
                })
            })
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
    for item in items {
        if ids.contains(&item.get("id")?.as_str()?) {
            failures.push(verdict(item, "fail", reason()?));
        }
    }
    Some(())
}
