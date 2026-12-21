//! owner: materialize selected source spans from admitted full-file insertions.
//! allowed imports: serde_json and in-memory line slices.
//! forbidden imports: Git, file reads, execution, authority and packet policy.
//! callers/tests: ReviewPacketAssembly and test_agent_review_packet_assembly.
//! verification: reject malformed ranges and preserve decorations and literal plus signs.
use serde_json::Value;

// Assembly uses the admitted diff even if the output budget dropped it.
// Materialize only requested spans that survived priority and coverage checks.
pub(super) fn added_excerpt(diff: &Value, section: &Value) -> Option<Value> {
    let path = section.get("path")?.as_str()?;
    let start = usize::try_from(section.get("start_line")?.as_u64()?).ok()?;
    let end = usize::try_from(section.get("end_line")?.as_u64()?).ok()?;
    let [before, after, hunk, rows @ ..] = diff.get("lines")?.as_array()?.as_slice() else {
        return None;
    };
    let expected = match rows.len() {
        0 => return None,
        1 => "@@ -0,0 +1 @@".to_owned(),
        count => format!("@@ -0,0 +1,{count} @@"),
    };
    if start == 0
        || end < start
        || diff.get("path")?.as_str()? != path
        || before.as_str()? != format!("--- a/{path}")
        || after.as_str()? != format!("+++ b/{path}")
        || hunk.as_str()? != expected
    {
        return None;
    }
    let lines = rows
        .get(start - 1..end)?
        .iter()
        .map(|row| Some(Value::from(row.as_str()?.strip_prefix('+')?)))
        .collect::<Option<Vec<_>>>()?;
    Some(Value::Array(lines))
}

#[cfg(test)]
mod tests {
    use super::added_excerpt;
    use serde_json::json;

    #[test]
    fn added_spans_use_one_based_inclusive_lines_and_require_a_full_insertion() {
        let mut diff =
            json!({"path":"p", "lines":["--- a/p","+++ b/p","@@ -0,0 +1,3 @@","+x","++한글","+"]});
        let section = json!({"path":"p","start_line":2,"end_line":3});
        assert_eq!(added_excerpt(&diff, &section), Some(json!(["+한글", ""])));
        for (start, end) in [(0, 1), (2, 1), (1, 4)] {
            assert!(added_excerpt(
                &diff,
                &json!({"path":"p","start_line":start,"end_line":end})
            )
            .is_none());
        }
        diff["lines"][2] = json!("@@ -1 +1,3 @@");
        assert!(added_excerpt(&diff, &section).is_none());
        diff["lines"][2] = json!("@@ -0,0 +1,3 @@");
        diff["lines"][4] = json!(" context");
        assert!(added_excerpt(&diff, &section).is_none());
    }
}
