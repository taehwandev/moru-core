//! owner: bounded line matching for structural review and packet diffs.
//! allowed imports: JSON and standard-library collections.
//! forbidden imports: filesystem, Git execution, writes and approval.
//! callers/tests: structural review and review_packet_diff parity fixtures.
//! verification: Python SequenceMatcher parity for candidates and line counts.
use serde_json::{json, Value};
use std::collections::HashMap;

#[path = "review_suffix_match.rs"]
mod review_suffix_match;

pub(super) struct StructureMoveMatching;

type Blocks = Vec<(usize, usize, usize)>;
type Run = (usize, std::ops::Range<usize>);

impl super::CompletionProcess {
    // The display diff uses SequenceMatcher's autojunk heuristic. Changed
    // definitions use the full index and need another pass only when it differs.
    pub(crate) fn review_line_blocks(
        old: &[&str],
        new: &[&str],
        need_definitions: bool,
    ) -> Option<(Blocks, Option<Blocks>)> {
        Self::review_snapshot_blocks(old, new, need_definitions, false)
    }

    pub(crate) fn review_snapshot_blocks(
        old: &[&str],
        new: &[&str],
        need_definitions: bool,
        allow_runs: bool,
    ) -> Option<(Blocks, Option<Blocks>)> {
        let mut budget = StructureMoveMatching::WORK_BUDGET;
        let mut positions = StructureMoveMatching::positions(new);
        let threshold = new.len() / 100 + 1;
        let filtered = new.len() >= 200 && positions.values().any(|rows| rows.len() > threshold);
        let collect = |index: &HashMap<&str, Vec<usize>>, budget: &mut usize| {
            let mut blocks = Vec::new();
            StructureMoveMatching::matching_blocks(old, new, index, budget, |i, j, len| {
                blocks.push((i, j, len));
            })?;
            blocks.sort_unstable();
            Some(blocks)
        };
        let definitions = if filtered && need_definitions {
            // Only substitute the full index when even the first row-pair
            // sweep cannot fit. The display pass shares the remaining budget.
            let dense = allow_runs
                && old != new
                && old
                    .iter()
                    .try_fold(budget, |left, line| {
                        left.checked_sub(1 + positions.get(line).map_or(0, Vec::len))
                    })
                    .is_none();
            Some(if dense {
                StructureMoveMatching::run_blocks(old, new, &positions, &mut budget)?
            } else {
                collect(&positions, &mut budget)?
            })
        } else {
            None
        };
        if filtered {
            positions.retain(|_, rows| rows.len() <= threshold);
        }
        Some((collect(&positions, &mut budget)?, definitions))
    }
}

impl StructureMoveMatching {
    pub(super) const WORK_BUDGET: usize = 4_000_000;

    fn runs(lines: &[&str], index: &HashMap<&str, Vec<usize>>) -> Vec<Run> {
        let mut rows: Vec<Run> = Vec::new();
        for (i, line) in lines.iter().enumerate() {
            // First new offset identifies a spelling. All absent old rows
            // can share one sentinel because none can match on the right.
            let id = index.get(line).map_or(0, |hits| hits[0] + 1);
            if let Some((_, span)) = rows.last_mut().filter(|(key, _)| *key == id) {
                span.end += 1;
            } else {
                rows.push((id, i..i + 1));
            }
        }
        rows
    }

    fn clipped(runs: &[Run], lo: usize, hi: usize) -> &[Run] {
        &runs[runs.partition_point(|(_, r)| r.end <= lo)
            ..runs.partition_point(|(_, r)| r.start < hi)]
    }

