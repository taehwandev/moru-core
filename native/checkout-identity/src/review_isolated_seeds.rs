//! owner: isolated seeds in review snapshot matching;
//! allowed imports: parent block type and edge extension, standard collections;
//! forbidden imports: structural decisions, filesystem, execution and writes;
//! callers/tests: CompletionProcess review snapshots and DisplayChangeTests;
//! verification: ordered ties, filtered prefixes, crossing repeats and exhausted work.
use super::{Blocks, StructureMoveMatching};
use std::collections::{HashMap, HashSet};

fn isolated(old: &[&str], new: &[&str], index: &HashMap<&str, Vec<usize>>) -> bool {
    let mut pairs = HashSet::new();
    for (i, pair) in old.windows(2).enumerate() {
        if index.contains_key(pair[0]) && index.contains_key(pair[1]) {
            if new.get(i..i + 2) == Some(pair) {
                return false;
            }
            pairs.insert((pair[0], pair[1]));
        }
    }
    pairs.is_empty()
        || !new
            .windows(2)
            .any(|pair| pairs.contains(&(pair[0], pair[1])))
}

fn prefix(old: &[&str], new: &[&str], bounds: (usize, usize, usize, usize), blocks: &mut Blocks) {
    let (a, b, size) =
        StructureMoveMatching::extend_seed(old, new, bounds, (bounds.0, bounds.2, 0));
    if size > 0 {
        blocks.push((a, b, size));
    }
}

// Without a common indexed pair every nonempty seed ties at width one.
// Choosing the earliest old row and then the earliest available new row
// leaves a seedless left window. It can contribute only its common prefix,
// including popular rows excluded from the display index.
pub(super) fn collect(
    old: &[&str],
    new: &[&str],
    index: &HashMap<&str, Vec<usize>>,
    budget: &mut usize,
) -> Option<Blocks> {
    // Bound the adjacency proof, monotone cursors and disjoint extensions.
    let cost = old.len().checked_add(new.len())?.checked_mul(3)?;
    let remaining = budget.checked_sub(cost)?;
    if !isolated(old, new, index) {
        return None;
    }
    *budget = remaining;
    let mut offsets = HashMap::new();
    let (mut left, mut right) = (0, 0);
    let mut blocks = Vec::new();
    for (i, &line) in old.iter().enumerate() {
        if i < left {
            continue;
        }
        let Some(hits) = index.get(line) else {
            continue;
        };
        let cursor = offsets.entry(line).or_insert(0usize);
        while hits.get(*cursor).is_some_and(|&j| j < right) {
            *cursor += 1;
        }
        let Some(&j) = hits.get(*cursor) else {
            continue;
        };
        let (a, b, size) = StructureMoveMatching::extend_seed(
            old,
            new,
            (left, old.len(), right, new.len()),
            (i, j, 1),
        );
        prefix(old, new, (left, a, right, b), &mut blocks);
        blocks.push((a, b, size));
        (left, right) = (a + size, b + size);
    }
    prefix(old, new, (left, old.len(), right, new.len()), &mut blocks);
    Some(blocks)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn crossing_ties_exceed_the_repeated_window_budget_but_keep_first_offsets() {
        let names: Vec<_> = (0..150).map(|i| i.to_string()).collect();
        let mut old = Vec::new();
        let mut new = Vec::new();
        for i in 0..1500 {
            old.extend([names[i % 150].as_str(), "old"]);
            new.extend([names[(i + 1) % 150].as_str(), "new"]);
        }
        let compare = super::super::super::CompletionProcess::review_snapshot_blocks;
        assert!(compare(&old, &new, false, false).is_none());
        let (blocks, exact) = compare(&old, &new, true, true).unwrap();
        assert_eq!(
            blocks,
            (0..1351)
                .map(|i| (2 * i, 2 * i + 298, 1))
                .collect::<Blocks>()
        );
        assert_eq!(exact, Some(blocks));
    }

    #[test]
    fn filtered_gaps_and_adjacent_seeds_keep_the_original_window_rules() {
        let old = ["p", "a", "p", "x", "p", "old", "p"];
        let new = ["p", "b", "p", "x", "p", "new", "p"];
        let mut index = StructureMoveMatching::positions(&new);
        let mut budget = 100;
        assert!(collect(&old, &new, &index, &mut budget).is_none());
        assert_eq!(budget, 100);
        index.remove("p");
        assert_eq!(
            collect(&old, &new, &index, &mut budget),
            Some(vec![(0, 0, 1), (2, 2, 3)])
        );
        let mut short = 1;
        assert!(collect(&old, &new, &index, &mut short).is_none());
        assert_eq!(short, 1);
    }
}
