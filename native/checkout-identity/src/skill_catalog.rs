//! owner: canonical skill catalog discovery and doc-path ID inventory.
//! allowed imports: std filesystem/collections/path, JSON, Python whitespace.
//! forbidden imports: writes, locks, authority decisions, network, subprocesses.
//! callers/tests: completion probe, agent_skill_catalog, test_agent_skill_catalog.
//! verification: container rules, symlink escapes, PRUNED_RUN_STATE parity, aliases.
use crate::text::Text;
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    ffi::OsStr,
    fs,
    path::{Component, Path, PathBuf},
};

const PROJECT_SKILL_ROOTS: [&str; 5] = [
    ".agents/shared/llm-skills",
    ".agents/local/skills",
    ".agent/skills",
    ".agents/skills",
    ".codex/skills",
];

pub(super) struct SkillCatalog;

impl SkillCatalog {
    pub(super) fn canonical(payload: &Value) -> Option<Value> {
        let project_raw = payload.get("project")?.as_str()?;
        let rules_raw = payload.get("rules")?.as_str()?;
        if project_raw.is_empty()
            || rules_raw.is_empty()
            || project_raw.contains('\0')
            || rules_raw.contains('\0')
        {
            return None;
        }
        let project = Path::new(project_raw);
        let rules = Path::new(rules_raw);
        if !project.is_absolute() || !rules.is_absolute() {
            return None;
        }
        if let Some(paths) = payload.get("paths") {
            let loaded = Self::ids_from_paths(paths)?;
            return Some(json!({"ids": Self::canonical_ids(project, rules)?, "loaded": loaded}));
        }
        Some(json!({"ids": Self::canonical_ids(project, rules)?}))
    }

    pub(super) fn doc_paths(payload: &Value) -> Option<Value> {
        Some(json!({"ids": Self::ids_from_paths(payload.get("paths")?)?}))
    }

    fn ids_from_paths(paths: &Value) -> Option<BTreeSet<String>> {
        let mut ids = BTreeSet::new();
        for item in paths.as_array()? {
            let raw = item.as_str()?;
            if let Some(skill_id) = Self::skill_id_from_doc_path(raw) {
                ids.insert(skill_id);
            }
        }
        Some(ids)
    }

    fn canonical_ids(project: &Path, rules: &Path) -> Option<BTreeSet<String>> {
        let mut ids = BTreeSet::new();
        if rules.is_dir() {
            let rules_resolved = fs::canonicalize(rules).ok()?;
            Self::skill_ids_under(&rules_resolved, &rules_resolved, &mut ids)?;
        }
        if project.exists() {
            let project_resolved = fs::canonicalize(project).ok()?;
            for relative in PROJECT_SKILL_ROOTS {
                let skill_root = project_resolved.join(relative);
                if !skill_root.is_dir() {
                    continue;
                }
                let resolved_skill_root = fs::canonicalize(&skill_root).ok()?;
                if resolved_skill_root.starts_with(&project_resolved) {
                    Self::skill_ids_under(&skill_root, &resolved_skill_root, &mut ids)?;
                }
            }
        }
        Some(ids)
    }

    fn skill_ids_under(
        root: &Path,
        resolved_root: &Path,
        ids: &mut BTreeSet<String>,
    ) -> Option<()> {
        if !root.is_dir() {
            return Some(());
        }
        let mut stack = vec![root.to_path_buf()];
        while let Some(directory) = stack.pop() {
            let Ok(entries) = fs::read_dir(&directory) else {
                continue;
            };
            for entry in entries.flatten() {
                let Ok(file_type) = entry.file_type() else {
                    continue;
                };
                let name_os = entry.file_name();
                let Some(name) = name_os.to_str() else {
                    return None;
                };
                let path = entry.path();
                if file_type.is_dir() {
                    if Self::is_pruned_dir(name, &path, root)? {
                        continue;
                    }
                    stack.push(path);
                } else if (file_type.is_file() || file_type.is_symlink())
                    && !name.starts_with("._")
                    && name == "SKILL.md"
                {
                    Self::collect_skill_doc(&path, root, resolved_root, ids);
                }
            }
        }
        Some(())
    }

