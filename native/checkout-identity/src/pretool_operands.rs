//! owner: Bash operand expansion and project ownership; allowed imports: discovery, local state, std;
//! forbidden imports: shell execution, registry writes; callers/tests: bound Bash scope, test_native_pretool_bound;
//! verification: Python scope differential including links and external markers.
use super::State;
use crate::discovery_fs::DiscoveryFs;
use std::{
    env, fs,
    path::{Path, PathBuf},
};

#[derive(PartialEq, Debug)]
pub(super) struct Projects {
    home: PathBuf,
    global: PathBuf,
    pub(super) roots: Vec<PathBuf>,
    // The second pass must see the same resolution even for an ungoverned operand.
    targets: Vec<(PathBuf, PathBuf)>,
}

fn metadata(path: &Path, follow: bool) -> Option<Option<fs::Metadata>> {
    match if follow {
        fs::metadata(path)
    } else {
        fs::symlink_metadata(path)
    } {
        Ok(m) => Some(Some(m)),
        Err(e) if matches!(e.raw_os_error(), Some(libc::ENOENT | libc::ENOTDIR)) => Some(None),
        _ => None,
    }
}

fn exists(path: &Path) -> Option<bool> {
    Some(metadata(path, true)?.is_some())
}

fn expand_vars(token: &str) -> Option<String> {
    let mut rest = token;
    let mut out = String::new();
    while let Some((prefix, tail)) = rest.split_once('$') {
        out.push_str(prefix);
        let name = if let Some(s) = tail.strip_prefix('{') {
            let (name, end) = s.split_once('}')?;
            rest = end;
            if name.is_empty() || !name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_') {
                return None;
            }
            name
        } else {
            let n = tail
                .bytes()
                .take_while(|b| b.is_ascii_alphanumeric() || *b == b'_')
                .count();
            rest = &tail[n..];
            &tail[..n]
        };
        match env::var(name) {
            Ok(value) => out.push_str(&value),
            Err(env::VarError::NotPresent) => {
                out.push_str(&token[token.len() - tail.len() - 1..token.len() - rest.len()])
            }
            Err(_) => return None,
        }
        if out.len() > 32768 {
            return None;
        }
    }
    out.push_str(rest);
    Some(out)
}

// EMBEDDED_PATH_RE checks a quoted path before a bare suffix at the same
// position. A second pass sees through adjacent quote fragments.
fn embedded(text: &str, paths: &mut Vec<String>) -> Option<()> {
    let mut rest = text;
    while let Some(first) = rest.chars().next() {
        let tail = &rest[first.len_utf8()..];
        if matches!(first, '\'' | '"') {
            let start = tail.trim_start_matches(crate::python_text::PythonText::whitespace);
            if start.starts_with('/') || start.starts_with("~/") {
                if let Some(i) = start.find(['\'', '"']) {
                    paths.push(start[..i].to_owned());
                    rest = &start[i + 1..];
                    continue;
                }
            }
        } else if first == '/' || rest.starts_with("~/") {
            let end = rest
                .find(|c: char| {
                    crate::python_text::PythonText::whitespace(c) || matches!(c, '\'' | '"' | '=')
                })
                .unwrap_or(rest.len());
            paths.push(rest[..end].to_owned());
            rest = &rest[end..];
            continue;
        }
        rest = tail;
    }
    Some(())
}

impl Projects {
    pub(super) fn new(global: &Path) -> Option<Self> {
        let home = PathBuf::from(env::var_os("HOME")?);
        if !home.is_absolute() || !global.is_absolute() {
            return None;
        }
        Some(Self {
            home: DiscoveryFs::resolve(&home)?,
            global: DiscoveryFs::resolve_allow_missing(global)?,
            roots: vec![],
            targets: vec![],
        })
    }

    fn marker(&self, dir: &Path) -> Option<bool> {
        let policy = metadata(&dir.join(".agents/shared/worktree-policy.json"), true)?
            .is_some_and(|m| m.is_file());
        let state = dir.join(".moru");
        let docs = ["AGENTS.md", "CLAUDE.md", "CODEX.md"];
        if !policy && metadata(&state, false)?.is_none() {
            let mut found = false;
            for file in docs {
                if metadata(&dir.join(file), false)?.is_some() {
                    found = true;
                    break;
                }
            }
            if !found {
                return Some(false);
            }
        }
        let git = exists(&dir.join(".git"))?;
        if !git && dir.parent() == Some(&self.home) && dir.file_name()?.to_str()?.starts_with('.') {
            return Some(false);
        }
        if policy {
            return Some(true);
        }
        if metadata(&state, true)?.is_some_and(|m| m.is_dir()) {
            let p = DiscoveryFs::resolve(&state)?;
            if p != self.global
                && p != self.home.join(".moru")
                && !exists(&p.join("moru-root"))?
                && !exists(&p.join("projects.json"))?
                && !exists(&p.join("bin/moru-hook"))?
            {
                return Some(true);
            }
        }
        for file in docs {
            let path = dir.join(file);
            if let Some(m) = metadata(&path, false)? {
                if !m.is_file() {
                    return None;
                }
                if State::read(&path, 1048576)?
                    .replace("\r\n", "\n")
                    .chars()
                    .take(8192)
                    .collect::<String>()
                    .to_ascii_lowercase()
                    .contains("moru")
                {
                    return Some(true);
                }
            }
        }
        Some(false)
    }

