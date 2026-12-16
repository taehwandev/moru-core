//! owner: documentation reference scanning for changed Markdown links and orphaned removed-doc references.
//! allowed imports: serde_json, std::collections::BTreeSet, std::fs, std::path::{Component, Path, PathBuf}.
//! forbidden imports: subprocesses, writes, network, and review state mutation.
//! callers/tests: scripts/agent_review_doc_references.py and tests/test_agent_review_doc_references.py.
//! verification: exact markdown/backtick link extraction, lexical/canonical resolution, and inline tests.

use serde_json::{json, Value};
use std::collections::BTreeSet;
use std::fs;
use std::path::{Component, Path, PathBuf};

const MAX_CHANGED: usize = 64;
const MAX_TRACKED: usize = 4096;
const MAX_REMOVED: usize = 128;
const MAX_TOTAL_TEXT_BYTES: usize = 512 * 1024;
const EXTERNAL_PREFIXES: [&str; 4] = ["http://", "https://", "mailto:", "#"];

pub(super) fn evaluate(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "review-doc-link-scan" => scan_changed_links(payload),
        "review-doc-orphan-scan" => scan_orphan_references(payload),
        _ => None,
    }
}

fn resolve_from(base_root: &Path, relative: &str) -> PathBuf {
    let mut out = PathBuf::new();
    for comp in base_root.join(relative).components() {
        match comp {
            Component::Prefix(p) => out.push(p.as_os_str()),
            Component::RootDir => out.push(comp.as_os_str()),
            Component::CurDir => {}
            Component::ParentDir => {
                out.pop();
            }
            Component::Normal(part) => out.push(part),
        }
    }
    out
}

fn is_external(target: &str) -> bool {
    EXTERNAL_PREFIXES.iter().any(|p| target.starts_with(p))
}

fn extract_markdown_links(text: &str) -> Vec<&str> {
    let bytes = text.as_bytes();
    let mut out = Vec::new();
    let mut i = 0usize;
    while i < bytes.len() {
        if bytes[i] == b'[' {
            let mut j = i + 1;
            while j < bytes.len() && bytes[j] != b']' { j += 1; }
            if j + 1 < bytes.len() && bytes[j] == b']' && bytes[j + 1] == b'(' {
                let mut k = j + 2;
                while k < bytes.len() && bytes[k].is_ascii_whitespace() { k += 1; }
                if k < bytes.len() && bytes[k] == b'<' { k += 1; }
                let t_start = k;
                while k < bytes.len() && !matches!(bytes[k], b')' | b'>') && !bytes[k].is_ascii_whitespace() {
                    k += 1;
                }
                let t_end = k;
                if t_end > t_start {
                    if k < bytes.len() && bytes[k] == b'>' { k += 1; }
                    let mut closed = false;
                    if k < bytes.len() && bytes[k] == b')' {
                        closed = true;
                        k += 1;
                    } else if k < bytes.len() && bytes[k].is_ascii_whitespace() {
                        while k < bytes.len() && bytes[k].is_ascii_whitespace() { k += 1; }
                        if k < bytes.len() && matches!(bytes[k], b'"' | b'\'' | b'(') {
                            k += 1;
                            while k < bytes.len() && bytes[k] != b')' { k += 1; }
                            if k < bytes.len() && bytes[k] == b')' {
                                closed = true;
                                k += 1;
                            }
                        }
                    }
                    if closed {
                        out.push(&text[t_start..t_end]);
                        i = k;
                        continue;
                    }
                }
            }
        }
        i += 1;
    }
    out
}

fn is_path_body_char(b: u8) -> bool {
    b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.' | b'/' | b'-')
}

fn has_doc_ext(s: &str) -> bool {
    s.ends_with(".md") || s.ends_with(".json") || s.ends_with(".py")
}

fn extract_backtick_paths(text: &str) -> (Vec<&str>, Vec<&str>) {
    let bytes = text.as_bytes();
    let mut rel_paths = Vec::new();
    let mut repo_paths = Vec::new();
    let mut i = 0usize;
    while i < bytes.len() {
        if bytes[i] == b'`' {
            let start = i + 1;
            let mut end = start;
            while end < bytes.len() && bytes[end] != b'`' {
                end += 1;
            }
            if end < bytes.len() && end > start {
                let candidate = &text[start..end];
                if has_doc_ext(candidate) {
                    if let Some(rest) = strip_parent_prefixes(candidate) {
                        if is_valid_tail(rest) {
                            rel_paths.push(candidate);
                        }
                    } else if is_valid_tail(candidate) {
                        repo_paths.push(candidate);
                    }
                }
                i = end + 1;
                continue;
            }
        }
        i += 1;
    }
    (rel_paths, repo_paths)
}

fn strip_parent_prefixes(mut s: &str) -> Option<&str> {
    let mut count = 0usize;
    while let Some(rest) = s.strip_prefix("../") {
        s = rest;
        count += 1;
    }
    if count > 0 { Some(s) } else { None }
}

fn is_valid_tail(s: &str) -> bool {
    let bytes = s.as_bytes();
    !bytes.is_empty()
        && (bytes[0].is_ascii_alphanumeric() || bytes[0] == b'_')
        && bytes[1..].iter().all(|&b| is_path_body_char(b))
}