    fn run_blocks(
        old: &[&str],
        new: &[&str],
        index: &HashMap<&str, Vec<usize>>,
        budget: &mut usize,
    ) -> Option<Blocks> {
        *budget = budget.checked_sub(old.len() + new.len())?;
        let a = Self::runs(old, index);
        let b = Self::runs(new, index);
        let mut work = vec![(0, old.len(), 0, new.len())];
        let mut blocks = Vec::new();
        while let Some(bounds @ (lo, hi, start, end)) = work.pop() {
            let left = Self::clipped(&a, lo, hi);
            let right = Self::clipped(&b, start, end);
            let grid = left.len().checked_mul(right.len());
            let (i, j, size) = if let Some(cost) = grid.filter(|cost| *cost <= *budget) {
                *budget -= cost;
                Self::longest_run_match(left, right, bounds).unwrap_or((lo, start, 0))
            } else {
                // Interleaved popular lines may not coalesce into runs.
                // Only exact review matching uses this alternative index.
                review_suffix_match::longest(left, right, bounds, budget)?
            };
            if size == 0 {
                continue;
            }
            blocks.push((i, j, size));
            if lo < i && start < j {
                work.push((lo, i, start, j));
            }
            if i + size < hi && j + size < end {
                work.push((i + size, hi, j + size, end));
            }
        }
        blocks.sort_unstable();
        Some(blocks)
    }

    fn longest_run_match(
        left: &[Run],
        right: &[Run],
        (lo, hi, start, end): (usize, usize, usize, usize),
    ) -> Option<(usize, usize, usize)> {
        use std::cmp::Reverse;
        let mut best = None;
        let mut prefix = vec![0; right.len() + 1];
        for (x, a) in left.iter().rev() {
            let a = a.start.max(lo)..a.end.min(hi);
            for (k, (y, b)) in right.iter().enumerate() {
                if x != y {
                    prefix[k] = 0;
                    continue;
                }
                let b = b.start.max(start)..b.end.min(end);
                let width = a.len().min(b.len());
                // A match crossing a change of spelling must reach both
                // run ends together. The untouched next diagonal supplies
                // exactly the continuation from the next pair of starts.
                let tail = prefix[k + 1];
                prefix[k] = if a.len() == b.len() {
                    width + tail
                } else {
                    width
                };
                let (i, j) = if tail == 0 {
                    (a.start, b.start)
                } else {
                    (a.end - width, b.end - width)
                };
                best = best.max(Some((width + tail, Reverse(i), Reverse(j))));
            }
        }
        best.map(|(size, Reverse(i), Reverse(j))| (i, j, size))
    }

    pub(super) fn compare(input: &Value) -> Option<Value> {
        let current = Self::lines(input.get("current")?)?;
        let candidates = input
            .get("candidates")?
            .as_array()?
            .iter()
            .map(Self::lines)
            .collect::<Option<Vec<_>>>()?;
        Some(json!({"best": Self::best(&current, &candidates)?}))
    }

    pub(super) fn best(
        current: &[&str],
        candidates: &[Vec<&str>],
    ) -> Option<Option<(usize, usize)>> {
        let positions = Self::positions(current);
        // Bound repeated-line work in the probe; decline the whole request for Python replay.
        let mut budget = Self::WORK_BUDGET;
        let mut best = None;
        let mut best_ratio = -1.0;
        for (index, previous) in candidates.iter().enumerate() {
            let mut matched = 0;
            Self::matching_blocks(previous, current, &positions, &mut budget, |_, _, size| {
                matched += size;
            })?;
            let total = previous.len() + current.len();
            let ratio = if total == 0 {
                1.0
            } else {
                2.0 * matched as f64 / total as f64
            };
            if ratio > best_ratio {
                best_ratio = ratio;
                best = Some((index, matched));
            }
        }
        Some(best)
    }

    pub(super) fn lines(value: &Value) -> Option<Vec<&str>> {
        value.as_array()?.iter().map(Value::as_str).collect()
    }

