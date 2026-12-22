//! owner: validate literal diff references in bounded review source pools;
//! allowed imports: parent line decoder, serde_json and std collections;
//! forbidden imports: file reads, Git, admission rules and packet budget decisions;
//! callers/tests: ReviewPacketAssembly and AssemblyTests;
//! verification: byte-exact source text, single-hop references and independent omissions.
use serde_json::Value;
use std::collections::HashSet;

fn slots(bucket: &Value, diff: bool) -> Option<HashSet<usize>> {
    let mut result = HashSet::new();
    for row in bucket.as_array()? {
        let lines = row.get("lines")?;
        if lines.is_object() {
            // The caller checks whole-section size proofs separately.
            continue;
        }
        for entry in lines.as_array()? {
            // Inventory just the literal slots. The parent checks every
            // count and every first-use dictionary before any omission.
            let entries = if diff && entry.is_object() {
                entry.get("slots")?.as_array()?.as_slice()
            } else if diff && entry.is_array() {
                let [slot, _count] = entry.as_array()?.as_slice() else {
                    return None;
                };
                std::slice::from_ref(slot)
            } else {
                std::slice::from_ref(entry)
            };
            for slot in entries {
                result.insert(usize::try_from(slot.as_u64()?).ok()?);
            }
        }
    }
    Some(result)
}

pub(super) fn validate(groups: &Value, pool: &[Value]) -> Option<()> {
    let diffs = slots(groups.get("diffs")?, true)?;
    let sources = slots(groups.get("source_excerpts")?, false)?;
    let mut borrowed = HashSet::new();
    for (slot, row) in pool.iter().enumerate() {
        if row.is_string() {
            continue;
        }
        let parent = usize::try_from(row.as_u64()?).ok()?;
        if parent >= slot
            || !diffs.contains(&parent)
            || diffs.contains(&slot)
            || !sources.contains(&slot)
            || !borrowed.insert(parent)
        {
            return None;
        }
        // Even a section omitted by count must reference a valid literal.
        super::source_literal(row, pool)?;
    }
    (!borrowed.is_empty()).then_some(())
}

#[cfg(test)]
mod tests {
    use super::super::ReviewPacketAssembly;
    use serde_json::json;

    #[test]
    fn source_rows_borrow_one_prefix_from_admitted_diff_literals() {
        let input = json!({
            "packet":{"kind":"review_packet","schema_version":1,"context_only":true,"no_execution":true,
                      "packet_sha256":"0".repeat(64),"max_bytes":2048,
                      "files":[{"status":"modified","path":"p","role":"selected"}],
                      "diffs":[],"definitions":[],"contexts":[],"contracts":[],"findings":[]},
            "fixed":[], "shared_line_pool":[" def f():","-old","++한","+",0,2,3,"+unused"],
            "bounded_groups":{"diffs":[{"path":"p","lines":[0,1,2,3]}],
                "source_excerpts":[{"path":"p","role":"changed","symbol":"f","lines":[4,5,6]}],
                "findings":[], "contract_excerpts":[]}
        });
        let mut plain = input.clone();
        plain.as_object_mut().unwrap().remove("shared_line_pool");
        plain["line_pool"] = json!([
            " def f():",
            "-old",
            "++한",
            "+",
            "def f():",
            "+한",
            "",
            "+unused"
        ]);
        let expected = ReviewPacketAssembly::build(plain).unwrap();
        assert_eq!(
            expected["packet"]["definitions"][0]["lines"],
            json!(["def f():", "+한", ""])
        );
        assert_eq!(ReviewPacketAssembly::build(input.clone()), Some(expected));
        for invalid in [
            json!(false),
            json!(1),
            json!(2),
            json!(4),
            json!(5),
            json!(8),
        ] {
            let mut bad = input.clone();
            bad["shared_line_pool"][4] = invalid;
            assert!(ReviewPacketAssembly::build(bad).is_none());
        }
        let mut bad = input.clone();
        bad["bounded_groups"]["diffs"][0]["lines"] = json!([0, 1, 3]);
        assert!(ReviewPacketAssembly::build(bad).is_none());
        let mut runs = input.clone();
        runs["bounded_groups"]["diffs"][0]["lines"] = json!([[0,3],{"slots":[2,3],"order":" ! !"}]);
        let mut flat = input.clone();
        flat["bounded_groups"]["diffs"][0]["lines"] = json!([0, 0, 0, 2, 3, 2, 3]);
        let result = ReviewPacketAssembly::build(flat).unwrap();
        assert_eq!(ReviewPacketAssembly::build(runs.clone()), Some(result));
        for invalid in [
            json!([[0, 3], 2]),
            json!([[0, 2], 2, 3]),
            json!([[0,3],{"slots":[2,3],"order":" "}]),
            json!([[0,3],{"slots":[2,3,4],"order":" !\""}]),
            json!([[0, 3], [4, 3], 2, 3]),
            json!([[0,3],{"slots":[2,false],"order":" !"},3]),
        ] {
            let mut bad = runs.clone();
            bad["bounded_groups"]["diffs"][0]["lines"] = invalid;
            assert!(ReviewPacketAssembly::build(bad).is_none());
        }
        let mut mixed = input;
        mixed["line_pool"] = json!([]);
        assert!(ReviewPacketAssembly::build(mixed).is_none());
    }
}
