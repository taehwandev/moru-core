//! owner: materialize nested definitions and explicit contexts from selected modified excerpts;
//! allowed imports: parent line decoder and serde_json;
//! forbidden imports: filesystem, Git, execution, authority and budget decisions;
//! callers/tests: ReviewPacketAssembly and AssemblyTests;
//! verification: path-bound windows, decorators, independent admission and fallback.
use serde_json::Value;

fn bounds(row: &Value) -> Option<(usize, usize)> {
    let start = usize::try_from(row.get("start_line")?.as_u64()?).ok()?;
    let end = usize::try_from(row.get("end_line")?.as_u64()?).ok()?;
    (start > 0 && start <= end).then_some((start, end))
}

// Search the admitted input, not the output. The enclosing function may
// follow this child or exceed the packet budget. Never chain missing spans
// or borrow context, contract or diff lines for a modified definition.
pub(super) fn from_owner<'a>(
    groups: &'a Value,
    files: &Value,
    section: &Value,
    pool: Option<&'a [Value]>,
) -> Option<Vec<&'a str>> {
    let path = section.get("path")?.as_str()?;
    let symbol = section.get("symbol")?.as_str()?;
    let (start, end) = bounds(section)?;
    let expected = match (section["role"].as_str()?, section.get("context_owner")) {
        ("changed" | "helper", None) => None,
        ("context", Some(owner)) if section.get("lines").is_none() => Some(owner.as_str()?),
        _ => return None,
    };
    if !files
        .as_array()?
        .iter()
        .any(|row| row["path"] == path && row["status"] == "modified" && row["role"] == "selected")
    {
        return None;
    }
    let mut found = None;
    for bucket in ["changed", "helpers"] {
        for row in groups.get(bucket)?.as_array()? {
            let parent = row.get(1)?;
            let Some(lines) = parent.get("lines") else {
                continue;
            };
            if parent["path"] != path {
                continue;
            }
            let (first, last) = bounds(parent)?;
            if first >= start || last < end {
                continue;
            }
            let name = parent.get("symbol")?.as_str()?;
            let child = symbol.strip_prefix(name)?.strip_prefix('.')?;
            let lines = lines.as_array()?;
            if name.is_empty()
                || expected.is_some_and(|owner| owner != name)
                || child.is_empty()
                || lines.len() != last - first + 1
                || found.is_some()
            {
                return None;
            }
            found = Some(lines.get(start - first..=end - first)?);
        }
    }
    found?
        .iter()
        .map(|line| super::line_text(line, pool))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn nested_borrowing_needs_one_complete_same_path_ancestor() {
        let files = json!([{"path":"p","role":"selected","status":"modified"}]);
        let groups = json!({"changed":[],"helpers":[["definitions",{
            "path":"p","symbol":"outer","role":"helper","start_line":4,"end_line":7,
            "lines":[0,1,2,3]},{}]]});
        let pool = json!(["outside", "@wrapper", "+한", "tail"]);
        let pool = pool.as_array().unwrap().as_slice();
        let child =
            json!({"path":"p","symbol":"outer.inner","role":"changed","start_line":5,"end_line":6});
        assert_eq!(
            from_owner(&groups, &files, &child, Some(pool)),
            Some(vec!["@wrapper", "+한"])
        );
        for (key, value) in [
            ("path", json!("other")),
            ("symbol", json!("outermost.inner")),
            ("role", json!("context")),
            ("start_line", json!(4)),
            ("end_line", json!(8)),
            ("start_line", json!(false)),
            ("end_line", json!(3)),
        ] {
            let mut bad = child.clone();
            bad[key] = value;
            assert!(from_owner(&groups, &files, &bad, Some(pool)).is_none());
        }
        for lines in [
            json!([0, 1, 2]),
            json!([0, 1, 4, 3]),
            json!([0, true, 1, 3]),
        ] {
            let mut bad = groups.clone();
            bad["helpers"][0][1]["lines"] = lines;
            assert!(from_owner(&bad, &files, &child, Some(pool)).is_none());
        }
        let mut duplicate = groups.clone();
        duplicate["changed"] = groups["helpers"].clone();
        assert!(from_owner(&duplicate, &files, &child, Some(pool)).is_none());
    }

    #[test]
    fn explicit_context_precedes_parent_without_serializing_lookup_metadata() {
        use super::super::ReviewPacketAssembly;
        let input = json!({
            "packet":{"kind":"review_packet","schema_version":1,"context_only":true,"no_execution":true,
                "packet_sha256":"0".repeat(64),"max_bytes":2048,
                "files":[{"path":"p","status":"modified","role":"selected"}],
                "diffs":[],"definitions":[],"contexts":[],"contracts":[],"findings":[]},
            "fixed":[], "groups":{"diffs":[],"findings":[],"contract_excerpts":[],"source_spans":[
                {"path":"p","symbol":"outer","role":"helper","start_line":1,"end_line":3,
                 "lines":["x".repeat(3000),"@wrapper","inner"]},
                {"path":"p","symbol":"outer.inner","role":"context","start_line":2,"end_line":3,
                 "context_owner":"outer"}
            ]}
        });
        let mut literal = input.clone();
        let child = &mut literal["groups"]["source_spans"][1];
        child.as_object_mut().unwrap().remove("context_owner");
        child["lines"] = json!(["@wrapper", "inner"]);
        let expected = ReviewPacketAssembly::build(literal).unwrap();
        assert_eq!(
            expected["packet"]["contexts"][0]["lines"],
            json!(["@wrapper", "inner"])
        );
        assert_eq!(expected["packet"]["omissions"][0]["symbol"], "outer");
        assert_eq!(ReviewPacketAssembly::build(input.clone()), Some(expected));
        for (k, v) in [
            ("context_owner", json!("other")),
            ("role", json!("changed")),
            ("lines", json!(["other"])),
            ("path", json!("q")),
            ("symbol", json!("outermost.inner")),
        ] {
            let mut bad = input.clone();
            bad["groups"]["source_spans"][1][k] = v;
            assert!(ReviewPacketAssembly::build(bad).is_none());
        }
    }

    #[test]
    fn oversized_parent_does_not_prevent_child_admission() {
        use super::super::ReviewPacketAssembly;
        let input = json!({
            "packet":{"kind":"review_packet","schema_version":1,"context_only":true,"no_execution":true,
                "packet_sha256":"0".repeat(64),"max_bytes":2048,
                "files":[{"path":"p","status":"modified","role":"selected"}],
                "diffs":[],"definitions":[],"contexts":[],"contracts":[],"findings":[]},
            "fixed":[], "groups":{"diffs":[],"findings":[],"contract_excerpts":[],"source_spans":[
                {"path":"p","symbol":"outer.inner","role":"changed","start_line":2,"end_line":2},
                {"path":"p","symbol":"outer","role":"changed","start_line":1,"end_line":2,
                 "lines":["x".repeat(3000),"inner"]}
            ]}
        });
        let mut plain = input.clone();
        plain["groups"]["source_spans"][0]["lines"] = json!(["inner"]);
        let expected = ReviewPacketAssembly::build(plain).unwrap();
        assert_eq!(
            expected["packet"]["definitions"][0]["lines"],
            json!(["inner"])
        );
        assert_eq!(expected["packet"]["omissions"][0]["symbol"], "outer");
        assert_eq!(ReviewPacketAssembly::build(input), Some(expected));
    }
}
