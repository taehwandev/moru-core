//! owner: exact matching for independent runs of shared review lines.
//! allowed imports: parent block matcher, std collections and ranges.
//! forbidden imports: Git, filesystem, policy and display filtering.
//! callers/tests: review_packet_diff and test_agent_review_packet_diff.
//! verification: longest match ties, partially consumed runs and Python parity.
use super::{paired_runs, Blocks};
use std::collections::HashMap;
use std::ops::Range;

fn uniform(lines: &[&str], runs: &[Range<usize>]) -> bool {
    let Some(first) = runs.first() else {
        return false;
    };
    let line = lines[first.start];
    runs.iter()
        .all(|r| lines[r.clone()].iter().all(|&s| s == line))
}

// Runs on each side are separated by rows absent from the other snapshot.
// If every multi-line run is identical in order, the first widest one
// wins on both sides. Each subproblem inherits the same property. Rows
// left between these anchors can match only at width one.
fn anchored_singles(
    old: &[&str],
    new: &[&str],
    left: &[Range<usize>],
    right: &[Range<usize>],
) -> Option<(Blocks, bool)> {
    let (mut a, mut b) = (0, 0);
    let mut blocks = Vec::new();
    while a < left.len() || b < right.len() {
        let (i, j) = (a, b);
        a += left[a..].iter().take_while(|r| r.len() == 1).count();
        b += right[b..].iter().take_while(|r| r.len() == 1).count();
        // Earliest old row wins, then its earliest unused new position.
        // Discard all earlier positions, even for other spellings.
        let mut hits: HashMap<&str, Vec<usize>> = HashMap::new();
        for r in right[j..b].iter().rev() {
            hits.entry(new[r.start]).or_default().push(r.start);
        }
        let mut next = 0;
        for r in &left[i..a] {
            if let Some(starts) = hits.get_mut(old[r.start]) {
                while let Some(pos) = starts.pop() {
                    if pos >= next {
                        blocks.push((r.start, pos, 1));
                        next = pos + 1;
                        break;
                    }
                }
            }
        }
        if a == left.len() && b == right.len() {
            break;
        }
        let (x, y) = (left.get(a)?, right.get(b)?);
        if old[x.clone()] != new[y.clone()] {
            return None;
        }
        blocks.push((x.start, y.start, x.len()));
        a += 1;
        b += 1;
    }
    let complete = blocks.len() == left.len() && blocks.len() == right.len();
    Some((blocks, complete))
}

// Project each old run onto every new run where any of its rows can match.
// Merge overlapping or reversed projections until both orders agree. Every
// right run has a partner, so the resulting intervals cover both inputs.
pub(super) fn independent_blocks(
    old: &[&str],
    new: &[&str],
    left: Vec<Range<usize>>,
    right: Vec<Range<usize>>,
) -> Option<(Blocks, bool)> {
    if uniform(old, &left) {
        return match_runs(left, right);
    }
    if let Some(matched) = anchored_singles(old, new, &left, &right) {
        return Some(matched);
    }
    if left.len() < 2 || right.len() < 2 {
        return None;
    }
    let mut occurrences = HashMap::new();
    for (j, run) in right.iter().enumerate() {
        for &line in &new[run.clone()] {
            occurrences.entry(line).or_insert(j..j + 1).end = j + 1;
        }
    }
    let mut groups: Vec<(Range<usize>, Range<usize>)> = Vec::new();
    for (i, run) in left.iter().enumerate() {
        let (mut start, mut lo, mut hi) = (i, right.len(), 0);
        for &line in &old[run.clone()] {
            let range = occurrences.get(line)?;
            lo = lo.min(range.start);
            hi = hi.max(range.end);
        }
        while groups.last().is_some_and(|(_, b)| b.end > lo) {
            let (a, b) = groups.pop()?;
            start = a.start;
            lo = lo.min(b.start);
            hi = hi.max(b.end);
        }
        groups.push((start..i + 1, lo..hi));
    }
    if groups.len() < 2 {
        return None;
    }

    // A longest match in one group cannot cut another group. Global ties
    // therefore leave each local earliest-match decision unchanged. Do not
    // publish a partial result if even one group has competing anchors.
    let mut blocks = Vec::new();
    let mut complete = true;
    for (a, b) in groups {
        let (a, b) = (&left[a], &right[b]);
        let (matches, covered) = if let Some(pair) = paired_runs(old, new, a, b) {
            pair
        } else if uniform(old, a) {
            // Every new row in this group also occurs on its old side.
            match_runs(a.to_vec(), b.to_vec())?
        } else {
            return None;
        };
        complete &= covered;
        blocks.extend(matches);
    }
    Some((blocks, complete))
}

// A segment tree keeps the widest surviving run in each interval. Consuming
// a prefix changes just one leaf. The iterative work list can be arbitrarily
// skewed, but tree searches recurse only to the logarithmic index depth.
struct Runs {
    rows: Vec<Range<usize>>,
    widths: Vec<usize>,
    base: usize,
}

impl Runs {
    fn new(rows: Vec<Range<usize>>) -> Self {
        let base = rows.len().next_power_of_two();
        let mut widths = vec![0; 2 * base];
        for (i, run) in rows.iter().enumerate() {
            widths[base + i] = run.len();
        }
        for i in (1..base).rev() {
            widths[i] = widths[2 * i].max(widths[2 * i + 1]);
        }
        Self { rows, widths, base }
    }

