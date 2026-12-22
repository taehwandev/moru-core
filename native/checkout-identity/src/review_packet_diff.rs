//! owner: unified diff rendering over admitted normalized snapshot lines.
//! allowed imports: bounded line matching, JSON and in-memory collections.
//! forbidden imports: filesystem, Git, path admission, providers and authority.
//! callers/tests: ReviewPacket and exact Python/native packet parity fixtures.
//! verification: replacement, insertion, deletion, hunk separation and fallback.
use crate::completion_process::CompletionProcess;
use serde_json::{json, Value};
use std::cmp::Reverse;
use std::collections::{BinaryHeap, HashMap, HashSet};
use std::ops::Range;

#[path = "review_repeated_rows.rs"]
mod repeated_rows;

const CONTEXT: usize = 3;
type Blocks = Vec<(usize, usize, usize)>;

pub(crate) fn render(request: &Value) -> Option<Value> {
    if let Some(rows) = request.get("aligned_lines") {
        return aligned_diff(request, rows);
    }
    if let Some(positions) = request.get("old_positions") {
        return ordered_diff(request, positions);
    }
    if request.get("mode").and_then(Value::as_str) == Some("changed_ranges") {
        return changed_ranges(request);
    }
    if let Some(counts) = request.get("whole_file") {
        return whole_file(request, counts);
    }
    let indexed = request.get("line_ids").is_some();
    let (old, new) = if indexed {
        indexed_lines(request)?
    } else {
        (lines(&request["old"])?, lines(&request["new"])?)
    };
    let spans = &request["definition_spans"];
    let overlap = match request.get("allow_definition_overlap") {
        Some(flag) if spans.is_array() => flag.as_bool()?,
        Some(_) => return None,
        None => false,
    };
    let (blocks, definitions) = matching_blocks(&old, &new, spans.is_array(), overlap)?;
    let gaps = |blocks| block_gaps(blocks, old.len(), new.len());
    let changes = gaps(blocks);
    let source = (!indexed).then_some((old.as_slice(), new.as_slice()));
    let mut reply = hunks(request, old.len(), &changes, source)?;
    if !changes.is_empty() {
        let definition_changes = definitions.map(gaps);
        if let Some((definitions, unindexed)) = spans
            .as_array()
            .filter(|rows| rows.len() <= 4096)
            .and_then(|_| {
                select_definitions(spans, definition_changes.as_deref().unwrap_or(&changes))
            })
        {
            reply["definitions"] = json!(definitions);
            reply["unindexed"] = json!(unindexed);
        }
    }
    Some(reply)
}

// Every shared row has one old position. Strictly increasing positions
// prove uniqueness on the new side and exclude crossing matches. Both
// SequenceMatcher variants therefore keep exactly these blocks.
fn ordered_diff(request: &Value, positions: &Value) -> Option<Value> {
    let [old, rows] = positions.as_array()?.as_slice() else {
        return None;
    };
    let old = usize::try_from(old.as_u64()?).ok()?;
    let rows = rows.as_array()?;
    let spans = request.get("definition_spans")?;
    if request.as_object()?.len() != 4
        || old == 0
        || rows.is_empty()
        || old.max(rows.len()) > 256 * 1024
        || spans.as_array()?.len() > rows.len()
    {
        return None;
    }
    let mut blocks: Blocks = Vec::new();
    for (j, row) in rows.iter().enumerate() {
        if row.is_null() {
            continue;
        }
        let i = usize::try_from(row.as_u64()?).ok()?;
        if i >= old {
            return None;
        }
        if let Some((left, right, width)) = blocks.last_mut() {
            if i < *left + *width {
                return None;
            }
            if i == *left + *width && j == *right + *width {
                *width += 1;
                continue;
            }
        }
        blocks.push((i, j, 1));
    }
    render_aligned(request, old, rows.len(), blocks, None)
}

fn render_aligned(
    request: &Value,
    old: usize,
    new: usize,
    blocks: Blocks,
    display: Option<Blocks>,
) -> Option<Value> {
    let spans = request.get("definition_spans")?;
    let changes = block_gaps(blocks, old, new);
    let visible = display.map(|rows| block_gaps(rows, old, new));
    let mut reply = hunks(request, old, visible.as_deref().unwrap_or(&changes), None)?;
    let (selected, outside) = select_definitions(spans, &changes)?;
    reply["definitions"] = json!(selected);
    reply["unindexed"] = json!(outside);
    Some(reply)
}

