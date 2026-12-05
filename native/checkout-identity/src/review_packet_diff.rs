//! owner: unified diff rendering over admitted normalized snapshot lines.
//! allowed imports: bounded JSON and in-memory collections.
//! forbidden imports: filesystem, Git, path admission, providers and authority.
//! callers/tests: ReviewPacket and exact Python/native packet parity fixtures.
//! verification: replacement, insertion, deletion, hunk separation and fallback.
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

const CONTEXT: usize = 3;

pub(crate) fn render(request: &Value) -> Option<Value> {
    let old = lines(&request["old"])?;
    let new = lines(&request["new"])?;
    let before = request["before"].as_str()?;
    let after = request["after"].as_str()?;
    let changes = changes(&old, &new)?;
    if changes.is_empty() {
        return Some(json!({"lines": []}));
    }
    let mut output = vec![format!("--- {before}"), format!("+++ {after}")];
    let mut start = 0;
    for end in 1..=changes.len() {
        if end == changes.len() || changes[end].old_start - changes[end - 1].old_end > 2 * CONTEXT {
            render_hunk(&mut output, &old, &new, &changes[start..end]);
            start = end;
        }
    }
    let mut reply = json!({"lines": output});
    if let Some((definitions, unindexed)) =
        select_definitions(&request["definition_spans"], &changes)
    {
        reply["definitions"] = json!(definitions);
        reply["unindexed"] = json!(unindexed);
    }
    Some(reply)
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
fn changes(old: &[&str], new: &[&str]) -> Option<Vec<Change>> {
    let indices: HashMap<_, _> = new.iter().copied().zip(0..).collect();
    if indices.len() != new.len() || old.iter().collect::<HashSet<_>>().len() != old.len() {
        return None;
    }
    let matches = old
        .iter()
        .enumerate()
        .filter_map(|(i, line)| indices.get(*line).map(|&j| (i, j)));
    let mut changes = Vec::new();
    let (mut old_start, mut new_start) = (0, 0);
    for (old_end, new_end) in matches.chain(std::iter::once((old.len(), new.len()))) {
        if new_end < new_start {
            return None;
        }
        if old_start != old_end || new_start != new_end {
            changes.push(Change {
                old_start,
                old_end,
                new_start,
                new_end,
            });
        }
        old_start = old_end + 1;
        new_start = new_end + 1;
    }
    Some(changes)
}

fn range(start: usize, end: usize) -> String {
    match end - start {
        0 => format!("{start},0"),
        1 => (start + 1).to_string(),
        length => format!("{},{length}", start + 1),
    }
}

fn render_hunk(output: &mut Vec<String>, old: &[&str], new: &[&str], changes: &[Change]) {
    let first = &changes[0];
    let last = &changes[changes.len() - 1];
    let leading = first.old_start.min(CONTEXT);
    let trailing = (old.len() - last.old_end).min(CONTEXT);
    let old_start = first.old_start - leading;
    let old_end = last.old_end + trailing;
    output.push(format!(
        "@@ -{} +{} @@",
        range(old_start, old_end),
        range(first.new_start - leading, last.new_end + trailing)
    ));
    let mut cursor = old_start;
    for change in changes {
        output.extend(
            old[cursor..change.old_start]
                .iter()
                .map(|line| format!(" {line}")),
        );
        output.extend(
            old[change.old_start..change.old_end]
                .iter()
                .map(|line| format!("-{line}")),
        );
        output.extend(
            new[change.new_start..change.new_end]
                .iter()
                .map(|line| format!("+{line}")),
        );
        cursor = change.old_end;
    }
    output.extend(old[cursor..old_end].iter().map(|line| format!(" {line}")));
}

#[cfg(test)]
mod test {
    use super::*;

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
