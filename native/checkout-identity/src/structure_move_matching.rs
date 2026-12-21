//! owner: bounded line matching for structural review and packet diffs.
//! allowed imports: JSON and standard-library collections.
//! forbidden imports: filesystem, Git execution, writes and approval.
//! callers/tests: structural review and review_packet_diff parity fixtures.
//! verification: Python SequenceMatcher parity for candidates and line counts.
use serde_json::{json, Value};
use std::collections::HashMap;

pub(super) struct StructureMoveMatching;

type Blocks = Vec<(usize, usize, usize)>;

impl super::CompletionProcess {
    // The display diff uses SequenceMatcher's autojunk heuristic. Changed
    // definitions use the full index and need another pass only when it differs.
    pub(crate) fn review_line_blocks(
        old: &[&str],
        new: &[&str],
        need_definitions: bool,
    ) -> Option<(Blocks, Option<Blocks>)> {
        let mut budget = StructureMoveMatching::WORK_BUDGET;
        let mut positions = StructureMoveMatching::positions(new);
        let threshold = new.len() / 100 + 1;
        let filtered = new.len() >= 200 && positions.values().any(|rows| rows.len() > threshold);
        let mut collect = |index: &HashMap<&str, Vec<usize>>| {
            let mut blocks = Vec::new();
            StructureMoveMatching::matching_blocks(old, new, index, &mut budget, |i, j, len| {
                blocks.push((i, j, len));
            })?;
            blocks.sort_unstable();
            Some(blocks)
        };
        let definitions = if filtered && need_definitions {
            Some(collect(&positions)?)
        } else {
            None
        };
        if filtered {
            positions.retain(|_, rows| rows.len() <= threshold);
        }
        Some((collect(&positions)?, definitions))
    }
}

impl StructureMoveMatching {
    pub(super) const WORK_BUDGET: usize = 4_000_000;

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
