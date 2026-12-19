//! owner: bounded Markdown graph reads and target indices in source order.
//! allowed imports: scoped document reader, raw token parser, std and JSON.
//! forbidden imports: graph policy, writes, subprocesses and network access.
//! callers/tests: workflow_doc_graph_refs.py, graph cache and node graph tests.
//! verification: root shadows, relative paths, mixed rows and relation order.
use crate::doc_transcript::DocTranscript;
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    fs,
    io::ErrorKind,
    path::Path,
};

// A declined source stays in the inventory. It cannot establish that a
// root name exists, and must not be mistaken for a missing root name.
type Sources<'a> = HashMap<&'a str, Option<usize>>;

// Local links start at the source parent. They never use root shadowing.
fn local_presence(input: &Value) -> Option<Value> {
    let root = Path::new(input.get("root")?.as_str()?);
    let paths = input.get("local_targets")?.as_array()?;
    if input.as_object()?.len() != 2 || paths.len() > 4096 || !root.is_absolute() {
        return None;
    }
    let root = root.canonicalize().ok()?;
    let mut directories = HashSet::new();
    let mut results = Vec::with_capacity(paths.len());
    for raw in paths {
        let name = raw.as_str()?;
        let mut path = root.clone();
        let parts: Vec<_> = Path::new(name).components().take(65).collect();
        if parts.len() > 64 || name.len() > 4096 {
            results.push(None);
            continue;
        }
        let mut found = Some(true);
        for (index, part) in parts.iter().enumerate() {
            match part {
                std::path::Component::Normal(name) => path.push(name),
                std::path::Component::CurDir => continue,
                std::path::Component::ParentDir if path != root => {
                    path.pop();
                    continue;
                }
                _ => {
                    found = None;
                    break;
                }
            }
            if directories.contains(&path) {
                continue;
            }
            match fs::symlink_metadata(&path) {
                Ok(info) if info.is_dir() => {
                    directories.insert(path.clone());
                }
                Ok(info) if info.is_file() && index + 1 == parts.len() => {}
                Err(err) if err.kind() == ErrorKind::NotFound && index + 1 == parts.len() => {
                    found = Some(false);
                }
                _ => {
                    found = None;
                    break;
                }
            }
        }
        results.push(found);
    }
    Some(json!({"presence": results}))
}

pub(super) fn graph_rows(input: &Value) -> Option<Value> {
    if input.get("local_targets").is_some() {
        return local_presence(input);
    }
    let paths = input.get("paths")?.as_array()?;
    let root = Path::new(input.get("root")?.as_str()?);
    if let Some(pairs) = input.get("references") {
        return reference_batch(root, paths, pairs.as_array()?, input.get("groups"));
    }
    if input.as_object()?.len() != 2 || paths.len() > 4096 || !root.is_absolute() {
        return None;
    }
    let root = root.canonicalize().ok()?;
    let mut read_bytes = 0;
    let mut budget = super::super::markdown_validation::response_budget::Budget::new(900 * 1024);
    let mut rows = Vec::with_capacity(paths.len());
    let mut sources = Sources::new();
    for path in paths {
        let name = path.as_str()?;
        let parsed = DocTranscript::read_documents(&root, &[name])
            .and_then(|texts| {
                let text = texts.get(name)?.as_str()?;
                read_bytes += text.len();
                (text.len() <= 32 * 1024 && read_bytes <= 16 * 1024 * 1024)
                    .then(|| super::row(text, true))
            })
            .unwrap_or(Value::Null);
        if read_bytes > 16 * 1024 * 1024 || !budget.accepts(&parsed, 1) {
            return None;
        }
        let admitted = (!parsed.is_null()).then_some(rows.len());
        if sources.insert(name, admitted).is_some() {
            return None;
        }
        rows.push(parsed);
    }
    // Only project complete rows. An ambiguous token keeps the original
    // tokens for Python resolution without another document read.
    for (path, row) in paths.iter().zip(&mut rows) {
        if let Some(projected) = project(&root, path.as_str()?, row, &sources) {
            *row = projected;
        }
    }
    let mut result = json!({});
    result["rows"] = Value::Array(rows);
    Some(result)
}