fn scan_changed_links(payload: &Value) -> Option<Value> {
    let map = payload.as_object()?;
    if map.len() != 3 {
        return None;
    }
    let root_str = map.get("root")?.as_str()?;
    let items = map.get("items")?.as_array()?;
    let repo_roots_arr = map.get("repository_roots")?.as_array()?;
    if root_str.is_empty() || root_str.contains('\0') || items.len() > MAX_CHANGED {
        return None;
    }
    let repo_roots: Vec<&str> = repo_roots_arr.iter().map(Value::as_str).collect::<Option<_>>()?;
    let canonical_root = fs::canonicalize(root_str).unwrap_or_else(|_| PathBuf::from(root_str));
    let mut total_bytes = 0usize;
    let mut broken = Vec::new();
    for item in items {
        let obj = item.as_object()?;
        let relative = obj.get("relative")?.as_str()?;
        let text = obj.get("text")?.as_str()?;
        let vendored = obj.get("vendored")?.as_bool()?;
        total_bytes += text.len();
        if total_bytes > MAX_TOTAL_TEXT_BYTES || relative.contains('\0') {
            return None;
        }
        let doc_parent = resolve_from(&canonical_root, relative)
            .parent()
            .map(Path::to_path_buf)
            .unwrap_or_else(|| canonical_root.clone());
        for target in extract_markdown_links(text) {
            if is_external(target) {
                continue;
            }
            let without_anchor = target.split('#').next().unwrap_or("");
            if !resolve_from(&doc_parent, without_anchor).exists() {
                broken.push(format!("{relative} -> {target}"));
            }
        }
        if vendored {
            continue;
        }
        let (rel_backticks, repo_backticks) = extract_backtick_paths(text);
        for target in rel_backticks {
            if target.contains("/...") {
                continue;
            }
            if !resolve_from(&doc_parent, target).exists() {
                broken.push(format!("{relative} -> {target}"));
            }
        }
        for target in repo_backticks {
            if target.contains("...") || !repo_roots.iter().any(|r| target.starts_with(r)) {
                continue;
            }
            if !resolve_from(&canonical_root, target).exists() {
                broken.push(format!("{relative} -> {target}"));
            }
        }
    }
    Some(json!({"broken": broken}))
}

fn scan_orphan_references(payload: &Value) -> Option<Value> {
    let map = payload.as_object()?;
    if map.len() != 3 {
        return None;
    }
    let root_str = map.get("root")?.as_str()?;
    let removed_arr = map.get("removed")?.as_array()?;
    let tracked_arr = map.get("tracked")?.as_array()?;
    if root_str.is_empty()
        || root_str.contains('\0')
        || removed_arr.len() > MAX_REMOVED
        || tracked_arr.len() > MAX_TRACKED
    {
        return None;
    }
    let targets: Vec<&str> = removed_arr
        .iter()
        .map(Value::as_str)
        .collect::<Option<Vec<_>>>()?
        .into_iter()
        .filter(|p| p.ends_with(".md"))
        .collect();
    if targets.is_empty() {
        return Some(json!({"orphaned": [], "unreadable": []}));
    }
    let target_set: BTreeSet<&str> = targets.iter().copied().collect();
    let canonical_root = fs::canonicalize(root_str).unwrap_or_else(|_| PathBuf::from(root_str));
    let resolved_targets: Vec<(&str, PathBuf)> = targets
        .iter()
        .map(|&t| (t, resolve_from(&canonical_root, t)))
        .collect();

    let mut orphaned = Vec::new();
    let mut unreadable = Vec::new();
    for item in tracked_arr {
        let relative = item.as_str()?;
        if relative.contains('\0') {
            return None;
        }
        if target_set.contains(relative) {
            continue;
        }
        let full_path = Path::new(root_str).join(relative);
        let bytes = match fs::read(&full_path) {
            Ok(b) => b,
            Err(err) => {
                unreadable.push(format!("{relative} ({err})"));
                continue;
            }
        };
        let text = String::from_utf8_lossy(&bytes);
        let doc_parent = resolve_from(&canonical_root, relative)
            .parent()
            .map(Path::to_path_buf)
            .unwrap_or_else(|| canonical_root.clone());
        let md_links = extract_markdown_links(&text);
        let (rel_bt, _) = extract_backtick_paths(&text);
        for &(target, ref abs_target) in &resolved_targets {
            let matched = text.contains(target)
                || md_links.iter().any(|link| {
                    !is_external(link)
                        && resolve_from(&doc_parent, link.split('#').next().unwrap_or(""))
                            == *abs_target
                })
                || rel_bt
                    .iter()
                    .any(|link| resolve_from(&doc_parent, link) == *abs_target);
            if matched {
                orphaned.push(format!("{relative} still references {target}"));
            }
        }
    }
    Some(json!({"orphaned": orphaned, "unreadable": unreadable}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn extracts_markdown_links_with_titles_and_backtick_paths() {
        let md = "See [A](../../a.md \"Title\") and [B](<b.md#sec>) and `../c.md` and `common/d.py`.\n";
        assert_eq!(extract_markdown_links(md), vec!["../../a.md", "b.md#sec"]);
        let (rel, repo) = extract_backtick_paths(md);
        assert_eq!(rel, vec!["../c.md"]);
        assert_eq!(repo, vec!["common/d.py"]);
    }
}
