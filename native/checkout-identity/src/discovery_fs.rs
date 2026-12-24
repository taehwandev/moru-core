//! Owner: read-only project filesystem probes and bounded BFS.
//! Allowed: std, PythonText, existing libc error constants. Forbidden: policy, writes or caches.
//! Callers/tests: discovery_search; test_native_project_discovery and Rust tests.
use std::{
    collections::VecDeque,
    env, fs,
    path::{Component, Path, PathBuf},
};

const INSTRUCTIONS: &[&str] = &[
    "AGENTS.md",
    "CLAUDE.md",
    "CODEX.md",
    ".agents/README.md",
    "CONTRIBUTING.md",
];
const MARKERS: &[&str] = &[
    ".git",
    "package.json",
    "pyproject.toml",
    "Cargo.toml",
    "go.mod",
    "Package.swift",
    "settings.gradle",
    "settings.gradle.kts",
    "build.gradle",
    "build.gradle.kts",
    "pom.xml",
    "mix.exs",
];
const SKIP: &[&str] = &[
    ".git",
    ".hg",
    ".svn",
    ".cache",
    ".gradle",
    ".idea",
    ".venv",
    "build",
    "dist",
    "node_modules",
    "target",
    "DerivedData",
];

type ProjectRecord = (PathBuf, Vec<String>, Vec<String>);

pub(crate) struct DiscoveryFs;

impl DiscoveryFs {
    pub(crate) fn lower(text: &str) -> Option<String> {
        Some(crate::python_text::PythonText::lowercase(text))
    }

    pub(crate) fn expand(path: &Path) -> Option<PathBuf> {
        let text = path.to_str()?;
        if text == "~" || text.starts_with("~/") {
            // Match Path(...).expanduser(): consume the entire separator run.
            // Joining a still-absolute suffix would silently discard HOME.
            let suffix = path.strip_prefix("~").ok()?;
            return Some(PathBuf::from(env::var_os("HOME")?).join(suffix));
        }
        if text.starts_with('~') || text.contains('$') {
            return None;
        }
        Some(path.to_owned())
    }

    pub(crate) fn resolve(path: &Path) -> Option<PathBuf> {
        Self::resolve_components(path, false)
    }

    pub(crate) fn resolve_allow_missing(path: &Path) -> Option<PathBuf> {
        Self::resolve_components(path, true)
    }

    fn resolve_components(path: &Path, allow_missing: bool) -> Option<PathBuf> {
        // Darwin realpath canonicalizes case; Python's resolver preserves the
        // supplied component spelling. Resolve links component by component.
        // An opt-in preserves a missing suffix, as pathlib does in non-strict mode.
        let absolute = if path.is_absolute() {
            path.to_owned()
        } else {
            env::current_dir().ok()?.join(path)
        };
        let mut pending: VecDeque<_> = absolute
            .components()
            .map(|c| c.as_os_str().to_owned())
            .collect();
        let mut resolved = PathBuf::new();
        let mut links = 0;
        while let Some(part) = pending.pop_front() {
            match Path::new(&part).components().next()? {
                Component::RootDir => resolved = PathBuf::from("/"),
                Component::CurDir => {}
                Component::ParentDir => {
                    resolved.pop();
                }
                Component::Normal(name) => {
                    let next = resolved.join(name);
                    let symlink = match fs::symlink_metadata(&next) {
                        Ok(metadata) => metadata.is_symlink(),
                        Err(error)
                            if allow_missing
                                && matches!(
                                    error.raw_os_error(),
                                    Some(libc::ENOENT | libc::ENOTDIR)
                                ) =>
                        {
                            false
                        }
                        Err(_) => return None,
                    };
                    if symlink {
                        links += 1;
                        if links > 40 {
                            return None;
                        }
                        let target = fs::read_link(next).ok()?;
                        for part in target.components().rev() {
                            pending.push_front(part.as_os_str().to_owned());
                        }
                    } else {
                        resolved = next;
                    }
                }
                _ => return None,
            }
        }
        resolved.to_str()?;
        Some(resolved)
    }

    pub(crate) fn exists(path: &Path) -> Option<bool> {
        match fs::metadata(path) {
            Ok(_) => Some(true),
            Err(e)
                if matches!(
                    e.raw_os_error(),
                    Some(libc::ENOENT | libc::ENOTDIR | libc::ELOOP)
                ) =>
            {
                Some(false)
            }
            Err(_) => None,
        }
    }

    pub(crate) fn facts(path: &Path) -> Option<(Vec<String>, Vec<String>)> {
        let probe = |names: &[&str]| -> Option<Vec<String>> {
            let mut found = Vec::new();
            for name in names {
                if Self::exists(&path.join(name))? {
                    found.push((*name).to_owned());
                }
            }
            Some(found)
        };
        Some((probe(INSTRUCTIONS)?, probe(MARKERS)?))
    }

    pub(crate) fn root(start: &Path) -> Option<Option<ProjectRecord>> {
        // find_project_root takes the supplied file's parent before resolving
        // links. Shared instructions must not redirect a checkout to their owner.
        let file = fs::metadata(start).ok()?.is_file();
        let directory = Self::resolve(if file { start.parent()? } else { start })?;
        let nearest = Self::nearest(&directory)?;
        if nearest.is_some() || !file || !fs::symlink_metadata(start).ok()?.is_symlink() {
            return Some(nearest);
        }
        // With no enclosing project, usable_directory checks only the
        // resolved file's immediate parent. Never search its ancestors here.
        let target = Self::resolve(start)?;
        if !fs::metadata(&target).ok()?.is_file() {
            return None;
        }
        Self::marked(target.parent()?)
    }