    fn collect_skill_doc(
        skill_doc: &Path,
        root: &Path,
        resolved_root: &Path,
        ids: &mut BTreeSet<String>,
    ) {
        if !skill_doc.is_file() {
            return;
        }
        let Ok(resolved_doc) = fs::canonicalize(skill_doc) else {
            return;
        };
        if !resolved_doc.starts_with(resolved_root) {
            return;
        }
        let Some(parent_name) = skill_doc
            .parent()
            .and_then(Path::file_name)
            .and_then(OsStr::to_str)
        else {
            return;
        };
        let skill_id = Self::normalize_skill_id(parent_name);
        if !skill_id.is_empty() && Self::has_skill_container(skill_doc, root) {
            ids.insert(skill_id);
        }
    }

    fn is_pruned_dir(name: &str, path: &Path, root: &Path) -> Option<bool> {
        // Mirror support.project_tree.PRUNED_RUN_STATE. Bare names apply at
        // every depth, while state paths are relative to each catalog root.
        if matches!(
            name,
            ".git"
                | ".build"
                | ".next"
                | ".venv"
                | ".worktrees"
                | "__pycache__"
                | "node_modules"
                | "target"
        ) {
            return Some(true);
        }
        Some(matches!(
            path.strip_prefix(root).ok()?.to_str()?,
            ".moru/cleanup-archives"
                | ".moru/cleanup-backups"
                | ".moru/claude-pretool-gate"
                | ".moru/hq"
                | ".moru/pycache"
                | ".moru/runs"
                | ".moru/workers"
                | ".moru/worktrees"
        ))
    }

    fn has_skill_container(skill_doc: &Path, root: &Path) -> bool {
        if root
            .file_name()
            .and_then(OsStr::to_str)
            .is_some_and(Self::is_container_dir)
        {
            return true;
        }
        let Ok(rel) = skill_doc.strip_prefix(root) else {
            return false;
        };
        let parts: Vec<&str> = rel
            .components()
            .filter_map(|component| match component {
                Component::Normal(segment) => segment.to_str(),
                _ => None,
            })
            .collect();
        let prefix_len = parts.len().saturating_sub(2);
        parts[..prefix_len]
            .iter()
            .copied()
            .any(Self::is_container_dir)
    }

    fn skill_id_from_doc_path(raw: &str) -> Option<String> {
        let parts: Vec<&str> = raw
            .split(['/', '\\'])
            .filter(|part| !part.is_empty())
            .collect();
        for index in 0..parts.len().saturating_sub(1) {
            if Self::is_container_dir(parts[index]) {
                let skill_id = Self::normalize_skill_id(parts[index + 1]);
                return (!skill_id.is_empty()).then_some(skill_id);
            }
        }
        None
    }

    fn normalize_skill_id(value: &str) -> String {
        let mut raw = Text::py_strip(value);
        if raw.contains('/') || raw.contains('\\') {
            let parts: Vec<&str> = raw
                .split(['/', '\\'])
                .filter(|part| !part.is_empty())
                .collect();
            for index in 0..parts.len().saturating_sub(1) {
                if Self::is_container_dir(parts[index]) {
                    raw = parts[index + 1];
                    break;
                }
            }
        }
        let mut normalized = Text::py_strip(raw).to_lowercase().replace('-', "_");
        if normalized == "small_change" {
            normalized = "agent_operating_skill".to_owned();
        }
        if Self::is_valid_skill_id(&normalized) {
            normalized
        } else {
            String::new()
        }
    }

    fn is_container_dir(segment: &str) -> bool {
        matches!(segment, "skills" | "llm-skills")
    }

    fn is_valid_skill_id(value: &str) -> bool {
        let bytes = value.as_bytes();
        (2..=81).contains(&bytes.len())
            && bytes[0].is_ascii_lowercase()
            && bytes[1..]
                .iter()
                .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || *byte == b'_')
    }
}

#[cfg(test)]
#[path = "skill_catalog_tests.rs"]
mod tests;
