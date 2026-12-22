//! owner: exact matching for fragmented runs of one shared review line.
//! allowed imports: parent block type and std ranges.
//! forbidden imports: Git, filesystem, policy and display filtering.
//! callers/tests: review_packet_diff and test_agent_review_packet_diff.
//! verification: longest match ties, partially consumed runs and Python parity.
use super::Blocks;
use std::ops::Range;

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

pub(super) fn match_runs(
    left: Vec<Range<usize>>,
    right: Vec<Range<usize>>,
) -> Option<(Blocks, bool)> {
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
