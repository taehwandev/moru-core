//! owner: skill-bundle target path resolution and linked rules worktree ownership via CheckoutIdentity.
//! allowed imports: moru_checkout_identity, serde_json, and read-only std filesystem helpers.
//! forbidden imports: process execution, lifecycle writes, git mutations, and approval bypasses.
//! callers/tests: agent_verification_command, test_agent_verification_command, test_agent_repair_verification.
//! verification: non-existent ancestor walk rejects symlinks and parent-dir traversal; linked worktrees match common-dir.

use moru_checkout_identity::CheckoutIdentity;
use serde_json::{json, Value};
use std::{
    env,
    ffi::OsString,
    fs,
    path::{Component, Path, PathBuf},
};

pub(super) fn resolve(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "existing_file" => {
            let project = Path::new(obj.get("project")?.as_str()?);
            let rules = Path::new(obj.get("rules")?.as_str()?);
            let candidates = obj.get("candidates")?.as_array()?;
            if !(1..=2).contains(&candidates.len()) {
                return None;
            }
            let roots = deepest_roots(project, rules);
            for (index, path) in candidates.iter().enumerate() {
                let Ok(file) = fs::canonicalize(path.as_str()?) else {
                    continue;
                };
                if file.is_file() {
                    for (scope, root) in &roots {
                        if file.starts_with(root) {
                            return Some(json!({"index":index,"owner":scope}));
                        }
                    }
                }
            }
            None
        }
        "skill_bundle_new" => resolve_skill_bundle_new(obj),
        "linked_worktree" => {
            let target = Path::new(obj.get("target")?.as_str()?);
            let rules_root = fs::canonicalize(obj.get("rules")?.as_str()?).ok()?;
            match linked_rules_worktree_root(target, &rules_root) {
                Some(wt_root) => Some(json!({"root": wt_root.to_string_lossy()})),
                None => Some(json!({"root": Value::Null})),
            }
        }
        _ => None,
    }
}

fn resolve_skill_bundle_new(obj: &serde_json::Map<String, Value>) -> Option<Value> {
    let project_root = fs::canonicalize(obj.get("project")?.as_str()?).ok()?;
    let rules_root = fs::canonicalize(obj.get("rules")?.as_str()?).ok()?;
    let raw = expand_tilde(obj.get("target")?.as_str()?.trim())?;
    let name = raw.file_name().and_then(|s| s.to_str()).unwrap_or("");
    if name.is_empty()
        || name == "."
        || name == ".."
        || raw.components().any(|c| matches!(c, Component::ParentDir))
    {
        return Some(json!({"found": false}));
    }
    let candidates = if raw.is_absolute() {
        vec![raw.clone()]
    } else {
        vec![project_root.join(&raw), rules_root.join(&raw)]
    };
    let ordered_roots = deepest_roots(&project_root, &rules_root);
    let compact = obj.get("candidate_owner") == Some(&Value::Bool(true));
    for (index, candidate) in candidates.into_iter().enumerate() {
        let Some((resolved_ancestor, resolved)) = resolve_missing_ancestor(&candidate) else {
            continue;
        };
        for (scope, root) in &ordered_roots {
            if let Ok(rel) = resolved.strip_prefix(root) {
                if compact {
                    return Some(json!({"index":index,"owner":scope}));
                }
                return Some(found_json(&resolved, scope, rel, root));
            }
        }
        if raw.is_absolute() {
            if let Some(wt_root) = linked_rules_worktree_root(&resolved_ancestor, &rules_root) {
                if let Ok(rel) = resolved.strip_prefix(&wt_root) {
                    if compact {
                        return Some(json!({"index":index,"owner":"linked"}));
                    }
                    return Some(found_json(&resolved, "rules", rel, &wt_root));
                }
            }
        }
    }
    Some(json!({"found": false}))
}

