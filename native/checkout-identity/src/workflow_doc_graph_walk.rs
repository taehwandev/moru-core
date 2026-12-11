//! owner: selected guidance dependencies in breadth-first order.
//! allowed imports: guarded document reads, raw frontmatter tokens, std and JSON.
//! forbidden imports: corpus scans, workflow state, writes and subprocesses.
//! callers/tests: workflow_doc_graph.py and test_workflow_doc_node_graph.
//! verification: first edge wins, review-only relations, depth and count limits.
use crate::doc_transcript::DocTranscript;
use serde_json::{json, Value};
use std::{collections::HashSet, fs, io::ErrorKind, path::Path};

pub(in super::super) fn expand(input: &Value) -> Option<Value> {
    let root = Path::new(input.get("root")?.as_str()?);
    let seeds = input.get("seeds")?.as_array()?;
    let max_depth = input.get("max_depth")?.as_u64()?;
    let max_docs = usize::try_from(input.get("max_docs")?.as_u64()?).ok()?;
    let review = input.get("include_verification")?.as_bool()?;
    if input.as_object()?.len() != 5
        || !root.is_absolute()
        || !(1..=128).contains(&seeds.len())
        || !(1..=16).contains(&max_depth)
        || !(1..=128).contains(&max_docs)
    {
        return None;
    }
    let root = root.canonicalize().ok()?;
    let mut seen = HashSet::new();
    let mut queue = Vec::new();
    for seed in seeds {
        let name = seed.as_str()?;
        if !relative_markdown(name) || !seen.insert(name.to_owned()) {
            return None;
        }
        queue.push((name.to_owned(), 0));
    }

    let mut rows = Vec::new();
    let mut remaining = 4 * 1024 * 1024u64;
    let mut references = 0;
    let mut index = 0;
    while index < queue.len() && rows.len() < max_docs {
        let (source, depth) = queue[index].clone();
        if depth >= max_depth {
            break;
        }
        let docs =
            DocTranscript::read_document_texts(&root, &[&source], remaining.min(128 * 1024))?;
        if let Some(text) = docs.get(&source).and_then(Value::as_str) {
            remaining = remaining.checked_sub(text.len() as u64)?;
            for (relation, raw) in super::relations(text) {
                references += 1;
                if references > 4096 {
                    return None;
                }
                match relation {
                    "frontmatter:requires" | "frontmatter:refines" => {}
                    "frontmatter:verified_by" if review => {}
                    _ => continue,
                }
                let Some(target) = resolve(&root, &source, raw)? else {
                    continue;
                };
                if seen.insert(target.clone()) {
                    rows.push(json!([index, relation, target]));
                    queue.push((target, depth + 1));
                    if rows.len() == max_docs {
                        break;
                    }
                }
            }
        }
        index += 1;
    }
    Some(json!({"rows": rows}))
}

fn relative_markdown(name: &str) -> bool {
    name.len() <= 4096
        && !name.contains('\0')
        && Path::new(name).extension().is_some_and(|ext| ext == "md")
        && !name.split('/').any(|part| matches!(part, "" | "." | ".."))
}

// Root names win over sibling names. Leave absolute paths, links and unusual
// spellings to Python's Path.resolve rather than guess at their normalization.
fn resolve(root: &Path, source: &str, raw: &str) -> Option<Option<String>> {
    let name = raw.strip_prefix("./").unwrap_or(raw);
    if !relative_markdown(name) || name.contains(['#', '?', '`']) {
        return None;
    }
    let sibling = Path::new(source).parent()?.join(name);
    let rooted = Path::new(name);
    let candidates = (name == raw && sibling != rooted)
        .then_some(rooted)
        .into_iter()
        .chain([sibling.as_path()]);
    for candidate in candidates {
        let path = root.join(candidate);
        match fs::symlink_metadata(&path) {
            Ok(info) if info.is_dir() => continue,
            Ok(info) if info.is_file() && path.canonicalize().ok()? == path => {
                return Some(Some(candidate.to_str()?.to_owned()));
            }
            Err(err) if matches!(err.kind(), ErrorKind::NotFound | ErrorKind::NotADirectory) => {}
            _ => return None,
        }
    }
    Some(None)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn local_and_rooted_dependencies_keep_first_reachable_source() {
        let root = std::env::temp_dir().join(format!("moru-doc-walk-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        fs::create_dir(root.join("docs")).unwrap();
        let write = |name: &str, header: &str| {
            fs::write(root.join(name), format!("---\n{header}\n---\n")).unwrap()
        };
        write(
            "docs/a.md",
            "requires: b.md\nrefines: ./b.md\nverified_by: v.md",
        );
        write("b.md", "requires: [docs/a.md, c.md]");
        write("docs/b.md", "refines: c.md");
        write("c.md", "requires: absent.md");
        write("v.md", "");
        let mut request = json!({"root": root, "seeds": ["docs/a.md"], "include_verification": false,
                                "max_docs": 24, "max_depth": 4});
        let first = json!([0, "frontmatter:requires", "b.md"]);
        let second = json!([0, "frontmatter:refines", "docs/b.md"]);
        assert_eq!(
            expand(&request),
            Some(json!({"rows": [
                first, second, [1, "frontmatter:requires", "c.md"]
            ]}))
        );
        request["include_verification"] = json!(true);
        request["max_depth"] = json!(1);
        assert_eq!(
            expand(&request),
            Some(json!({"rows": [
                first, second, [0, "frontmatter:verified_by", "v.md"]
            ]}))
        );
        request["max_docs"] = json!(1);
        assert_eq!(expand(&request), Some(json!({"rows": [first]})));
        request["seeds"] = json!(["../a.md"]);
        assert!(expand(&request).is_none());
        fs::remove_dir_all(root).unwrap();
    }
}
