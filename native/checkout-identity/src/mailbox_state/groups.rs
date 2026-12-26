//! owner: bounded workspace membership resolution for mailbox callbacks;
//! allowed imports: std, serde_json, DiscoveryFs, LocalState, Renderer;
//! forbidden imports: delivery, mutations and runtime dispatch;
//! callers/tests: Mailboxes and test_native_prompt_groups;
//! verification: isolated empty and pending sibling differential cases.
use super::{DiscoveryFs, State};
use crate::statusline::Renderer;
use serde_json::Value;
use std::{
    env, fs,
    path::{Path, PathBuf},
};

// The bridge reads HOME independently of MORU_STATE_HOME. Stop and legacy
// delivery only prove non-membership. Prompt delivery also checks siblings.
pub(super) fn siblings(project: &Path, prompt: bool) -> Option<Vec<PathBuf>> {
    if env::var_os("MORU_PROJECTS_JSON").is_some_and(|v| !v.is_empty()) {
        return None;
    }
    let home = PathBuf::from(env::var_os("HOME")?);
    if !home.is_absolute() {
        return None;
    }
    let registry = home.join(".moru/projects.json");
    State::safe_path(&home, &registry)?;
    match fs::symlink_metadata(&registry) {
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => return Some(Vec::new()),
        Ok(meta) if meta.is_file() => {}
        _ => return None,
    }
    let data: Value = serde_json::from_str(&State::read(&registry, 256 * 1024)?).ok()?;
    let mut remaining = 64;
    let mut matched = None;
    let mut visit = |id: &str, spec: &Value| -> Option<()> {
        let mut members = literal_members(id, spec, &mut remaining, prompt)?;
        if members.iter().any(|p| p == project) {
            // A map may not preserve Python insertion order. Never guess
            // which group wins if the project occurs in more than one.
            if !prompt || matched.is_some() {
                return None;
            }
            members.retain(|p| p != project);
            if members.len() > 15 {
                return None;
            }
            matched = Some(members);
        }
        Some(())
    };
    match data.as_object()?.get("workspace_groups") {
        None => {}
        Some(Value::Object(groups)) if groups.len() <= 32 => {
            for (id, spec) in groups {
                visit(id, spec)?;
            }
        }
        Some(Value::Array(groups)) if groups.len() <= 32 => {
            for spec in groups {
                let id = spec.get("id").or_else(|| spec.get("name"))?.as_str()?;
                visit(id, spec)?;
            }
        }
        _ => return None,
    }
    Some(matched.unwrap_or_default())
}

fn aliases(value: &Value) -> bool {
    value
        .as_array()
        .is_some_and(|items| items.len() <= 64 && items.iter().all(Value::is_string))
}

fn literal_members(
    id: &str,
    spec: &Value,
    remaining: &mut usize,
    prompt: bool,
) -> Option<Vec<PathBuf>> {
    if Renderer::strip(id).is_empty() {
        return None;
    }
    for (key, value) in spec.as_object()? {
        match key.as_str() {
            "members" => {}
            "aliases" if prompt && aliases(value) => {}
            "id" | "name" | "lead_role" if !Renderer::strip(value.as_str()?).is_empty() => {}
            _ => return None,
        }
    }
    let members = spec.get("members")?.as_array()?;
    if members.is_empty() {
        return None;
    }
    *remaining = remaining.checked_sub(members.len())?;
    let mut paths = Vec::new();
    for member in members {
        // resolve_group_and_siblings ignores aliases on literal roots. Named
        // projects and mixed path sources still need Python's resolution.
        let mut raw = None;
        for (key, value) in member.as_object()? {
            match key.as_str() {
                "root" | "path" if raw.is_none() => raw = Some(value.as_str()?),
                "role" if !Renderer::strip(value.as_str()?).is_empty() => {}
                "aliases" if prompt && aliases(value) => {}
                _ => return None,
            }
        }
        let raw = raw?;
        let path = Path::new(raw);
        if !path.is_absolute()
            || raw.starts_with("//")
            || raw != Renderer::strip(raw)
            || raw.len() > 4096
            || raw.chars().any(char::is_control)
            || path.components().count() > 64
        {
            return None;
        }
        if DiscoveryFs::resolve_allow_missing(path)? != path {
            return None;
        }
        match fs::symlink_metadata(path) {
            Ok(meta) if meta.is_dir() => {
                if !paths.iter().any(|p| p == path) {
                    paths.push(path.to_owned());
                }
            }
            Err(e) if prompt && e.kind() == std::io::ErrorKind::NotFound => {}
            _ => return None,
        }
    }
    Some(paths)
}
