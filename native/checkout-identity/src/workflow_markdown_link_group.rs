//! owner: bounded Markdown link group projection.
//! allowed imports: parent local target classifier and std. forbidden imports: I/O and path resolution.
//! callers/tests: Markdown validation, standalone local targets and test_workflow_validate.
//! verification: count and Unicode limits, raw labels, fragments and URI omission.

pub(crate) fn project<'a, T>(
    links: impl ExactSizeIterator<Item = Option<&'a str>>,
    mut emit: impl FnMut(&'a str, Option<&'a str>) -> T,
) -> Option<Vec<T>> {
    if links.len() > 256 {
        return None;
    }
    let mut remaining = 8192usize;
    let mut targets = Vec::with_capacity(links.len());
    for link in links {
        let raw = link?;
        remaining = remaining.checked_sub(raw.chars().take(remaining + 1).count())?;
        targets.push(emit(raw, super::local_target(raw)));
    }
    Some(targets)
}