    fn widest(&self, span: &Range<usize>) -> usize {
        let (mut lo, mut hi) = (self.base + span.start, self.base + span.end);
        let mut best = 0;
        while lo < hi {
            if lo % 2 == 1 {
                best = best.max(self.widths[lo]);
                lo += 1;
            }
            if hi % 2 == 1 {
                hi -= 1;
                best = best.max(self.widths[hi]);
            }
            lo /= 2;
            hi /= 2;
        }
        best
    }

    fn earliest(
        &self,
        span: &Range<usize>,
        width: usize,
        i: usize,
        bounds: Range<usize>,
    ) -> Option<usize> {
        if bounds.end <= span.start || bounds.start >= span.end || self.widths[i] < width {
            return None;
        }
        if i >= self.base {
            return Some(bounds.start);
        }
        let mid = bounds.start + bounds.len() / 2;
        self.earliest(span, width, 2 * i, bounds.start..mid)
            .or_else(|| self.earliest(span, width, 2 * i + 1, mid..bounds.end))
    }

    fn consume(&mut self, span: &Range<usize>, width: usize) -> Option<(usize, usize, usize)> {
        let i = self.earliest(span, width, 1, 0..self.base)?;
        let start = self.rows[i].start;
        self.rows[i].start += width;
        let mut node = self.base + i;
        self.widths[node] -= width;
        let after = i + usize::from(self.widths[node] == 0);
        while node > 1 {
            node /= 2;
            self.widths[node] = self.widths[2 * node].max(self.widths[2 * node + 1]);
        }
        Some((start, i, after))
    }
}

fn match_runs(left: Vec<Range<usize>>, right: Vec<Range<usize>>) -> Option<(Blocks, bool)> {
    let mut work = vec![(0..left.len(), 0..right.len())];
    let (mut old, mut new) = (Runs::new(left), Runs::new(right));
    let mut blocks = Vec::new();
    while let Some((a, b)) = work.pop() {
        // Every candidate is the same row repeated. The shorter maximum
        // is attainable on both sides. Earliest old, then earliest new
        // chooses the same pair as SequenceMatcher without enumerating it.
        let width = old.widest(&a).min(new.widest(&b));
        if width == 0 {
            continue;
        }
        let (i, ai, next_a) = old.consume(&a, width)?;
        let (j, bj, next_b) = new.consume(&b, width)?;
        blocks.push((i, j, width));
        // At least one run was exhausted. A residual suffix belongs only
        // to the right subproblem. The two searches never share a leaf.
        work.push((a.start..ai, b.start..bj));
        work.push((next_a..a.end, next_b..b.end));
    }
    blocks.sort_unstable();
    Some((blocks, old.widths[1] == 0 && new.widths[1] == 0))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn common_comments_cross_function_boundaries_only_in_the_exact_diff() {
        let names: Vec<_> = (0..600).map(|i| i.to_string()).collect();
        let mut old = Vec::new();
        let mut new = Vec::new();
        let mut visible = Vec::new();
        let mut exact = Vec::new();
        for i in 0..300 {
            let (a, b) = (names[i].as_str(), names[i + 300].as_str());
            old.extend(["shared", "old", a, b, "old"]);
            new.extend([a, b, "new", "shared", "new"]);
            if i > 0 {
                exact.push((5 * i, 5 * i - 2, 1));
            }
            visible.push((5 * i + 2, 5 * i, 2));
            exact.push((5 * i + 2, 5 * i, 2));
        }
        assert!(super::super::matching_blocks(&old, &new, true, false).is_none());
        assert_eq!(
            super::super::matching_blocks(&old, &new, true, true),
            Some((visible, Some(exact)))
        );
    }

    #[test]
    fn crossing_singletons_discard_stale_positions_and_reject_inconsistent_anchors() {
        let old = ["a", "old", "b", "old", "a", "old", "x", "y"];
        let new = ["b", "new", "a", "new", "b", "new", "x", "y"];
        let runs = [0..1, 2..3, 4..5, 6..8];
        assert_eq!(
            anchored_singles(&old, &new, &runs, &runs),
            Some((vec![(0, 2, 1), (2, 4, 1), (6, 6, 2)], false))
        );
        assert!(anchored_singles(&old, &new, &runs, &runs[..3]).is_none());
        let mut swapped = new;
        swapped.swap(6, 7);
        assert!(anchored_singles(&old, &swapped, &runs, &runs).is_none());
    }

    #[test]
    fn independent_fragments_share_neither_ties_nor_residual_runs() {
        let old = ["a", "a", "x", "a", "x", "b", "b"];
        let new = ["a", "y", "a", "a", "y", "b", "b", "b"];
        let left = vec![0..2, 3..4, 5..7];
        let right = vec![0..1, 2..4, 5..8];
        assert_eq!(
            independent_blocks(&old, &new, left.clone(), right.clone()),
            Some((vec![(0, 2, 2), (5, 5, 2)], false))
        );
        let reversed = ["b", "y", "b", "b", "y", "a", "a", "a"];
        assert!(independent_blocks(&old, &reversed, left, right).is_none());
    }

    #[test]
    fn an_earlier_sufficient_run_beats_a_later_wider_run() {
        let a = vec![1..5, 6..13];
        let b = vec![2..5, 7..11];
        let (blocks, complete) = match_runs(a, b).unwrap();
        assert_eq!(blocks, [(1, 7, 4)]);
        assert!(!complete);
    }

    #[test]
    fn many_tied_fragments_do_not_recurse_by_match_count() {
        let rows: Vec<_> = (0..10000).map(|i| 2 * i..2 * i + 1).collect();
        let (blocks, complete) = match_runs(rows.clone(), rows).unwrap();
        assert!(complete);
        assert_eq!(blocks.len(), 10000);
        assert_eq!(blocks[9999], (19998, 19998, 1));
    }
}
