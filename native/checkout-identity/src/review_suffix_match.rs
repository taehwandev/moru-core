//! owner: longest exact match for dense review windows; allowed imports: parent runs and std collections;
//! forbidden imports: source loading, Git, display filtering and policy;
//! callers/tests: StructureMoveMatching review run matching and packet diff fixtures;
//! verification: earliest left and right ties, clipped runs and shared work exhaustion.
use super::Run;
use std::collections::HashMap;

#[derive(Clone, Default)]
struct State {
    width: usize,
    first_end: usize,
    link: Option<usize>,
    edges: HashMap<usize, usize>,
}

fn symbols(runs: &[Run], start: usize, end: usize) -> impl Iterator<Item = usize> + '_ {
    runs.iter().flat_map(move |(id, span)| {
        let count = span.end.min(end) - span.start.max(start);
        std::iter::repeat(*id).take(count)
    })
}

// Extend the suffix automaton for the new window. A state represents
// substrings ending at the same set of positions. Splitting a state keeps
// its earliest end even when the longest represented suffix changes.
fn extend(states: &mut Vec<State>, last: usize, id: usize, budget: &mut usize) -> Option<usize> {
    let next = states.len();
    let width = states[last].width + 1;
    states.push(State {
        width,
        first_end: width,
        link: Some(0),
        ..State::default()
    });
    let mut cursor = Some(last);
    while let Some(i) = cursor {
        *budget = budget.checked_sub(1)?;
        if let Some(&target) = states[i].edges.get(&id) {
            let width = states[i].width + 1;
            if states[target].width == width {
                states[next].link = Some(target);
                break;
            }
            *budget = budget.checked_sub(1 + states[target].edges.len())?;
            let split = states.len();
            let mut copy = states[target].clone();
            copy.width = width;
            states.push(copy);
            while let Some(k) = cursor {
                *budget = budget.checked_sub(1)?;
                if states[k].edges.get(&id) != Some(&target) {
                    break;
                }
                states[k].edges.insert(id, split);
                cursor = states[k].link;
            }
            states[target].link = Some(split);
            states[next].link = Some(split);
            break;
        }
        states[i].edges.insert(id, next);
        cursor = states[i].link;
    }
    Some(next)
}

// Scan old positions in order. Keeping the first maximum gives the earliest
// old start. The state's first end then breaks ties on the new side. Zero
// width is a proven empty match. None declines the entire comparison.
pub(super) fn longest(
    left: &[Run],
    right: &[Run],
    (lo, hi, start, end): (usize, usize, usize, usize),
    budget: &mut usize,
) -> Option<(usize, usize, usize)> {
    *budget = budget.checked_sub(hi - lo)?.checked_sub(end - start)?;
    let mut states = vec![State::default()];
    let mut last = 0;
    for id in symbols(right, start, end) {
        last = extend(&mut states, last, id, budget)?;
    }

    let mut best = (lo, start, 0);
    let (mut state, mut width) = (0, 0);
    for (i, id) in symbols(left, lo, hi).enumerate() {
        loop {
            if let Some(&next) = states[state].edges.get(&id) {
                state = next;
                width += 1;
                if width > best.2 {
                    best = (
                        lo + i + 1 - width,
                        start + states[state].first_end - width,
                        width,
                    );
                }
                break;
            }
            let Some(link) = states[state].link else {
                break;
            };
            *budget = budget.checked_sub(1)?;
            state = link;
            width = states[state].width;
        }
    }
    Some(best)
}

#[test]
fn clipped_windows_match_the_run_grid_and_refuse_incomplete_scans() {
    use super::StructureMoveMatching as Matcher;
    let samples: Vec<Vec<_>> = (1usize..128)
        .map(|bits| {
            (0..bits.ilog2())
                .map(|i| if bits & (1 << i) == 0 { "a" } else { "b" })
                .collect()
        })
        .collect();
    for new in &samples {
        let index = Matcher::positions(new);
        let b = Matcher::runs(new, &index);
        for old in &samples {
            let a = Matcher::runs(old, &index);
            for offset in [0, 1] {
                let lo = offset.min(old.len());
                let end = new.len().saturating_sub(offset);
                let bounds = (lo, old.len(), 0, end);
                let left = Matcher::clipped(&a, lo, old.len());
                let right = Matcher::clipped(&b, 0, end);
                let expected =
                    Matcher::longest_run_match(left, right, bounds).unwrap_or((lo, 0, 0));
                let mut budget = Matcher::WORK_BUDGET;
                assert_eq!(longest(left, right, bounds, &mut budget), Some(expected));
                if budget < Matcher::WORK_BUDGET {
                    let mut short = Matcher::WORK_BUDGET - budget - 1;
                    assert!(longest(left, right, bounds, &mut short).is_none());
                }
            }
        }
    }
}
