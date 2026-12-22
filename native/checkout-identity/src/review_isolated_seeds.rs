//! owner: earliest indexed seeds with provable maximum width in review snapshot matching;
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

// An indexed seed cannot cross a missing or filtered spelling on either
// side. Record the run here and the longest run anywhere in this suffix.
fn suffix_widths(rows: &[&str], eligible: impl Fn(&str) -> bool) -> Vec<(usize, usize)> {
    let mut widths = vec![(0, 0); rows.len()];
    let (mut run, mut longest) = (0, 0);
    for (i, line) in rows.iter().enumerate().rev() {
        run = if eligible(line) { run + 1 } else { 0 };
        longest = longest.max(run);
        widths[i] = (run, longest);
    }
    widths
}

// The earliest old row with a remaining hit must start a maximum seed.
// Otherwise leave the entire comparison to the general matcher. After a
// proven match the seedless left window contributes only its common prefix,
// including popular rows excluded from the display index.
pub(super) fn collect(
    old: &[&str],
    new: &[&str],
    index: &HashMap<&str, Vec<usize>>,
    budget: &mut usize,
) -> Option<Blocks> {
    // Bound the adjacency proof, monotone cursors and disjoint extensions.
    let size = old.len().checked_add(new.len())?;
    let mut remaining = budget.checked_sub(size.checked_mul(3)?)?;
    // Without a common indexed pair every nonempty seed ties at width one.
    let widths = if isolated(old, new, index) {
        None
    } else {
        remaining = remaining.checked_sub(old.len())?.checked_sub(size)?;
        let previous: HashSet<_> = old.iter().copied().collect();
        Some((
            suffix_widths(old, |s| index.contains_key(s)),
            suffix_widths(new, |s| previous.contains(s) && index.contains_key(s)),
        ))
    };
    let mut comparisons = size;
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
        if *cursor == hits.len() {
            continue;
        }
        let width = if let Some((before, after)) = &widths {
            // Insertions can split an otherwise unbroken old file. Only
            // accept an actual match reaching the tighter of both bounds.
            let (run, longest) = before[i];
            let bound = longest.min(after.get(right)?.1);
            if bound == 0 || run < bound {
                return None;
            }
            bound
        } else {
            1
        };
        // Earlier new starts can share just the first line. Charge each
        // full comparison and stop before retries become quadratic.
        let j = loop {
            let &j = hits.get(*cursor)?;
            if width == 1 {
                break j;
            }
            comparisons = comparisons.checked_sub(width)?;
            remaining = remaining.checked_sub(width)?;
            if new.get(j..j + width) == Some(&old[i..i + width]) {
                break j;
            }
            *cursor += 1;
        };
        let (a, b, size) = StructureMoveMatching::extend_seed(
            old,
            new,
            (left, old.len(), right, new.len()),
            (i, j, width),
        );
        prefix(old, new, (left, a, right, b), &mut blocks);
        blocks.push((a, b, size));
        (left, right) = (a + size, b + size);
    }
    prefix(old, new, (left, old.len(), right, new.len()), &mut blocks);
    *budget = remaining;
    Some(blocks)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rotated_runs_separated_only_by_insertions_keep_the_earliest_full_pair() {
        let names: Vec<_> = (0..300).map(|i| i.to_string()).collect();
        let mut old = Vec::new();
        let mut new = Vec::new();
        for i in 0..1200 {
            let (a, b) = (i % 150, (i + 1) % 150);
            old.extend([names[a].as_str(), names[a + 150].as_str()]);
            new.extend([names[b].as_str(), names[b + 150].as_str(), "added"]);
        }
        let compare = super::super::super::CompletionProcess::review_snapshot_blocks;
        assert!(compare(&old, &new, true, false).is_none());
        let expected = (0..1051)
            .map(|i| (2 * i, 3 * i + 447, 2))
            .collect::<Blocks>();
        let (display, exact) = compare(&old, &new, true, true).unwrap();
        assert_eq!(display, expected);
        assert_eq!(exact, Some(expected));

        // Both sides have a long enough run, but their order differs.
        let new = ["a", "x", "added", "a", "c", "added", "b"];
        let index = StructureMoveMatching::positions(&new);
        let mut budget = 100;
        assert!(collect(&["a", "b", "a", "c"], &new, &index, &mut budget).is_none());
        assert_eq!(budget, 100);
    }

    #[test]
    fn crossed_pairs_keep_each_first_full_match_and_decline_partial_prefixes() {
        let names: Vec<_> = (0..300).map(|i| i.to_string()).collect();
        let mut old = Vec::new();
        let mut new = Vec::new();
        for i in 0..1200 {
            let (a, b) = (i % 150, (i + 1) % 150);
            old.extend([names[a].as_str(), names[a + 150].as_str(), "old"]);
            new.extend([names[b].as_str(), names[b + 150].as_str(), "new"]);
        }
        let compare = super::super::super::CompletionProcess::review_snapshot_blocks;
        assert!(compare(&old, &new, true, false).is_none());
        let (display, exact) = compare(&old, &new, true, true).unwrap();
        let expected = (0..1051)
            .map(|i| (3 * i, 3 * i + 447, 2))
            .collect::<Blocks>();
        assert_eq!(display, expected);
        assert_eq!(exact, Some(expected));

        let new = ["p", "x", "gap", "p", "y", "gap", "x"];
        let index = StructureMoveMatching::positions(&new);
        let mut budget = 100;
        assert_eq!(
            collect(&["p", "y", "old", "x"], &new, &index, &mut budget),
            Some(vec![(0, 3, 2), (3, 6, 1)])
        );
        let mut budget = 100;
        let before = budget;
        for old in [["x", "old", "p", "y", "old"], ["p", "p", "old", "p", "y"]] {
            assert!(collect(&old, &new, &index, &mut budget).is_none());
            assert_eq!(budget, before);
        }
    }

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