    pub(super) fn directory(&mut self, path: &Path) -> Option<()> {
        let mut nearest = None;
        for dir in path.ancestors() {
            if self.marker(dir)? {
                nearest.get_or_insert(dir);
                if exists(&dir.join(".git"))? {
                    nearest = Some(dir);
                    break;
                }
            }
        }
        if let Some(owner) = nearest {
            if !self.roots.iter().any(|p| p == owner) {
                self.roots.push(owner.to_owned());
            }
        }
        Some(())
    }

    pub(super) fn resolve(&mut self, cwd: &Path, raw: &str) -> Option<PathBuf> {
        if raw == "~" || raw.starts_with("//") || raw.contains('\0') {
            return None;
        }
        let path = if raw == "~" || raw.starts_with("~/") {
            self.home.join(Path::new(raw).strip_prefix("~").ok()?)
        } else if raw.starts_with('~') {
            return None;
        } else {
            cwd.join(raw)
        };
        let target = DiscoveryFs::resolve_allow_missing(&path)?;
        self.targets.push((path, target.clone()));
        Some(target)
    }

    pub(super) fn operand(&mut self, cwd: &Path, token: &str) -> Option<()> {
        let raw = token.split_once('=').map_or(token, |(_, v)| v);
        let value = expand_vars(raw)?;
        let mut paths = Vec::new();
        if value.starts_with('/') || value.starts_with("~/") {
            paths.push(value);
        } else {
            let expanded = expand_vars(token)?;
            if expanded.contains('\\') {
                return None;
            }
            embedded(&expanded, &mut paths)?;
            if expanded.contains(['\'', '"']) {
                embedded(&expanded.replace(['\'', '"'], ""), &mut paths)?;
            }
            paths.retain(|p| p != "/" && p != "~/");
            if !value.is_empty() && !value.starts_with('-') {
                paths.push(value);
            }
        }
        self.targets(cwd, paths)
    }

    // No tokenization for an interpreter heredoc. raw_path_arguments
    // reads the whole text twice, including paths assembled across quotes.
    pub(super) fn raw(&mut self, cwd: &Path, text: &str) -> Option<()> {
        let mut paths = Vec::new();
        embedded(text, &mut paths)?;
        embedded(&text.replace(['\'', '"'], ""), &mut paths)?;
        paths.retain(|p| p != "/" && p != "~/");
        for path in &mut paths {
            if path.contains('\\') {
                return None;
            }
            // Python resolves an isolated // (including floor division)
            // to the filesystem root. Never normalize a //name prefix.
            if path == "//" {
                path.pop();
            }
        }
        self.targets(cwd, paths)
    }

    fn targets(&mut self, cwd: &Path, paths: Vec<String>) -> Option<()> {
        for name in paths {
            let path = self.resolve(cwd, &name)?;
            let mut parent = path.as_path();
            while metadata(parent, false)?.is_none() {
                parent = parent.parent()?;
            }
            self.directory(parent)?;
        }
        Some(())
    }

    // Only the fixed roots and TMPDIR can be proved without probing
    // tempfile's writeability. Replay ambiguous temp and disposable Git
    // anchors. The active checkout itself is checked by isolated().
    pub(super) fn scratch(&self, path: &Path, root: &Path) -> Option<bool> {
        if path.starts_with(root) {
            return Some(false);
        }
        let mut temp = false;
        let fixed = [
            "/tmp",
            "/private/tmp",
            "/var/folders",
            "/private/var/folders",
        ];
        for prefix in fixed
            .map(PathBuf::from)
            .into_iter()
            .chain(env::var_os("TMPDIR").map(PathBuf::from))
        {
            if !prefix.is_absolute() {
                return None;
            }
            let p = DiscoveryFs::resolve_allow_missing(&prefix)?;
            if p.parent().is_some() && path != p && path.starts_with(p) {
                temp = true;
                break;
            }
        }
        if !temp {
            let extra = ["TEMP", "TMP"]
                .into_iter()
                .filter_map(env::var_os)
                .map(PathBuf::from);
            let defaults = ["/var/tmp", "/usr/tmp"].map(PathBuf::from);
            for prefix in defaults.into_iter().chain(extra) {
                if path.starts_with(DiscoveryFs::resolve_allow_missing(&prefix)?) {
                    return None;
                }
            }
            if path.starts_with(self.home.join(".gemini/antigravity-cli/brain")) {
                return None;
            }
            return Some(false);
        }
        let mut marked = false;
        for p in path.ancestors() {
            if metadata(&p.join(".git"), false)?.is_some() {
                return None;
            }
            for name in ["AGENTS.md", "CLAUDE.md", ".agents", ".moru"] {
                if metadata(&p.join(name), false)?.is_some() {
                    if name == ".moru"
                        && p.parent() == Some(&self.home)
                        && p.file_name()?.to_str()?.starts_with('.')
                    {
                        continue;
                    }
                    marked = true;
                }
            }
        }
        Some(!marked)
    }
}
