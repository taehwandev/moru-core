//! owner: read-only maintenance checkout enumeration; allowed: filesystem metadata and JSON;
//! forbidden: root discovery outside supplied paths, lock creation, maintenance and deletion;
//! callers/tests: managed_projects and native maintenance ordering/privacy parity.
use crate::discovery_fs::DiscoveryFs;
use serde_json::{json, Value};
use std::{
    collections::HashSet,
    fs,
    path::{Path, PathBuf},
};

const MAX_ENTRIES: usize = 4096;

pub(super) struct MaintenanceProjects;

impl MaintenanceProjects {
    pub(super) fn scan(request: &Value) -> Option<Value> {
        let mut candidates = Self::paths(request.get("candidates")?)?;
        let roots = Self::paths(request.get("search_roots")?)?;
        let mut remaining = MAX_ENTRIES.checked_sub(candidates.len() + roots.len())?;
        // Charge all supplied paths, but enumerate each exact spelling once per role.
        // Path equality would conflate distinct spellings such as "root" and "root/.".
        let mut scanned_roots = HashSet::new();
        for root in &roots {
            if !scanned_roots.insert(root.as_os_str()) || !Self::is_dir(root)? {
                continue;
            }
            if Self::has_runs(root)? {
                candidates.push(root.clone());
            }
            for child in Self::entries(root, &mut remaining)? {
                let name = child.file_name()?.to_str()?;
                if !name.starts_with('.')
                    && !matches!(name, "node_modules" | "build" | "dist" | "target")
                    && Self::is_dir(&child)?
                    && Self::has_runs(&child)?
                {
                    candidates.push(child);
                }
            }
        }
        // An already listed linked checkout can itself be a candidate with worktrees.
        let mut scanned_candidates = HashSet::new();
        let mut seen = HashSet::new();
        let mut checkouts = Vec::new();
        for candidate in &candidates {
            if !scanned_candidates.insert(candidate.as_os_str()) {
                continue;
            }
            let worktree_dir = candidate.join(".moru/worktrees");
            let worktrees = Self::entries(&worktree_dir, &mut remaining)?;
            for checkout in std::iter::once(candidate).chain(&worktrees) {
                if !Self::is_dir(checkout)? {
                    continue;
                }
                let resolved = DiscoveryFs::resolve(checkout)?;
                if !seen.contains(&resolved) && Self::is_dir(&resolved.join(".moru"))? {
                    checkouts.push(resolved.to_str()?.to_owned());
                    seen.insert(resolved);
                }
            }
        }
        Some(json!({"checkouts": checkouts}))
    }

    fn paths(value: &Value) -> Option<Vec<PathBuf>> {
        value
            .as_array()?
            .iter()
            .map(|value| {
                let value = value.as_str()?;
                (!value.is_empty() && !value.starts_with("//") && !value.contains('\0'))
                    .then(|| PathBuf::from(value))
            })
            .collect()
    }

    fn entries(path: &Path, remaining: &mut usize) -> Option<Vec<PathBuf>> {
        let entries = match fs::read_dir(path) {
            Ok(entries) => entries,
            Err(error) if Self::missing(&error) => return Some(Vec::new()),
            Err(_) => return None,
        };
        let mut paths = Vec::new();
        for entry in entries {
            *remaining = remaining.checked_sub(1)?;
            paths.push(entry.ok()?.path());
        }
        paths.sort_unstable();
        Some(paths)
    }

    fn has_runs(project: &Path) -> Option<bool> {
        let state = project.join(".moru");
        let registry = Self::metadata(&state.join("run-registry.json"))?;
        if registry.is_some_and(|metadata| metadata.is_file()) {
            return Some(true);
        }
        Self::is_dir(&state.join("runs"))
    }

    fn is_dir(path: &Path) -> Option<bool> {
        Some(Self::metadata(path)?.is_some_and(|metadata| metadata.is_dir()))
    }

    fn metadata(path: &Path) -> Option<Option<fs::Metadata>> {
        match fs::metadata(path) {
            Ok(metadata) => Some(Some(metadata)),
            Err(error) if Self::missing(&error) => Some(None),
            Err(_) => None,
        }
    }

    fn missing(error: &std::io::Error) -> bool {
        matches!(error.raw_os_error(), Some(libc::ENOENT | libc::ENOTDIR))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn duplicate_listings_only_consume_the_entry_budget_once_per_role() {
        let root = std::env::temp_dir()
            .canonicalize()
            .unwrap()
            .join(format!("moru-maintenance-budget-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let linked = root.join(".moru/worktrees/task");
        fs::create_dir_all(linked.join(".moru")).unwrap();
        fs::create_dir(root.join(".moru/runs")).unwrap();
        // Two slots remain after the raw input charge: .moru and task.
        let repeat = (MAX_ENTRIES - 2) / 2;
        let mut request = json!({
            "candidates": vec![&root; repeat],
            "search_roots": vec![&root; repeat],
        });
        assert_eq!(
            MaintenanceProjects::scan(&request),
            Some(json!({"checkouts": [root, linked]}))
        );
        // A fresh spelling still requires its own enumeration despite resolving identically.
        let alternate = json!(format!("{}/.", root.display()));
        request["search_roots"][0] = alternate.clone();
        assert!(MaintenanceProjects::scan(&request).is_none());
        request["search_roots"][0] = json!(root);
        request["candidates"][0] = alternate;
        assert!(MaintenanceProjects::scan(&request).is_none());
        request["candidates"] = json!(vec![&root; MAX_ENTRIES]);
        assert!(MaintenanceProjects::scan(&request).is_none());
        fs::remove_dir_all(root).unwrap();
    }
}
