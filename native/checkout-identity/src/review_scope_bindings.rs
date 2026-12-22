//! owner: review scope binding membership; allowed imports: parent syntax decoder, std and serde_json;
//! forbidden imports: filesystem, execution, authority and policy;
//! callers/tests: ReviewPacketContractsPlan and ContractTests;
//! verification: local shadowing, first visible uses and invalid excluded scopes.
use super::ReviewPacketContractsPlan;
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::ops::Range;

pub(super) enum ScopeBindings<'a, 'table> {
    Names(HashSet<&'a str>),
    Intervals(&'table HashMap<&'a str, usize>, Vec<Range<usize>>),
}

impl<'a, 'table> ScopeBindings<'a, 'table> {
    // One reverse index across all owners. Plain and counted scopes need
    // no index, including legacy requests with raw strings.
    pub(super) fn word_index(
        scopes: Option<&Value>,
        words: Option<&[&'a str]>,
    ) -> Option<HashMap<&'a str, usize>> {
        let mut slots = HashMap::new();
        if let Some(scopes) = scopes {
            if scopes
                .as_array()?
                .iter()
                .any(|s| s.get("binding_ranges").is_some())
            {
                for (i, &word) in words?.iter().enumerate() {
                    if slots.insert(word, i).is_some() {
                        return None;
                    }
                }
            }
        }
        Some(slots)
    }

    pub(super) fn parse(
        scope: &'a Value,
        words: Option<&[&'a str]>,
        slots: &'table HashMap<&'a str, usize>,
    ) -> Option<Self> {
        match (
            scope.get("bindings"),
            scope.get("binding_counts"),
            scope.get("binding_ranges"),
        ) {
            (Some(rows), None, None) => rows
                .as_array()?
                .iter()
                .map(|value| ReviewPacketContractsPlan::word(value, words))
                .collect::<Option<_>>()
                .map(Self::Names),
            (None, Some(rows), None) => {
                let mut names = HashSet::new();
                for row in rows.as_array()? {
                    let [key, count] = row.as_array()?.as_slice() else {
                        return None;
                    };
                    // Every positive count shadows the name in this scope.
                    // Never allocate or iterate according to its multiplicity.
                    let name = ReviewPacketContractsPlan::word(key, words)?;
                    if count.as_u64()? == 0 || name.is_empty() || !names.insert(name) {
                        return None;
                    }
                }
                (!names.is_empty()).then_some(Self::Names(names))
            }
            (None, None, Some(rows)) => {
                let mut intervals: Vec<Range<usize>> = Vec::new();
                for row in rows.as_array()? {
                    let [start, end] = row.as_array()?.as_slice() else {
                        return None;
                    };
                    let start = usize::try_from(start.as_u64()?).ok()?;
                    let end = usize::try_from(end.as_u64()?).ok()?;
                    if start >= end
                        || end > slots.len()
                        || intervals
                            .last()
                            .is_some_and(|previous| previous.end >= start)
                        || slots
                            .get("")
                            .is_some_and(|blank| (start..end).contains(blank))
                    {
                        return None;
                    }
                    intervals.push(start..end);
                }
                (!intervals.is_empty()).then_some(Self::Intervals(slots, intervals))
            }
            _ => None,
        }
    }

    pub(super) fn contains(&self, name: &str) -> bool {
        match self {
            Self::Names(names) => names.contains(name),
            Self::Intervals(slots, intervals) => slots.get(name).is_some_and(|slot| {
                let i = intervals.partition_point(|range| range.end <= *slot);
                intervals.get(i).is_some_and(|range| range.contains(slot))
            }),
        }
    }
}

#[test]
fn ranges_keep_scope_visibility_and_validate_even_ignored_owners() {
    use serde_json::json;
    let references = ReviewPacketContractsPlan::references;
    let input = json!({
        "scope_words":["X","Z","Y","W",""],
        "scope_pairs":[[0,4],[1,4],[2,4],[3,4]],
        "scope_sequences":[[0,1,2,3]],
        "scopes":[{"binding_ranges":[[0,2],[3,4]],"sequence":0},
                  {"binding_counts":[[1,9]],"sequence":0}]
    });
    assert_eq!(
        references(&input, &HashSet::new()).unwrap(),
        [("Y", ""), ("X", ""), ("W", "")]
    );
    let excluded = HashSet::from([0]);
    assert_eq!(
        references(&input, &excluded).unwrap(),
        [("X", ""), ("Y", ""), ("W", "")]
    );
    for bad in [
        json!([]),
        json!([[0, 0]]),
        json!([[2, 1]]),
        json!([[0, 2], [1, 3]]),
        json!([[0, 1], [1, 2]]),
        json!([[false, 2]]),
        json!([[3, 5]]),
        json!([[0, 6]]),
    ] {
        let mut broken = input.clone();
        broken["scopes"][0]["binding_ranges"] = bad;
        assert!(references(&broken, &excluded).is_none());
    }
    let mut broken = input.clone();
    broken["scope_words"][0] = json!("Z");
    assert!(references(&broken, &excluded).is_none());
    let mut mixed = input;
    mixed["scopes"][0]["bindings"] = json!([]);
    assert!(references(&mixed, &excluded).is_none());
}
