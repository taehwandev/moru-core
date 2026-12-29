//! owner: gate structure preview admission; allowed imports: bounded Git and local reads;
//! forbidden imports: state changes and Python; callers/tests: gate_state, test_native_gate_lifecycle;
//! verification: clean and Markdown comparisons with committed rule changes.
use super::{Binding, Git};
use serde_json::{json, Value};
use std::{fs, io::ErrorKind, path::Path};

const RULES: &str = ".agents/structure-rules.json";

// Follow agent_structure_rule_config.resolve_structure_config_base_ref.
fn base(project: &Path) -> Option<String> {
    let git = |args: &[&str]| Git::git(project, args, 4096);
    let (branch, status) = git(&["rev-parse", "--abbrev-ref", "HEAD"])?;
    if status != 0 {
        return None;
    }
    let branch = std::str::from_utf8(&branch).ok()?.trim();
    let (remote, status) = git(&["symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"])?;
    let mut refs = Vec::new();
    match status {
        0 => {
            let name = std::str::from_utf8(&remote)
                .ok()?
                .trim()
                .strip_prefix("refs/remotes/")?;
            if name.starts_with('-') || name.is_empty() {
                return None;
            }
            refs.push(name);
        }
        1 => (),
        _ => return None,
    }
    refs.extend(["origin/develop", "origin/main", "origin/master"]);
    refs.extend(
        ["develop", "main", "master"]
            .into_iter()
            .filter(|r| *r != branch),
    );
    let suffixes: Vec<_> = refs.iter().map(|r| format!("{r}/HEAD")).collect();
    let mut query = vec!["show-ref", "--quiet", "--"];
    query.extend_from_slice(&refs);
    query.extend(suffixes.iter().map(String::as_str));
    match git(&query)?.1 {
        1 => return Some("HEAD".into()),
        0 => (),
        _ => return None,
    }
    for candidate in refs {
        match git(&["rev-parse", "--verify", "--quiet", candidate])?.1 {
            1 => continue,
            0 => (),
            _ => return None,
        }
        let (sha, status) = git(&["merge-base", "HEAD", candidate])?;
        if status == 1 {
            continue;
        }
        let sha = std::str::from_utf8(&sha).ok()?.trim();
        if status != 0 || sha.len() != 40 || !sha.bytes().all(|b| b.is_ascii_hexdigit()) {
            return None;
        }
        return Some(sha.into());
    }
    Some("HEAD".into())
}

pub(super) fn empty_policy(project: &Path) -> Option<()> {
    let absent = |name: &str| matches!(fs::symlink_metadata(project.join(name)), Err(e) if e.kind() == ErrorKind::NotFound);
    if !absent(".moru/structure-rules.json") {
        return None;
    }
    let base = base(project)?;
    let (tree, status) = Git::git(project, &["ls-tree", &base, "--", RULES], 512)?;
    if status != 0 {
        return None;
    }
    if tree.is_empty() {
        return absent(RULES).then_some(());
    }
    // Even an empty configuration emits a warning under HEAD fallback.
    if base == "HEAD" || !tree.starts_with(b"100644 blob ") {
        return None;
    }
    let local = Binding::read(&project.join(RULES))?;
    let (blob, status) = Git::git(project, &["show", &format!("{base}:{RULES}")], 4096)?;
    if status != 0 || blob != local.as_bytes() {
        return None;
    }
    let config: Value = serde_json::from_str(&local).ok()?;
    (config == json!({}) || config == json!({"limits":{}})).then_some(())
}
