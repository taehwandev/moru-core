//! owner: unified diff rendering over admitted normalized snapshot lines.
//! allowed imports: bounded line matching, JSON and in-memory collections.
//! forbidden imports: filesystem, Git, path admission, providers and authority.
//! callers/tests: ReviewPacket and exact Python/native packet parity fixtures.
//! verification: replacement, insertion, deletion, hunk separation and fallback.
use crate::completion_process::CompletionProcess;
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

const CONTEXT: usize = 3;

pub(crate) fn render(request: &Value) -> Option<Value> {
    let indexed = request.get("line_ids").is_some();
    let (old, new) = if indexed {
        indexed_lines(request)?
    } else {
        (lines(&request["old"])?, lines(&request["new"])?)
    };
    let before = request["before"].as_str()?;
    let after = request["after"].as_str()?;
    let spans = &request["definition_spans"];
    let (blocks, definitions) = match ordered_blocks(&old, &new) {
        Some(ordered) => (ordered, None),
        None => CompletionProcess::review_line_blocks(&old, &new, spans.is_array())?,
    };
    let gaps = |blocks| block_gaps(blocks, old.len(), new.len());
    let changes = gaps(blocks);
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
            render_hunk(&mut output, &old, &new, &changes[start..end], indexed);
            start = end;
        }
    }
    let mut reply = json!({});
    reply[if indexed { "line_ops" } else { "lines" }] = Value::Array(output);
    let definition_changes = definitions.map(gaps);
    if let Some((definitions, unindexed)) =
        select_definitions(spans, definition_changes.as_deref().unwrap_or(&changes))
    {
        reply["definitions"] = json!(definitions);
        reply["unindexed"] = json!(unindexed);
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

fn select_definitions(value: &Value, changes: &[Change]) -> Option<(Vec<usize>, bool)> {
    let rows = value.as_array()?;
    if rows.len() > 4096 {
        return None;
    }
    let spans: Vec<_> = rows.iter().map(span).collect::<Option<_>>()?;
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
            let matched = spans
                .iter()
                .enumerate()
                .filter(|(_, (start, end))| (*start..=*end).contains(&line))
                .map(|(index, (start, end))| (end - start, index))
                .min();
            if let Some((_, index)) = matched {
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

// With unique, order-preserving common lines, SequenceMatcher must retain every
// common line. Any selected matching block leaves all others on either side.
fn ordered_blocks(old: &[&str], new: &[&str]) -> Option<Vec<(usize, usize, usize)>> {
    let indices: HashMap<_, _> = new.iter().copied().zip(0..).collect();
    if indices.len() != new.len() || old.iter().collect::<HashSet<_>>().len() != old.len() {
        return None;
    }
    let matches: Vec<_> = old
        .iter()
        .enumerate()
        .filter_map(|(i, line)| indices.get(*line).map(|&j| (i, j, 1)))
        .collect();
    matches
        .windows(2)
        .all(|pair| pair[0].1 < pair[1].1)
        .then_some(matches)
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

fn render_hunk(
    output: &mut Vec<Value>,
    old: &[&str],
    new: &[&str],
    changes: &[Change],
    indexed: bool,
) {
    let first = &changes[0];
    let last = &changes[changes.len() - 1];
    let leading = first.old_start.min(CONTEXT);
    let trailing = (old.len() - last.old_end).min(CONTEXT);
    let old_start = first.old_start - leading;
    let old_end = last.old_end + trailing;
    output.push(Value::String(format!(
        "@@ -{} +{} @@",
        range(old_start, old_end),
        range(first.new_start - leading, last.new_end + trailing)
    )));
    let mut emit = |prefix: &str, rows: &[&str]| {
        if indexed {
            if !rows.is_empty() {
                output.push(json!([prefix, rows.len()]));
            }
        } else {
            output.extend(
                rows.iter()
                    .map(|line| Value::String(format!("{prefix}{line}"))),
            );
        }
    };
    let mut cursor = old_start;
    for change in changes {
        emit(" ", &old[cursor..change.old_start]);
        emit("-", &old[change.old_start..change.old_end]);
        emit("+", &new[change.new_start..change.new_end]);
        cursor = change.old_end;
    }
    emit(" ", &old[cursor..old_end]);
}

#[cfg(test)]
mod test {
    use super::*;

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
