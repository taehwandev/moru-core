//! Owner: bounded name matching and frozen test inventory for loop verification.
//! Allowed: serde_json and read-only directory metadata.
//! Forbidden: following symlink directories, opening test contents, writes or execution.
//! Callers/tests: LoopCheck.validate, LoopCheck.run and test_agent_loop_check.
//! Verification: ordinary filename globs and decline before uncertain inputs.
use serde_json::{json, Value};
use std::{
    collections::HashSet,
    fs,
    path::{Component, Path},
};

const MAX_ENTRIES: usize = 5_000;

pub(crate) fn select(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 5 {
        return None;
    }
    let project = Path::new(payload.get("project")?.as_str()?);
    if !project.is_absolute() || project.canonicalize().ok()? != project {
        return None;
    }
    let directory = payload.get("directory")?.as_str()?;
    if directory.is_empty() {
        return None;
    }
    let mut root = project.to_path_buf();
    for component in Path::new(directory).components() {
        match component {
            Component::CurDir => continue,
            Component::Normal(name) => root.push(name),
            _ => return None,
        }
        if !fs::symlink_metadata(&root).ok()?.is_dir() {
            return None;
        }
    }
    let regression = payload.get("regression_pattern")?.as_str()?;
    let goal = payload.get("goal_pattern")?.as_str()?;
    let shared = regression == goal;
    let regression = Pattern::new(regression)?;
    let goal = Pattern::new(goal)?;
    let frozen = payload.get("verifiers")?.as_array()?;
    if !(1..=64).contains(&frozen.len()) {
        return None;
    }
    let frozen = frozen
        .iter()
        .map(Value::as_str)
        .collect::<Option<HashSet<_>>>()?;
    let mut entries = 0;
    let mut selected = [0, 0];
    let mut pending = vec![root];
    while let Some(directory) = pending.pop() {
        if !fs::symlink_metadata(&directory).ok()?.is_dir() {
            return None;
        }
        for entry in fs::read_dir(directory).ok()? {
            entries += 1;
            if entries > MAX_ENTRIES {
                return None;
            }
            let entry = entry.ok()?;
            let kind = entry.file_type().ok()?;
            if kind.is_symlink() {
                return None;
            }
            if kind.is_dir() {
                pending.push(entry.path());
                continue;
            }
            let filename = entry.file_name();
            let name = filename.to_str()?;
            let first = regression.matches(name);
            let matches = [first, if shared { first } else { goal.matches(name) }];
            if matches.iter().any(|hit| *hit) {
                let path = entry.path();
                let relative = path.strip_prefix(project).ok()?.to_str()?;
                if !kind.is_file() || !frozen.contains(relative) {
                    return None;
                }
                for (count, hit) in selected.iter_mut().zip(matches) {
                    if hit {
                        *count += 1;
                    }
                }
            }
        }
    }
    Some(json!({"regression": selected[0], "goal": selected[1]}))
}

#[cfg(test)]
#[path = "loop_frozen_selection_tests.rs"]
mod tests;

struct Pattern<'a> {
    prefix: &'a str,
    middle: Vec<&'a str>,
    suffix: Option<&'a str>,
}

impl<'a> Pattern<'a> {
    fn new(pattern: &'a str) -> Option<Self> {
        if pattern.len() > 240
            || !pattern.is_ascii()
            || !pattern.ends_with(".py")
            || pattern.bytes().any(|byte| b"[]?/\\\n".contains(&byte))
        {
            return None;
        }
        let mut parts = pattern.split('*');
        let prefix = parts.next()?;
        let suffix = parts.next_back();
        let middle = parts.filter(|part| !part.is_empty()).collect();
        Some(Self {
            prefix,
            middle,
            suffix,
        })
    }

    fn matches(&self, name: &str) -> bool {
        let Some(suffix) = self.suffix else {
            return name == self.prefix;
        };
        // Reserve both ends before consuming the earliest non-overlapping
        // occurrence of each interior literal. Adjacent stars match one gap.
        let Some(mut rest) = name
            .strip_prefix(self.prefix)
            .and_then(|tail| tail.strip_suffix(suffix))
        else {
            return false;
        };
        for &part in &self.middle {
            let Some((_, tail)) = rest.split_once(part) else {
                return false;
            };
            rest = tail;
        }
        true
    }
}