// Resolve references from an existing text snapshot without reading it again.
// Null defers an ambiguous token; -1 means an absent target.
fn reference_batch(
    root: &Path,
    paths: &[Value],
    pairs: &[Value],
    groups: Option<&Value>,
) -> Option<Value> {
    if !root.is_absolute() || paths.len() > 4096 || pairs.len() > 8192 {
        return None;
    }
    let root = root.canonicalize().ok()?;
    let mut sources = Sources::new();
    for (index, path) in paths.iter().enumerate() {
        let name = path.as_str()?;
        if name.len() > 4096
            || name.split('/').any(|part| matches!(part, "" | "." | ".."))
            || sources.insert(name, Some(index)).is_some()
        {
            return None;
        }
    }
    let mut resolved = Vec::with_capacity(pairs.len());
    for pair in pairs {
        let [source, raw] = pair.as_array()?.as_slice() else {
            return None;
        };
        let source = paths
            .get(usize::try_from(source.as_u64()?).ok()?)?
            .as_str()?;
        let raw = raw.as_str()?;
        let answer = match target(&root, source, raw, &sources) {
            Some(Some(index)) => json!(index),
            Some(None) => json!(-1),
            None => Value::Null,
        };
        resolved.push(answer);
    }
    let mut output = json!({"resolved": resolved});
    if let Some(groups) = groups {
        let groups = groups.as_array()?;
        if groups.len() > paths.len()
            || groups
                .iter()
                .map(|g| g.as_array().map_or(0, Vec::len))
                .sum::<usize>()
                > 16384
        {
            return None;
        }
        let rows: Vec<_> = groups.iter().map(|g| project_slots(g, &resolved)).collect();
        output["groups"] = json!(rows);
    }
    Some(output)
}

// Flags are supplied by the caller. Preserve occurrences for diagnostics and
// ordered edges, even when several relations share a single resolved token.
fn project_slots(group: &Value, resolved: &[Value]) -> Option<Value> {
    let (mut targets, mut missing, mut edges) = (Vec::new(), Vec::new(), Vec::new());
    let mut seen = HashSet::new();
    for (slot, row) in group.as_array()?.iter().enumerate() {
        let [index, flags] = row.as_array()?.as_slice() else {
            return None;
        };
        let flags = flags.as_u64()?;
        let target = resolved
            .get(usize::try_from(index.as_u64()?).ok()?)?
            .as_i64()?;
        if flags > 2 {
            return None;
        }
        if target < 0 {
            if flags != 0 {
                missing.push(slot);
            }
        } else {
            if seen.insert(target) {
                targets.push(target);
            }
            if flags == 2 {
                edges.push(target);
            }
        }
    }
    Some(json!([targets, missing, edges]))
}

fn project(root: &Path, source: &str, row: &Value, sources: &Sources<'_>) -> Option<Value> {
    let resolve = |raw: &Value| target(root, source, raw.as_str()?, sources);
    let mut seen = HashSet::new();
    let mut targets = Vec::new();
    let mut relations = Vec::new();
    for raw in row["links"]
        .as_array()?
        .iter()
        .chain(row["inline"].as_array()?)
    {
        if let Some(index) = resolve(raw)? {
            if seen.insert(index) {
                targets.push(index);
            }
        }
    }
    for pair in row["relations"].as_array()? {
        if let Some(index) = resolve(&pair[1])? {
            relations.push((pair[0].as_str()?, index));
        }
    }
    Some(json!({"targets": targets, "relations": relations}))
}