    pub(super) fn positions<'a>(lines: &[&'a str]) -> HashMap<&'a str, Vec<usize>> {
        let mut positions: HashMap<&str, Vec<usize>> = HashMap::new();
        for (index, line) in lines.iter().enumerate() {
            positions.entry(line).or_default().push(index);
        }
        positions
    }

    pub(super) fn matching_blocks(
        previous: &[&str],
        current: &[&str],
        positions: &HashMap<&str, Vec<usize>>,
        budget: &mut usize,
        mut visit: impl FnMut(usize, usize, usize),
    ) -> Option<()> {
        if previous == current {
            if !current.is_empty() {
                visit(0, 0, current.len());
            }
            return Some(());
        }
        let mut pending = vec![(0, previous.len(), 0, current.len())];
        let mut prior_row = HashMap::new();
        let mut row = HashMap::new();
        // Split around each longest block, resolving ties in source order.
        while let Some((left, left_end, right, right_end)) = pending.pop() {
            *budget = budget.checked_sub(left_end - left)?;
            let (mut best_left, mut best_right, mut best_size) = (left, right, 0);
            prior_row.clear();
            for (offset, line) in previous[left..left_end].iter().enumerate() {
                row.clear();
                if let Some(indices) = positions.get(line) {
                    let start = indices.partition_point(|&index| index < right);
                    let end = indices.partition_point(|&index| index < right_end);
                    *budget = budget.checked_sub(end - start)?;
                    for &index in &indices[start..end] {
                        // Keys are one-based, so index zero has no prior diagonal.
                        let size = prior_row.get(&index).copied().unwrap_or(0) + 1;
                        row.insert(index + 1, size);
                        if size > best_size {
                            (best_left, best_right, best_size) =
                                (left + offset + 1 - size, index + 1 - size, size);
                        }
                    }
                }
                std::mem::swap(&mut row, &mut prior_row);
            }
            // Popular lines cannot seed a match but can extend either edge.
            // With no seed the forward loop still consumes a common prefix.
            while best_left > left
                && best_right > right
                && previous[best_left - 1] == current[best_right - 1]
            {
                best_left -= 1;
                best_right -= 1;
                best_size += 1;
            }
            while best_left + best_size < left_end
                && best_right + best_size < right_end
                && previous[best_left + best_size] == current[best_right + best_size]
            {
                best_size += 1;
            }
            if best_size == 0 {
                continue;
            }
            visit(best_left, best_right, best_size);
            if left < best_left && right < best_right {
                pending.push((left, best_left, right, best_right));
            }
            let (after_left, after_right) = (best_left + best_size, best_right + best_size);
            if after_left < left_end && after_right < right_end {
                pending.push((after_left, left_end, after_right, right_end));
            }
        }
        Some(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn clipped_run_matches_agree_with_the_full_index_for_short_binary_inputs() {
        let sequences: Vec<Vec<_>> = (1usize..128)
            .map(|bits| {
                (0..bits.ilog2())
                    .map(|i| if bits & (1 << i) == 0 { "a" } else { "b" })
                    .collect()
            })
            .collect();
        for new in &sequences {
            let index = StructureMoveMatching::positions(new);
            for old in &sequences {
                let mut budget = StructureMoveMatching::WORK_BUDGET;
                let actual = StructureMoveMatching::run_blocks(old, new, &index, &mut budget);
                let (expected, _) =
                    super::super::CompletionProcess::review_line_blocks(old, new, true).unwrap();
                assert_eq!(actual, Some(expected), "{old:?} -> {new:?}");
            }
        }
    }

    #[test]
    fn alternating_popular_rows_keep_exact_ties_separate_from_display_filtering() {
        let mut a = vec!["old"];
        let mut b = vec!["new"];
        a.extend(["p", "q"].repeat(1500));
        b.extend(["q", "p"].repeat(1500));
        let compare = super::super::CompletionProcess::review_snapshot_blocks;
        assert!(compare(&a, &b, true, false).is_none());
        let (visible, exact) = compare(&a, &b, true, true).unwrap();
        assert!(visible.is_empty());
        assert_eq!(exact.unwrap(), [(1, 2, 2999)]);
    }

    #[test]
    fn recursive_subranges_cannot_reuse_the_first_sweep_allowance() {
        let old = ["a", "x", "b"];
        let new = ["a", "y", "b"];
        let index = StructureMoveMatching::positions(&new);
        let mut budget = 3 + 3 + 9;
        assert!(StructureMoveMatching::run_blocks(&old, &new, &index, &mut budget).is_none());
    }
}