type Source<'a> = Option<(&'a [&'a str], &'a [&'a str])>;

fn hunks(request: &Value, old_len: usize, changes: &[Change], source: Source<'_>) -> Option<Value> {
    let before = request["before"].as_str()?;
    let after = request["after"].as_str()?;
    if changes.is_empty() {
        return Some(json!({"lines": []}));
    }
    let mut output = vec![
        json!(format!("--- {before}")),
        json!(format!("+++ {after}")),
    ];
    let mut start = 0;
    for end in 1..=changes.len() {
        if end == changes.len() || changes[end].old_start - changes[end - 1].old_end > 2 * CONTEXT {
            render_hunk(&mut output, old_len, &changes[start..end], source);
            start = end;
        }
    }
    let mut reply = json!({});
    reply[if source.is_none() {
        "line_ops"
    } else {
        "lines"
    }] = Value::Array(output);
    Some(reply)
}

fn whole_file(request: &Value, counts: &Value) -> Option<Value> {
    if ["old", "new", "line_ids", "allow_definition_overlap"]
        .iter()
        .any(|&key| request.get(key).is_some())
    {
        return None;
    }
    let [old, new] = counts.as_array()?.as_slice() else {
        return None;
    };
    let old = usize::try_from(old.as_u64()?).ok()?;
    let new = usize::try_from(new.as_u64()?).ok()?;
    // A normalized line consumes at least one byte of the admitted snapshot.
    if (old == 0) == (new == 0) || old.max(new) > 256 * 1024 {
        return None;
    }
    let before = request.get("before")?.as_str()?;
    let after = request.get("after")?.as_str()?;
    let sign = if old == 0 { "+" } else { "-" };
    let mut reply = json!({"line_ops": [
        format!("--- {before}"), format!("+++ {after}"),
        format!("@@ -{} +{} @@", range(0, old), range(0, new)),
        [sign, old.max(new)]
    ]});
    if let Some(spans) = request.get("definition_spans") {
        if spans.as_array()?.len() > new {
            return None;
        }
        let change = Change {
            old_start: 0,
            old_end: old,
            new_start: 0,
            new_end: new,
        };
        let (selected, outside) = select_definitions(spans, &[change])?;
        reply["definitions"] = json!(selected);
        reply["unindexed"] = json!(outside);
    }
    Some(reply)
}

fn indexed_lines(request: &Value) -> Option<(Vec<&str>, Vec<&str>)> {
    if request.get("old").is_some() || request.get("new").is_some() {
        return None;
    }
    let [old, new] = request.get("line_ids")?.as_array()?.as_slice() else {
        return None;
    };
    let (old, new) = (lines(old)?, lines(new)?);
    // Consecutive first occurrences make each equality class unambiguous.
    let mut next = 0;
    for &key in old.iter().chain(&new) {
        let id = key.parse::<usize>().ok()?;
        if id > next || id.to_string() != key {
            return None;
        }
        if id == next {
            next += 1;
        }
    }
    Some((old, new))
}

// Python's SequenceMatcher can supply the new-side gaps when the line
// matcher declines a snapshot. A deletion has equal endpoints.
fn changed_ranges(payload: &Value) -> Option<Value> {
    let count = usize::try_from(payload.get("line_count")?.as_u64()?).ok()?;
    let spans = payload.get("definition_spans")?;
    let gaps = payload.get("gaps")?.as_array()?;
    if payload.as_object()?.len() != 4
        || count > 256 * 1024
        || gaps.is_empty()
        || spans.as_array()?.len() > count
    {
        return None;
    }
    let mut changes = Vec::with_capacity(gaps.len());
    let mut previous = None;
    for gap in gaps {
        let [start, end] = gap.as_array()?.as_slice() else {
            return None;
        };
        let new_start = usize::try_from(start.as_u64()?).ok()?;
        let new_end = usize::try_from(end.as_u64()?).ok()?;
        if new_start > new_end || new_end > count || previous.is_some_and(|p| p >= new_start) {
            return None;
        }
        previous = Some(new_end);
        changes.push(Change {
            old_start: 0,
            old_end: 0,
            new_start,
            new_end,
        });
    }
    let (definitions, unindexed) = select_definitions(spans, &changes)?;
    Some(json!({"definitions": definitions, "unindexed": unindexed}))
}

fn select_definitions(value: &Value, changes: &[Change]) -> Option<(Vec<usize>, bool)> {
    let rows = value.as_array()?;
    // Changes visit lines in ascending order. Keep the narrowest live span
    // first, breaking equal widths by the caller's lexical symbol order.
    let mut spans = Vec::with_capacity(rows.len());
    for (index, row) in rows.iter().enumerate() {
        let (start, end) = span(row)?;
        spans.push((start, end, index));
    }
    spans.sort_unstable();
    let mut pending = spans.into_iter().peekable();
    let mut active = BinaryHeap::new();
    let mut definitions = Vec::new();
    let mut seen = HashSet::new();
    let mut unindexed = false;
    for change in changes {
        let lines = if change.new_start == change.new_end {
            change.new_start..=change.new_start + 1
        } else {
            change.new_start + 1..=change.new_end
        };
        for line in lines {
            while let Some((start, end, index)) = pending.next_if(|row| row.0 <= line) {
                active.push(Reverse((end - start, index, end)));
            }
            while active
                .peek()
                .is_some_and(|Reverse((_, _, end))| *end < line)
            {
                active.pop();
            }
            if let Some(&Reverse((_, index, _))) = active.peek() {
                if seen.insert(index) {
                    definitions.push(index);
                }
            } else {
                unindexed = true;
            }
        }
    }
    Some((definitions, unindexed))
}

fn span(row: &Value) -> Option<(usize, usize)> {
    let [start, end] = row.as_array()?.as_slice() else {
        return None;
    };
    let start = usize::try_from(start.as_u64()?).ok()?;
    let end = usize::try_from(end.as_u64()?).ok()?;
    (start > 0 && start <= end).then_some((start, end))
}

fn lines(value: &Value) -> Option<Vec<&str>> {
    let lines = value.as_array()?;
    if lines.len() > 4096 {
        return None;
    }
    lines.iter().map(Value::as_str).collect()
}

struct Change {
    old_start: usize,
    old_end: usize,
    new_start: usize,
    new_end: usize,
}

fn matching_blocks(
    old: &[&str],
    new: &[&str],
    need_definitions: bool,
    overlap: bool,
) -> Option<(Blocks, Option<Blocks>)> {
    let indices: HashMap<_, _> = new.iter().copied().zip(0..).collect();
    let previous: HashSet<_> = old.iter().copied().collect();
    if indices.len() == new.len() && previous.len() == old.len() {
        // Unique, order-preserving common lines must all be retained.
        let matches: Blocks = old
            .iter()
            .enumerate()
            .filter_map(|(i, line)| indices.get(*line).map(|&j| (i, j, 1)))
            .collect();
        if matches.windows(2).all(|pair| pair[0].1 < pair[1].1) {
            return Some((matches, None));
        }
    } else if overlap && need_definitions {
        if let Some((blocks, complete)) = aligned_blocks(old, new, &indices, &previous) {
            if !complete && new.len() < 200 {
                // No autojunk filtering at this size.
                return Some((blocks, None));
            }
            // Popular lines can still produce a different display diff.
            let (display, _) = CompletionProcess::review_snapshot_blocks(old, new, false, true)?;
            return Some((display, Some(blocks)));
        }
    }
    if overlap {
        CompletionProcess::review_snapshot_blocks(old, new, need_definitions, true)
    } else {
        CompletionProcess::review_line_blocks(old, new, need_definitions)
    }
}

// No match can cross a line absent from the opposite snapshot. With
// identical runs the earliest longest run pairs with its counterpart,
// even on ties. Both subranges inherit that proof. The flag says whether
// all shared rows were paired, as required by the display shortcut.
fn aligned_blocks(
    old: &[&str],
    new: &[&str],
    indices: &HashMap<&str, usize>,
    previous: &HashSet<&str>,
) -> Option<(Blocks, bool)> {
    let left = shared_runs(old, |line| indices.contains_key(line));
    let right = shared_runs(new, |line| previous.contains(line));
    if let Some(aligned) = paired_runs(old, new, &left, &right) {
        return Some(aligned);
    }
    repeated_rows::independent_blocks(old, new, left, right)
}

fn paired_runs(
    old: &[&str],
    new: &[&str],
    left: &[Range<usize>],
    right: &[Range<usize>],
) -> Option<(Blocks, bool)> {
    match (left, right) {
        ([a], [b]) if a.len() > b.len() => {
            let offset = first_window(&old[a.clone()], &new[b.clone()])?;
            return Some((vec![(a.start + offset, b.start, b.len())], false));
        }
        ([a], [b]) if a.len() < b.len() => {
            let offset = first_window(&new[b.clone()], &old[a.clone()])?;
            return Some((vec![(a.start, b.start + offset, a.len())], false));
        }
        ([whole], [first, last]) => return split_shared_run(old, whole, new, first, last),
        ([first, last], [whole]) => {
            let (mut blocks, complete) = split_shared_run(new, whole, old, first, last)?;
            for (i, j, _) in &mut blocks {
                std::mem::swap(i, j);
            }
            return Some((blocks, complete));
        }
        _ if left.len() < right.len() => return partitioned_runs(old, left, new, right),
        _ if left.len() > right.len() => {
            let (mut blocks, complete) = partitioned_runs(new, right, old, left)?;
            for (i, j, _) in &mut blocks {
                std::mem::swap(i, j);
            }
            return Some((blocks, complete));
        }
        _ => (),
    }
    let blocks = left
        .iter()
        .zip(right)
        .map(|(a, b)| (old[a.clone()] == new[b.clone()]).then_some((a.start, b.start, a.len())))
        .collect::<Option<_>>()?;
    Some((blocks, true))
}

// A run on the more fragmented side bounds the length of any match.
// Require each piece to tile the opposite runs exactly, never crossing
// a gap. A row not seen in earlier pieces proves its piece cannot match
// earlier, even across a join. Without that witness a piece no longer
// than every predecessor is still safe: whenever it ties for longest in
// a subproblem, the first remaining piece also ties and wins at the start.
fn partitioned_runs(
    source: &[&str],
    runs: &[Range<usize>],
    other: &[&str],
    pieces: &[Range<usize>],
) -> Option<(Blocks, bool)> {
    let mut pieces = pieces.iter();
    let mut seen = HashSet::new();
    let mut shortest = usize::MAX;
    let mut blocks = Vec::with_capacity(pieces.len());
    for run in runs {
        let mut pos = run.start;
        while pos < run.end {
            let piece = pieces.next()?;
            let end = pos + piece.len();
            if end > run.end || source[pos..end] != other[piece.clone()] {
                return None;
            }
            let prior = seen.len();
            seen.extend(source[pos..end].iter().copied());
            if piece.len() > shortest && seen.len() == prior {
                return None;
            }
            shortest = shortest.min(piece.len());
            blocks.push((pos, piece.start, piece.len()));
            pos = end;
        }
    }
    pieces.next().is_none().then_some((blocks, true))
}

// The longer part bounds every match. A leading part wins ties. If
// the longer tail also occurs earlier, SequenceMatcher takes its first
// occurrence. Only the prefix before that position can match on the left.
fn split_shared_run(
    lines: &[&str],
    whole: &Range<usize>,
    other: &[&str],
    first: &Range<usize>,
    last: &Range<usize>,
) -> Option<(Blocks, bool)> {
    let source = &lines[whole.clone()];
    let tail = &other[last.clone()];
    if source.len() != first.len() + last.len()
        || !source.starts_with(&other[first.clone()])
        || !source.ends_with(tail)
    {
        return None;
    }
    let offset = if first.len() < last.len() {
        first_window(source, tail)?
    } else {
        first.len()
    };
    let mut blocks = Vec::with_capacity(2);
    if offset != 0 {
        blocks.push((whole.start, first.start, offset));
    }
    blocks.push((whole.start + offset, last.start, last.len()));
    Some((blocks, offset == first.len()))
}

// KMP keeps repeated rows linear in line comparisons. A full occurrence
// attains the shorter run's length bound without enumerating candidate pairs.
fn first_window(source: &[&str], pattern: &[&str]) -> Option<usize> {
    if pattern.is_empty() || pattern.len() > source.len() {
        return None;
    }
    if source.starts_with(pattern) {
        return Some(0);
    }
    let mut prefix = vec![0; pattern.len()];
    let advance = |mut matched: usize, line: &str, table: &[usize]| {
        while matched > 0 && pattern[matched] != line {
            matched = table[matched - 1];
        }
        matched + usize::from(pattern[matched] == line)
    };
    for i in 1..pattern.len() {
        prefix[i] = advance(prefix[i - 1], pattern[i], &prefix);
    }
    let mut matched = 0;
    for (i, line) in source.iter().enumerate() {
        matched = advance(matched, line, &prefix);
        if matched == pattern.len() {
            return Some(i + 1 - matched);
        }
    }
    None
}

fn alignment_rows(side: &Value) -> Option<Vec<&str>> {
    // One printable ASCII byte identifies a row across both sides. The
    // original normalized-line ceiling applies before allocating offsets.
    let limit = 256 * 1024;
    if let Some(codes) = side.as_str() {
        if codes.len() > limit || !codes.bytes().all(|b| (b' '..=b'~').contains(&b)) {
            return None;
        }
        return Some((0..codes.len()).map(|i| &codes[i..i + 1]).collect());
    }
    if let Some(fields) = side.as_object() {
        if fields.len() != 1 {
            return None;
        }
        // Borrow one equality class per occurrence. Five base-26 digits
        // suffice even when both admitted snapshots have disjoint rows.
        let labels = fields.get("labels")?.as_str()?;
        let mut rows = Vec::new();
        let mut start = 0;
        for (i, byte) in labels.bytes().enumerate() {
            if i - start >= 5 || rows.len() >= limit {
                return None;
            }
            if byte.is_ascii_uppercase() {
                rows.push(&labels[start..=i]);
                start = i + 1;
            } else if !byte.is_ascii_lowercase() {
                return None;
            }
        }
        return (start == labels.len()).then_some(rows);
    }
    let rows = side.as_array()?;
    if rows.len() > limit {
        return None;
    }
    rows.iter().map(Value::as_str).collect()
}

fn aligned_diff(request: &Value, rows: &Value) -> Option<Value> {
    let [old, new] = rows.as_array()?.as_slice() else {
        return None;
    };
    let spans = request.get("definition_spans");
    if request.as_object()?.len() != 3 + usize::from(spans.is_some())
        || old.is_string() != new.is_string()
        || old.is_object() != new.is_object()
    {
        return None;
    }
    let (old, new) = (alignment_rows(old)?, alignment_rows(new)?);
    if old.is_empty() || new.is_empty() {
        return None;
    }
    // With no syntax index only the display matcher is needed. It can
    // handle reordered and repeated lines within its existing work budget.
    let Some(spans) = spans else {
        let (blocks, _) = matching_blocks(&old, &new, false, true)?;
        let changes = block_gaps(blocks, old.len(), new.len());
        return hunks(request, old.len(), &changes, None);
    };
    if spans.as_array()?.len() > new.len() {
        return None;
    }
    let previous = old.iter().copied().collect::<HashSet<_>>();
    let mut counts = HashMap::new();
    for &line in &new {
        *counts.entry(line).or_insert(0usize) += 1;
    }
    let Some((blocks, complete)) = aligned_blocks(&old, &new, &counts, &previous) else {
        // Crossing matches invalidate the linear shortcut. Sparse matches
        // still fit the shared pair budget, including both passes if needed.
        let (display, definitions) =
            CompletionProcess::review_snapshot_blocks(&old, &new, true, true)?;
        let (exact, visible) = match definitions {
            Some(exact) => (exact, Some(display)),
            None => (display, None),
        };
        return render_aligned(request, old.len(), new.len(), exact, visible);
    };
    let threshold = new.len() / 100 + 1;
    let filtered = new.len() >= 200
        && counts
            .iter()
            .any(|(&line, &n)| n > threshold && previous.contains(line));
    // Extra occurrences or competing non-popular seeds can change the
    // display alignment. Reuse the exact matches for definition selection
    // even when comparing all popular row pairs would exhaust the budget.
    if !complete
        || (filtered
            && counts
                .iter()
                .any(|(&line, &n)| (2..=threshold).contains(&n) && previous.contains(line)))
    {
        let (display, _) = CompletionProcess::review_snapshot_blocks(&old, &new, false, true)?;
        return render_aligned(request, old.len(), new.len(), blocks, Some(display));
    }
    if filtered {
        let mut display = Vec::new();
        for &(left, start, width) in &blocks {
            let anchored = new[start..start + width]
                .iter()
                .any(|line| counts[line] == 1);
            // Without a seed, SequenceMatcher only extends an equal prefix.
            // Later runs have an unshared row on at least one side, so
            // they cannot extend a preceding match.
            if anchored || (left == 0 && start == 0) {
                display.push((left, start, width));
            }
        }
        if display.len() != blocks.len() {
            return render_aligned(request, old.len(), new.len(), blocks, Some(display));
        }
    }
    render_aligned(request, old.len(), new.len(), blocks, None)
}

fn shared_runs(lines: &[&str], shared: impl Fn(&str) -> bool) -> Vec<std::ops::Range<usize>> {
    let mut runs = Vec::new();
    let mut start = 0;
    for (i, line) in lines.iter().enumerate() {
        if !shared(line) {
            if start < i {
                runs.push(start..i);
            }
            start = i + 1;
        }
    }
    if start < lines.len() {
        runs.push(start..lines.len());
    }
    runs
}

fn block_gaps(
    mut blocks: Vec<(usize, usize, usize)>,
    old_len: usize,
    new_len: usize,
) -> Vec<Change> {
    blocks.push((old_len, new_len, 0));
    let (mut old_start, mut new_start) = (0, 0);
    let mut changes = Vec::new();
    for (old_end, new_end, size) in blocks {
        if old_start != old_end || new_start != new_end {
            changes.push(Change {
                old_start,
                old_end,
                new_start,
                new_end,
            });
        }
        old_start = old_end + size;
        new_start = new_end + size;
    }
    changes
}

fn range(start: usize, end: usize) -> String {
    match end - start {
        0 => format!("{start},0"),
        1 => (start + 1).to_string(),
        length => format!("{},{length}", start + 1),
    }
}

fn render_hunk(output: &mut Vec<Value>, old_len: usize, changes: &[Change], source: Source<'_>) {
    let first = &changes[0];
    let last = &changes[changes.len() - 1];
    let leading = first.old_start.min(CONTEXT);
    let trailing = (old_len - last.old_end).min(CONTEXT);
    let old_start = first.old_start - leading;
    let old_end = last.old_end + trailing;
    output.push(Value::String(format!(
        "@@ -{} +{} @@",
        range(old_start, old_end),
        range(first.new_start - leading, last.new_end + trailing)
    )));
    let mut emit = |prefix: &str, range: std::ops::Range<usize>| {
        if let Some((old, new)) = source {
            let rows = if prefix == "+" { new } else { old };
            output.extend(
                rows[range]
                    .iter()
                    .map(|line| Value::String(format!("{prefix}{line}"))),
            );
        } else if !range.is_empty() {
            output.push(json!([prefix, range.len()]));
        }
    };
    let mut cursor = old_start;
    for change in changes {
        emit(" ", cursor..change.old_start);
        emit("-", change.old_start..change.old_end);
        emit("+", change.new_start..change.new_end);
        cursor = change.old_end;
    }
    emit(" ", cursor..old_end);
}

#[cfg(test)]
mod test {
    use super::*;

    #[test]
    fn variable_labels_keep_full_tokens_and_reject_unfinished_or_mixed_sides() {
        let mut request = json!({"before":"a","after":"b","definition_spans":[[1,3]],
            "aligned_lines":[["A","bA","ccA"],["A","bA","A"]]});
        let expected = render(&request).unwrap();
        request["aligned_lines"] = json!([{"labels":"AbAccA"},{"labels":"AbAA"}]);
        assert_eq!(render(&request).unwrap(), expected);
        for bad in [
            json!({"labels":"Ab"}),
            json!({"labels":"bbbbbA"}),
            json!({"labels":"Aé"}),
            json!({"labels":"A","other":1}),
            json!({"labels":"A".repeat(256 * 1024 + 1)}),
            json!(["A"]),
        ] {
            request["aligned_lines"][0] = bad;
            assert!(render(&request).is_none());
        }
    }

    #[test]
    fn encoded_sides_retain_display_filtering_and_exact_definition_gaps() {
        let tail = " ".repeat(5000);
        let mut request = json!({"before":"a","after":"b","definition_spans":[[1,2]],
            "aligned_lines":[format!("AB{tail}"),format!("AC{tail}")]});
        let result = render(&request).unwrap();
        assert_eq!(result["definitions"], json!([0]));
        assert_eq!(result["unindexed"], false);
        assert_eq!(
            result["line_ops"],
            json!([
                "--- a",
                "+++ b",
                "@@ -1,5002 +1,5002 @@",
                [" ", 1],
                ["-", 5001],
                ["+", 5001]
            ])
        );
        request.as_object_mut().unwrap().remove("definition_spans");
        assert_eq!(render(&request).unwrap()["line_ops"], result["line_ops"]);
        for bad in [
            json!(""),
            json!("é"),
            json!("\n"),
            json!(["A"]),
            json!(false),
            json!("X".repeat(256 * 1024 + 1)),
        ] {
            request["aligned_lines"][0] = bad;
            assert!(render(&request).is_none());
        }
    }

    #[test]
    fn whole_file_uses_one_run_and_lexical_ties_even_with_nested_intervals() {
        let mut request = json!({"before":"a", "after":"b", "whole_file":[0, 10001],
            "definition_spans":[[3,4],[1,10000],[3,4],[5,10],[10000,10000]]});
        assert_eq!(
            render(&request),
            Some(json!({
                "line_ops":["--- a","+++ b","@@ -0,0 +1,10001 @@",["+",10001]],
                "definitions":[1,0,3,4],"unindexed":true
            }))
        );
        request["definition_spans"] = json!([]);
        request["whole_file"] = json!([4097, 0]);
        assert_eq!(
            render(&request),
            Some(json!({
                "line_ops":["--- a","+++ b","@@ -1,4097 +0,0 @@",["-",4097]],
                "definitions":[],"unindexed":true
            }))
        );
        for bad in [
            json!([0, 0]),
            json!([1, 1]),
            json!([0, 262145]),
            json!([true, 0]),
        ] {
            request["whole_file"] = bad;
            assert!(render(&request).is_none());
        }
        request["whole_file"] = json!([0, 4097]);
        request["line_ids"] = json!([[], []]);
        assert!(render(&request).is_none());
    }

    #[test]
    fn multiple_gaps_tile_repeated_runs_in_both_directions() {
        let mut plain = vec!["pass"; 2300];
        plain[0] = "def";
        plain[850] = "branch";
        plain[2299] = "end";
        let mut edited = plain.clone();
        edited.insert(1500, "second");
        edited.insert(300, "first");
        for (old, new, expected) in [
            (
                &plain,
                &edited,
                [(0, 0, 300), (300, 301, 1200), (1500, 1502, 800)],
            ),
            (
                &edited,
                &plain,
                [(0, 0, 300), (301, 300, 1200), (1502, 1500, 800)],
            ),
        ] {
            assert!(matching_blocks(old, new, true, false).is_none());
            let (display, definitions) = matching_blocks(old, new, true, true).unwrap();
            assert_eq!(display, expected);
            assert_eq!(definitions.unwrap(), expected);
        }
        // The middle piece could now start at the first pass in the body.
        plain[850] = "pass";
        edited[851] = "pass";
        let (display, exact) = matching_blocks(&plain, &edited, true, true).unwrap();
        assert_eq!(display, [(0, 0, 300), (1500, 1502, 800)]);
        assert_eq!(
            exact.unwrap(),
            [(0, 0, 1), (1, 301, 1200), (1500, 1502, 800)]
        );
    }

    #[test]
    fn pieces_must_respect_opposite_boundaries_and_cover_both_sides() {
        let old = ["a", "a", "old", "a", "a"];
        for new in [
            &["a", "x", "a", "y", "a", "a"][..],
            &["a", "x", "a", "a", "y", "a"],
            &["a", "x", "a", "y", "a"],
            &["a", "x", "a", "y", "a", "a", "z", "a"],
        ] {
            let a = shared_runs(&old, |s| s == "a");
            let b = shared_runs(new, |s| s == "a");
            assert!(partitioned_runs(&old, &a, new, &b).is_none());
        }
        let new = ["a", "a", "x", "a", "y", "a"];
        let (blocks, _) = matching_blocks(&old, &new, true, true).unwrap();
        assert_eq!(blocks, [(0, 0, 2), (3, 3, 1), (4, 5, 1)]);
    }

    #[test]
    fn repeated_contained_runs_take_the_first_full_occurrence_in_either_direction() {
        let long = ["a", "b", "a", "b", "a", "a", "b", "a", "a"];
        let short = ["a", "b", "a", "a"];
        assert_eq!(first_window(&long, &short), Some(2));
        assert_eq!(first_window(&long, &["b", "b"]), None);
        assert_eq!(first_window(&long, &[]), None);
        assert_eq!(first_window(&short, &long), None);
        for (old, new, expected) in [
            (long.as_slice(), short.as_slice(), (2, 0, 4)),
            (short.as_slice(), long.as_slice(), (0, 2, 4)),
        ] {
            let blocks = matching_blocks(old, new, true, true).unwrap();
            assert_eq!(blocks, (vec![expected], None));
            assert_eq!(
                Some(blocks),
                CompletionProcess::review_line_blocks(old, new, true)
            );
        }
    }

    #[test]
    fn extra_popular_rows_do_not_turn_the_display_gap_into_a_definition_gap() {
        let mut old = vec!["pass"; 4201];
        old[0] = "def";
        let mut new = old.clone();
        new.insert(600, "insert");
        let request = json!({
            "before":"a/p", "after":"b/p", "aligned_lines":[old,new],
            "definition_spans":[[1,4202]]
        });
        assert_eq!(
            render(&request),
            Some(json!({
                "line_ops":["--- a/p","+++ b/p","@@ -598,3604 +598,3605 @@",[" ",3],["-",3601],["+",3602]],
                "definitions":[0],"unindexed":true
            }))
        );
    }

    #[test]
    fn one_sided_gaps_preserve_definition_matches_beyond_the_pair_budget() {
        let mut plain = vec!["pass"; 2102];
        plain[0] = "def";
        plain[2101] = "end";
        let mut inserted = plain.clone();
        inserted.insert(600, "insert");
        for (old, new, expected) in [
            (&plain, &inserted, [(0, 0, 600), (600, 601, 1502)]),
            (&inserted, &plain, [(0, 0, 600), (601, 600, 1502)]),
        ] {
            assert!(matching_blocks(old, new, true, false).is_none());
            let (display, definitions) = matching_blocks(old, new, true, true).unwrap();
            assert_eq!(display, expected);
            assert_eq!(definitions.unwrap(), expected);
        }
        // Without the final anchor the longer tail can match earlier.
        plain.pop();
        inserted.pop();
        let (display, definitions) = matching_blocks(&plain, &inserted, true, true).unwrap();
        assert_eq!(display, [(0, 0, 600)]);
        assert_eq!(definitions.unwrap(), [(0, 0, 1), (1, 601, 1501)]);
        let (_, reverse) = matching_blocks(&inserted, &plain, true, true).unwrap();
        assert_eq!(reverse.unwrap(), [(0, 0, 1), (601, 1, 1501)]);
        inserted.remove(600);
        inserted.insert(1500, "insert");
        let (display, definitions) = matching_blocks(&plain, &inserted, true, true).unwrap();
        assert_eq!(display, [(0, 0, 1500)]);
        assert_eq!(definitions.unwrap(), [(0, 0, 1500), (1500, 1501, 601)]);
    }

    #[test]
    fn exact_overlap_keeps_popular_body_out_of_changed_definitions_only() {
        let mut old = vec!["pass"; 2101];
        let mut new = old.clone();
        old[0] = "old";
        new[0] = "new";
        let mut request = json!({"old":old, "new":new, "before":"a", "after":"b",
            "definition_spans":[[1,1],[2,2101]]});
        assert!(render(&request).is_none());
        request["allow_definition_overlap"] = json!(true);
        let reply = render(&request).unwrap();
        assert_eq!(reply["lines"].as_array().unwrap().len(), 4205);
        assert_eq!(reply["definitions"], json!([0]));
        assert_eq!(reply["unindexed"], false);
        // A hole moves the longest match to the tail. The unmatched old
        // suffix also makes the deletion boundary fall outside the spans.
        request["new"][100] = json!("hole");
        let reply = render(&request).unwrap();
        assert_eq!(reply["definitions"], json!([0, 1]));
        assert_eq!(reply["unindexed"], true);
        request["new"][1] = json!("anchor");
        request["old"][1] = json!("anchor");
        let reply = render(&request).unwrap();
        assert_eq!(reply["definitions"], json!([0, 1]));
        assert_eq!(reply["unindexed"], true);
        request["allow_definition_overlap"] = json!(1);
        assert!(render(&request).is_none());
    }

    #[test]
    fn tied_popular_runs_split_on_replacements_without_seeding_display_matches() {
        let mut old = vec!["pass"; 2103];
        let mut new = vec!["pass"; 2104];
        for i in [0, 1051, 2102] {
            old[i] = "old";
        }
        for i in [0, 1051, 1052, 2103] {
            new[i] = "new";
        }
        assert!(matching_blocks(&old, &new, true, false).is_none());
        let (display, definitions) = matching_blocks(&old, &new, true, true).unwrap();
        assert!(display.is_empty());
        assert_eq!(definitions.unwrap(), [(1, 1, 1050), (1052, 1053, 1050)]);
        // A moved boundary gives the first old run to the longer new tail.
        new.swap(1050, 1052);
        let (display, exact) = matching_blocks(&old, &new, true, true).unwrap();
        assert!(display.is_empty());
        assert_eq!(exact.unwrap(), [(1, 1052, 1050), (1052, 2102, 1)]);
        old[1] = "anchor";
        new[1] = "anchor";
        let (display, exact) = matching_blocks(&old, &new, true, true).unwrap();
        assert_eq!(display, [(1, 1, 1049)]);
        assert_eq!(exact.unwrap(), [(1, 1, 1049), (1052, 1052, 1050)]);
    }

    #[test]
    fn independent_popular_bodies_leave_the_middle_function_unchanged() {
        let mut old = vec!["pass"; 1601];
        let mut new = vec!["pass"; 1501];
        old[0] = "old_a";
        new[0] = "next_a";
        old.extend(["x", "stable", "return 3", "old_z"]);
        new.extend(["y", "stable", "return 3", "next_z"]);
        old.resize(3005, "...");
        new.resize(3105, "...");
        for (a, b, i, j) in [(&old, &new, 1602, 1502), (&new, &old, 1502, 1602)] {
            assert!(matching_blocks(a, b, true, false).is_none());
            let (visible, exact) = matching_blocks(a, b, true, true).unwrap();
            assert_eq!(visible, [(i, j, 2)]);
            assert_eq!(
                exact.unwrap(),
                [(1, 1, 1500), (i, j, 2), (i + 3, j + 3, 1400)]
            );
        }
        // The first spelling now also occurs after the middle function.
        // The independent shortcut declines, but the run sweep can now
        // compare the competing tail against the entire first group.
        new[3104] = "pass";
        let (display, exact) = matching_blocks(&old, &new, true, true).unwrap();
        assert_eq!(display, [(1602, 1502, 2)]);
        assert_eq!(
            exact.unwrap(),
            [(1, 1, 1500), (1602, 1502, 2), (1605, 1505, 1400)]
        );
    }

    #[test]
    fn crossing_runs_consume_both_edges_of_the_longest_exact_match() {
        let rows = |label, runs: [(&'static str, usize); 4]| {
            let mut lines = vec![label];
            for (name, count) in runs {
                lines.resize(lines.len() + count, name);
            }
            lines
        };
        let old = rows("old", [("p", 1300), ("q", 1100), ("p", 900), ("q", 500)]);
        let new = rows("work", [("q", 800), ("p", 1150), ("q", 1100), ("p", 950)]);
        for (a, b, i, j) in [(&old, &new, 151, 801), (&new, &old, 801, 151)] {
            assert!(matching_blocks(a, b, true, false).is_none());
            let (display, exact) = matching_blocks(a, b, true, true).unwrap();
            assert!(display.is_empty());
            assert_eq!(exact.unwrap(), [(i, j, 3150)]);
        }
    }

    #[test]
    fn uneven_fragments_reuse_only_the_unmatched_suffix_on_each_side() {
        let mut old = vec!["pass"; 2096];
        let mut new = vec!["pass"; 2116];
        for i in [0, 651, 2092] {
            old[i] = "old";
        }
        for i in [0, 901, 2102] {
            new[i] = "new";
        }
        let (display, exact) = matching_blocks(&old, &new, true, true).unwrap();
        assert!(display.is_empty());
        assert_eq!(
            exact.unwrap(),
            [(1, 1, 650), (652, 902, 1200), (1852, 2103, 13)]
        );
        let (_, reverse) = matching_blocks(&new, &old, true, true).unwrap();
        assert_eq!(
            reverse.unwrap(),
            [(1, 1, 650), (902, 652, 1200), (2103, 1852, 13)]
        );
    }

    #[test]
    fn shifted_overlap_preserves_anchors_and_checks_unmatched_edges() {
        let old = ["old", "same", "same", "anchor", "same", "end"];
        let new = ["new", "other", "same", "same", "anchor", "same"];
        let (display, definitions) = matching_blocks(&old, &new, true, true).unwrap();
        assert_eq!(display, [(1, 2, 4)]);
        assert_eq!(definitions.unwrap(), [(1, 2, 4)]);
        let unequal = ["new", "same", "anchor", "same"];
        assert_eq!(
            matching_blocks(&old, &unequal, true, true),
            CompletionProcess::review_line_blocks(&old, &unequal, true)
        );
    }

    #[test]
    fn indexed_diff_preserves_matching_and_reports_runs_without_source_text() {
        let mut request = json!({"line_ids":[["0","1","0","2","2","3"],["1","0","1","2","2","4"]],
            "before":"a","after":"b","definition_spans":[[1,1],[3,4],[6,6]]});
        assert_eq!(
            render(&request),
            Some(json!({
                "line_ops":["--- a","+++ b","@@ -1,6 +1,6 @@",["+",1],[" ",2],["-",1],
                            [" ",2],["-",1],["+",1]],
                "definitions":[0,1,2],"unindexed":false
            }))
        );
        for invalid in [json!("00"), json!("5"), json!(false), json!(-1)] {
            request["line_ids"][0][0] = invalid;
            assert!(render(&request).is_none());
        }
        request["line_ids"][0][0] = json!("0");
        request["new"] = json!([]);
        assert!(render(&request).is_none());
    }

    #[test]
    fn reordered_ties_keep_earliest_old_then_earliest_new_block() {
        let reply = render(&json!({
            "old": ["a", "b", "a", "x", "x", "y"],
            "new": ["b", "a", "b", "x", "x", "z"],
            "before": "a", "after": "b",
            "definition_spans": [[1, 1], [3, 4], [6, 6]],
        }))
        .unwrap();
        assert_eq!(
            reply["lines"],
            json!([
                "--- a",
                "+++ b",
                "@@ -1,6 +1,6 @@",
                "+b",
                " a",
                " b",
                "-a",
                " x",
                " x",
                "-y",
                "+z"
            ])
        );
        assert_eq!(reply["definitions"], json!([0, 1, 2]));
        assert_eq!(reply["unindexed"], false);
    }

    #[test]
    fn popular_lines_extend_both_sides_of_an_anchor_and_an_empty_prefix_match() {
        let mut old = vec![""; 205];
        old[100] = "anchor";
        let mut new = old.clone();
        new[2] = "first";
        new[203] = "last";
        let reply = render(&json!({"old": old, "new": new, "before": "a", "after": "b"})).unwrap();
        assert_eq!(
            reply["lines"],
            json!([
                "--- a",
                "+++ b",
                "@@ -1,6 +1,6 @@",
                " ",
                " ",
                "-",
                "+first",
                " ",
                " ",
                " ",
                "@@ -201,5 +201,5 @@",
                " ",
                " ",
                " ",
                "-",
                "-",
                "+last",
                "+"
            ])
        );
    }

    #[test]
    fn popular_prefix_is_retained_but_later_unseeded_rows_only_match_definitions() {
        let mut old = vec!["same"; 4101];
        old[2100] = "old";
        let mut new = old.clone();
        new[2100] = "new";
        let request = json!({
            "before":"a/p", "after":"b/p", "aligned_lines":[old,new],
            "definition_spans":[[1,2100],[2101,2101],[2102,4101]]
        });
        assert_eq!(
            render(&request),
            Some(json!({
                "line_ops":["--- a/p","+++ b/p","@@ -2098,2004 +2098,2004 @@",[" ",3],["-",2001],["+",2001]],
                "definitions":[1],"unindexed":false
            }))
        );
    }

    #[test]
    fn unique_positions_produce_shifted_hunks_and_reject_crossings() {
        let mut rows: Vec<Value> = (0..5000).map(|i| json!(i)).collect();
        rows.remove(4998);
        rows.insert(1, Value::Null);
        let mut request = json!({
            "before":"a/p", "after":"b/p", "old_positions":[5000,rows],
            "definition_spans":[[2,2],[4999,4999],[5000,5000]]
        });
        assert_eq!(
            render(&request),
            Some(json!({
                "line_ops":["--- a/p","+++ b/p","@@ -1,4 +1,5 @@",[" ",1],["+",1],[" ",3],
                            "@@ -4996,5 +4997,4 @@",[" ",3],["-",1],[" ",1]],
                "definitions":[0,1,2],"unindexed":false
            }))
        );
        for bad in [json!(0), json!(4), json!(5000), json!(true), json!(-1)] {
            request["old_positions"][1][2] = bad;
            assert!(render(&request).is_none());
        }
        request["old_positions"][1][2] = json!(1);
        request["old"] = json!([]);
        assert!(render(&request).is_none());
    }

    #[test]
    fn changed_ranges_reuse_the_diff_sweep_and_validate_opcode_order() {
        let payload = json!({
            "mode": "changed_ranges", "line_count": 200000,
            "definition_spans": [[2, 20], [5, 8], [5, 8], [21, 200000]],
            "gaps": [[0, 0], [4, 8], [20, 20], [22, 200000]]
        });
        assert_eq!(
            render(&payload),
            Some(json!({"definitions": [1, 0, 3], "unindexed": true}))
        );
        for gaps in [
            json!([]),
            json!([[0, 3], [3, 5]]),
            json!([[2, 1]]),
            json!([[2, 200001]]),
            json!([[0, true]]),
            json!([[0]]),
        ] {
            let mut invalid = payload.clone();
            invalid["gaps"] = gaps;
            assert!(render(&invalid).is_none());
        }
    }

    #[test]
    fn deletion_checks_both_adjacent_lines_and_deduplicates_nested_spans() {
        let reply = render(&json!({
            "old": ["anchor", "delete", "kept", "old", "last"],
            "new": ["anchor", "kept", "new", "last"],
            "before": "a/demo.py",
            "after": "b/demo.py",
            "definition_spans": [[2, 4], [3, 3], [3, 3]],
        }))
        .unwrap();
        assert_eq!(reply["definitions"], json!([0, 1]));
        assert_eq!(reply["unindexed"], json!(true));
    }
}