fn resolve_missing_ancestor(candidate: &Path) -> Option<(PathBuf, PathBuf)> {
    if fs::symlink_metadata(candidate).is_ok() {
        return None;
    }
    let mut ancestor = candidate.parent()?;
    let mut tail: Vec<OsString> = vec![candidate.file_name()?.to_os_string()];
    while fs::symlink_metadata(ancestor).is_err() {
        let Some(parent) = ancestor.parent() else {
            break;
        };
        if parent == ancestor {
            break;
        }
        if let Some(name) = ancestor.file_name() {
            tail.push(name.to_os_string());
        }
        ancestor = parent;
    }
    let meta = fs::symlink_metadata(ancestor).ok()?;
    if !meta.is_dir() || meta.file_type().is_symlink() {
        return None;
    }
    let resolved_ancestor = fs::canonicalize(ancestor).ok()?;
    let mut resolved = resolved_ancestor.clone();
    for segment in tail.into_iter().rev() {
        resolved.push(segment);
    }
    Some((resolved_ancestor, resolved))
}

fn linked_rules_worktree_root(target: &Path, rules_root: &Path) -> Option<PathBuf> {
    let current = if target.is_dir() {
        target
    } else {
        target.parent()?
    };
    let rules_common = CheckoutIdentity::common_dir(rules_root.to_str()?).ok()??;
    let rules_common_canon = fs::canonicalize(rules_root.join(&rules_common)).ok()?;
    for parent in current.ancestors() {
        let marker = parent.join(".git");
        let Ok(meta) = fs::symlink_metadata(&marker) else {
            continue;
        };
        if !meta.is_file() || meta.file_type().is_symlink() {
            return None;
        }
        let parent_common = CheckoutIdentity::common_dir(parent.to_str()?).ok()??;
        let parent_common_canon = fs::canonicalize(parent.join(&parent_common)).ok()?;
        if parent_common_canon == rules_common_canon {
            return fs::canonicalize(parent).ok();
        }
        return None;
    }
    None
}

fn deepest_roots<'a>(project: &'a Path, rules: &'a Path) -> Vec<(&'static str, &'a Path)> {
    if project.components().count() > rules.components().count() {
        vec![("project", project), ("rules", rules)]
    } else {
        vec![("rules", rules), ("project", project)]
    }
}

fn found_json(resolved: &Path, scope: &str, rel: &Path, root: &Path) -> Value {
    let rel_posix = rel
        .components()
        .filter_map(|c| match c {
            Component::Normal(s) => s.to_str(),
            _ => None,
        })
        .collect::<Vec<_>>()
        .join("/");
    json!({
        "found": true,
        "resolved": resolved.to_string_lossy(),
        "scope": scope,
        "relative": rel_posix,
        "root": root.to_string_lossy(),
    })
}

fn expand_tilde(raw: &str) -> Option<PathBuf> {
    if raw == "~" {
        return Some(PathBuf::from(env::var_os("HOME")?));
    }
    if let Some(rest) = raw.strip_prefix("~/") {
        return Some(PathBuf::from(env::var_os("HOME")?).join(rest));
    }
    Some(PathBuf::from(raw))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resolves_new_nested_skill_target_and_rejects_parent_traversal() {
        let dir = std::env::temp_dir().join(format!("moru-vtres-{}", std::process::id()));
        let _ = fs::create_dir_all(&dir);
        let dir_s = dir.to_string_lossy().into_owned();
        let ok = resolve(&json!({
            "mode": "skill_bundle_new",
            "project": dir_s,
            "rules": dir_s,
            "target": "new_dir/SKILL.md"
        }))
        .unwrap();
        assert_eq!(ok["found"], true);
        assert_eq!(ok["scope"], "rules");
        assert_eq!(ok["relative"], "new_dir/SKILL.md");
        assert_eq!(
            resolve(
                &json!({"mode":"skill_bundle_new","project":dir_s,"rules":dir_s,
                            "target":"new_dir/SKILL.md","candidate_owner":true})
            ),
            Some(json!({"index":0,"owner":"rules"}))
        );
        let bad = resolve(&json!({
            "mode": "skill_bundle_new",
            "project": dir_s,
            "rules": dir_s,
            "target": "../escape.md"
        }))
        .unwrap();
        assert_eq!(bad["found"], false);
        let _ = fs::remove_dir_all(&dir);
    }
}