// None defers the row. Some(None) means the reference adds no edge.
fn target(root: &Path, source: &str, raw: &str, sources: &Sources<'_>) -> Option<Option<usize>> {
    if raw.len() > 4096
        || !raw.ends_with(".md")
        || raw.starts_with('/')
        || raw.contains(['#', '?', '\0', '\\', '\'', '"', '`'])
        || raw.chars().any(super::whitespace)
    {
        return None;
    }
    if raw.contains("://") {
        return Some(None);
    }
    let explicit = raw.starts_with("./") || raw.starts_with("../");
    if !explicit {
        if raw.split('/').any(|part| matches!(part, "" | "." | "..")) {
            return None;
        }
        if let Some(rooted) = sources.get(raw) {
            return rooted.map(Some);
        }
    }
    let mut sibling = Path::new(source).parent()?.to_path_buf();
    for part in raw.split('/') {
        match part {
            "." => {}
            ".." if sibling.pop() => {}
            ".." | "" => return None,
            name => sibling.push(name),
        }
    }
    let Some(index) = sources.get(sibling.to_str()?) else {
        return Some(None);
    };
    if !explicit {
        // An ignored root entry (even a directory) shadows a sibling. Never
        // follow an unadmitted link or descend into an unlisted parent.
        if raw.contains('/') {
            return None;
        }
        match fs::symlink_metadata(root.join(raw)) {
            Ok(info) if info.is_symlink() => return None,
            Ok(_) => return Some(None),
            Err(error) if error.kind() == ErrorKind::NotFound => {}
            Err(_) => return None,
        }
    }
    index.map(Some)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn repeated_slots_preserve_diagnostics_and_edges() {
        let rows = [json!(1), json!(-1), Value::Null];
        let group = json!([[0, 2], [1, 1], [1, 2], [0, 2], [1, 0]]);
        assert_eq!(
            project_slots(&group, &rows),
            Some(json!([[1], [1, 2], [1, 1]]))
        );
        assert!(project_slots(&json!([[2, 1]]), &rows).is_none());
    }

    fn batch(body: &str, shadow: bool) -> Value {
        let root = std::env::temp_dir().join(format!(
            "moru-targets-{}-{:?}",
            std::process::id(),
            std::thread::current().id()
        ));
        fs::create_dir(&root).unwrap();
        fs::create_dir(root.join("docs")).unwrap();
        let names = [
            "root.md",
            "docs/root.md",
            "docs/start.md",
            "docs/solo.md",
            "missing.md",
        ];
        for name in &names[..4] {
            fs::write(root.join(name), if *name == names[2] { body } else { "" }).unwrap();
        }
        if shadow {
            fs::write(root.join("solo.md"), "excluded").unwrap();
        }
        let local = super::super::extract(&json!({
            "root": root, "local_targets": ["docs/solo.md", "docs/../root.md", "missing.md", "../x", "/x"]
        }));
        assert_eq!(
            local,
            Some(json!({"presence": [true, true, false, null, null]}))
        );
        let refs = super::super::extract(&json!({"root": root, "paths": names,
            "references":[[2,"root.md"],[2,"./root.md"],[2,"solo.md"],[2,"gone.md"],[2,"/x.md"]]}));
        let solo = if shadow { -1 } else { 3 };
        assert_eq!(refs, Some(json!({"resolved":[0,1,solo,-1,null]})));
        let result = super::super::extract(&json!({"root": root, "paths": names}));
        fs::remove_dir_all(root).unwrap();
        result.unwrap()["rows"].take()
    }

    #[test]
    fn rooted_target_precedes_same_named_sibling() {
        assert_eq!(batch("[x](root.md)", false)[2]["targets"], json!([0]));
    }

    #[test]
    fn explicit_relative_targets_start_at_source_parent() {
        let rows = batch("[x](./root.md) [y](../root.md)", false);
        assert_eq!(rows[2]["targets"], json!([1, 0]));
    }

    #[test]
    fn absent_root_permits_bare_sibling() {
        assert_eq!(batch("[x](solo.md)", false)[2]["targets"], json!([3]));
    }

    #[test]
    fn excluded_root_shadows_only_implicit_sibling() {
        assert_eq!(batch("[x](solo.md)", true)[2]["targets"], json!([]));
        assert_eq!(batch("[x](./solo.md)", true)[2]["targets"], json!([3]));
    }

    #[test]
    fn links_win_over_inline_duplicates_after_resolution() {
        let rows = batch(
            "`./solo.md` [x](root.md) `../root.md` [y](./root.md)",
            false,
        );
        assert_eq!(rows[2]["targets"], json!([0, 1, 3]));
    }

    #[test]
    fn ordered_relations_keep_labels_and_repeated_targets() {
        let rows = batch(
            "---\nrequires: root.md\nrefines: ./root.md\nrequires: root.md\n---\n",
            false,
        );
        assert_eq!(
            rows[2]["relations"],
            json!([
                ["frontmatter:requires", 0],
                ["frontmatter:refines", 1],
                ["frontmatter:requires", 0]
            ])
        );
    }

    #[test]
    fn fragments_resolve_but_titles_urls_and_unknown_targets_add_no_edges() {
        let rows = batch(
            "[x](root.md#anchor) [y](solo.md title) [z](https://example.test/root.md) `absent.md`",
            false,
        );
        assert_eq!(rows[2]["targets"], json!([0]));
    }

    #[test]
    fn ambiguous_target_keeps_all_tokens_for_just_its_row() {
        let rows = batch("[x](root.md) [y](/absolute.md)", false);
        assert_eq!(rows[2]["links"], json!(["root.md", "/absolute.md"]));
        assert!(rows[2].get("targets").is_none());
        assert_eq!(rows[0], json!({"targets": [], "relations": []}));
    }

    #[test]
    fn missing_source_is_neither_readable_nor_an_absent_root() {
        let rows = batch("[x](missing.md)", false);
        assert!(rows[4].is_null());
        assert_eq!(rows[2]["links"], json!(["missing.md"]));
    }

    #[test]
    fn escaping_reference_defers_instead_of_traversing() {
        let rows = batch("[x](../../root.md)", false);
        assert_eq!(rows[2]["links"], json!(["../../root.md"]));
    }
}
