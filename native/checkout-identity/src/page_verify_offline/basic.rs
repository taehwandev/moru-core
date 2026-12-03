use super::{verdict, Row};
use std::collections::HashMap;

pub(crate) fn basic_results(
    items: &[Row],
    observer_error: Option<&str>,
    has_primary_action: bool,
    failures: &[Row],
) -> Option<Vec<Row>> {
    if let Some(error) = observer_error.filter(|error| !error.is_empty()) {
        return Some(
            items
                .iter()
                .map(|item| verdict(item, "unobserved", format!("observer failed: {error}")))
                .collect(),
        );
    }

    let mut by_id = HashMap::new();
    for failure in failures {
        by_id.insert(failure.get("id")?.as_str()?, failure);
    }
    items
        .iter()
        .map(|item| {
            let id = item.get("id")?.as_str()?;
            Some(match by_id.get(id) {
                Some(failure) => (**failure).clone(),
                None if id == "action-responds" && !has_primary_action => {
                    verdict(item, "unobserved", "no main action was found to use".into())
                }
                None => verdict(item, "pass", "no basic problem observed".into()),
            })
        })
        .collect()
}