    pub(crate) fn root_from_resolved(path: &Path) -> Option<Option<ProjectRecord>> {
        Self::nearest(if path.is_file() { path.parent()? } else { path })
    }

    fn nearest(start: &Path) -> Option<Option<ProjectRecord>> {
        for candidate in start.ancestors() {
            if let Some(project) = Self::marked(candidate)? {
                return Some(Some(project));
            }
        }
        Some(None)
    }

    fn marked(path: &Path) -> Option<Option<ProjectRecord>> {
        let (files, markers) = Self::facts(path)?;
        Some((!files.is_empty() || !markers.is_empty()).then(|| (path.to_owned(), files, markers)))
    }

    fn children(path: &Path) -> Option<Vec<PathBuf>> {
        let Ok(entries) = fs::read_dir(path) else {
            return Some(Vec::new());
        };
        let mut names = Vec::new();
        for entry in entries {
            // Python discards all partial results on iteration failure.
            let Ok(entry) = entry else {
                return Some(Vec::new());
            };
            let name = entry.file_name().into_string().ok()?;
            if name.starts_with('.') || SKIP.contains(&name.as_str()) {
                continue;
            }
            match fs::metadata(entry.path()) {
                Ok(meta) if meta.is_dir() => names.push((Self::lower(&name)?, name)),
                _ => {} // A single entry's metadata failure is skipped.
            }
        }
        names.sort_by(|a, b| a.0.cmp(&b.0)); // Stable lowercase, not casefold.
        Some(names.into_iter().map(|(_, name)| path.join(name)).collect())
    }

    pub(crate) fn scan(root: &Path, depth: usize) -> Option<Vec<ProjectRecord>> {
        let mut queue = VecDeque::from([(Self::resolve(root)?, 0)]);
        let mut records = Vec::new();
        for _ in 0..1500 {
            let Some((current, level)) = queue.pop_front() else {
                break;
            };
            let (files, markers) = Self::facts(&current)?;
            if !files.is_empty() || !markers.is_empty() {
                records.push((current.clone(), files, markers));
            }
            if level < depth {
                queue.extend(
                    Self::children(&current)?
                        .into_iter()
                        .map(|child| (child, level + 1)),
                );
            }
        }
        Some(records)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn nearest_root_returns_ordered_facts_and_refreshes_on_next_lookup() {
        let base = env::temp_dir().join(format!("moru-discovery-root-{}", std::process::id()));
        fs::create_dir(&base).unwrap();
        let project = base.join("app");
        let nested = project.join("src");
        fs::create_dir_all(&nested).unwrap();
        fs::write(base.join("CODEX.md"), "").unwrap();
        for name in ["CLAUDE.md", "AGENTS.md", "Cargo.toml", "package.json"] {
            fs::write(project.join(name), "").unwrap();
        }
        let file = nested.join("main.rs");
        fs::write(&file, "").unwrap();
        let (root, files, markers) = DiscoveryFs::root(&file).unwrap().unwrap();
        assert_eq!(root, DiscoveryFs::resolve(&project).unwrap());
        assert_eq!(files, ["AGENTS.md", "CLAUDE.md"]);
        assert_eq!(markers, ["package.json", "Cargo.toml"]);

        fs::write(nested.join("go.mod"), "").unwrap();
        let missing = root.join("src/missing");
        assert_eq!(
            DiscoveryFs::root_from_resolved(&missing),
            Some(Some((root.join("src"), vec![], vec!["go.mod".into()])))
        );
        fs::remove_dir_all(base).unwrap();
    }

    #[test]
    fn shared_file_uses_lexical_parent_but_resolved_cwd_keeps_the_target() {
        use std::os::unix::fs::symlink;
        let base = env::temp_dir().join(format!("moru-discovery-link-{}", std::process::id()));
        fs::create_dir(&base).unwrap();
        let checkout = base.join("checkout");
        let shared = base.join("shared");
        fs::create_dir(&checkout).unwrap();
        fs::create_dir(&shared).unwrap();
        fs::write(shared.join("AGENTS.md"), "").unwrap();
        let link = checkout.join("AGENTS.md");
        symlink("../shared/AGENTS.md", &link).unwrap();
        let (root, files, _) = DiscoveryFs::root(&link).unwrap().unwrap();
        assert_eq!(root, DiscoveryFs::resolve(&checkout).unwrap());
        assert_eq!(files, ["AGENTS.md"]);
        let target = DiscoveryFs::resolve(&link).unwrap();
        assert_eq!(
            DiscoveryFs::root_from_resolved(&target).unwrap().unwrap().0,
            DiscoveryFs::resolve(&shared).unwrap()
        );
        fs::remove_dir_all(base).unwrap();
    }

    #[test]
    fn case_contract_is_conservative() {
        assert_eq!(DiscoveryFs::lower("AbC 한글 ß"), Some("abc 한글 ß".into()));
        assert_eq!(DiscoveryFs::lower("CAFÉ Ø"), Some("café ø".into()));
        assert_eq!(
            DiscoveryFs::lower("İ КОД Ａ"),
            Some("i\u{307} код ａ".into())
        );
        for (name, expected) in [
            ("Σ", "σ"),
            ("ΟΣ", "ος"),
            ("ΟΣΑ", "οσα"),
            ("ΣΣΣ", "σσς"),
            ("A\u{301}Σ", "a\u{301}ς"),
            ("AΣ\u{301}B", "aσ\u{301}b"),
            ("한Σ", "한σ"),
            ("A-Σ", "a-σ"),
        ] {
            assert_eq!(DiscoveryFs::lower(name).as_deref(), Some(expected));
        }
    }
}
