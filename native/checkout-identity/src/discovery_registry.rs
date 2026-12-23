//! Owner: read-only project registry paths and registered candidate projection.
//! Allowed: std, JSON decoders, discovery_fs/candidates, whitespace rendering.
//! Forbidden: state writes, launch authority, services or caches.
//! Callers/tests: discovery_search; test_native_project_registry and bundle smoke.
use crate::{
    discovery_candidates::Candidates,
    discovery_fs::DiscoveryFs as Fs,
    python_json::{InputDiagnostic, PythonJson},
};
use serde_json::{json, Value};
use std::{
    env, fs,
    path::{Path, PathBuf},
};

pub(crate) struct Registry;

impl Registry {
    pub(crate) fn load(registry: Option<&Path>, snapshot: Option<&Value>) -> Option<Value> {
        if let Some(value) = snapshot {
            return Some(value.clone());
        }
        let path = match registry {
            Some(path) => python_path(path),
            None => match env::var("MORU_PROJECT_REGISTRY") {
                Ok(raw) if !raw.is_empty() => Self::path(&raw)?,
                _ => {
                    let state = env::var("MORU_STATE_HOME")
                        .ok()
                        .map(|v| crate::statusline::Renderer::strip(&v).to_owned())
                        .filter(|v| !v.is_empty());
                    let home = PathBuf::from(env::var_os("HOME")?).join(".moru");
                    Fs::expand(&state.map_or(home, PathBuf::from))?.join("projects.json")
                }
            },
        };
        if !Fs::exists(&path)? {
            return Some(json!({}));
        }
        let text = match fs::read_to_string(path) {
            Ok(text) => text,
            // Python's lookup catches OSError, while an invalid UTF-8 document
            // raises UnicodeDecodeError and retains its compatibility path.
            Err(error) if error.kind() == std::io::ErrorKind::InvalidData => return None,
            Err(_) => return Some(json!({})),
        };
        match serde_json::from_str(&text) {
            Ok(value) => Some(value),
            Err(_)
                if matches!(
                    PythonJson::parse_with_diagnostic(&text, None, None),
                    Err(InputDiagnostic::Syntax(_))
                ) =>
            {
                Some(json!({}))
            }
            // serde_json also refuses some inputs accepted by Python's JSON
            // decoder. Only recognized Python syntax failures are empty.
            Err(_) => None,
        }
    }

    pub(crate) fn roots(registered: &Value) -> Option<Vec<PathBuf>> {
        let mut roots = Vec::new();
        if let Some(map) = registered.as_object() {
            if let Some(paths) = map.get("search_roots").and_then(Value::as_array) {
                for path in paths.iter().filter_map(Value::as_str) {
                    roots.push(Self::path(path)?);
                }
            }
        }
        Some(roots)
    }

    pub(crate) fn add_projects(
        registered: &Value,
        request: &str,
        candidates: &mut Candidates,
    ) -> Option<()> {
        let entries = registered
            .as_array()
            .or_else(|| registered.get("projects").and_then(Value::as_array));
        for entry in entries.into_iter().flatten() {
            let Some(map) = entry.as_object() else {
                continue;
            };
            if map.get("disabled") == Some(&Value::Bool(true)) {
                continue;
            }
            let Some(path) = Self::entry_path(map)? else {
                continue;
            };
            if !Fs::exists(&path)? {
                continue;
            }
            let Some(root) = Fs::root(&path)? else {
                continue;
            };
            let aliases: Vec<String> = match map.get("aliases") {
                None => Vec::new(),
                Some(Value::Array(items)) => items
                    .iter()
                    .filter_map(Value::as_str)
                    .map(str::to_owned)
                    .collect(),
                // Python iterates the keys of legacy mapping-shaped aliases.
                Some(Value::Object(items)) => items.keys().cloned().collect(),
                // Python iterates a legacy string by code point, retaining duplicates.
                // Avoid expanding large strings into an unbounded number of allocations.
                Some(Value::String(text)) if text.len() <= 1024 => {
                    text.chars().map(|ch| ch.to_string()).collect()
                }
                _ => return None, // Preserve Python's uncommon iterable/error semantics.
            };
            let mut matched = false;
            for alias in &aliases {
                let standalone = Fs::lower(crate::statusline::Renderer::strip(alias))?
                    == crate::statusline::Renderer::strip(request);
                matched |= Candidates::matches(alias, request, standalone)?;
            }
            if matched
                || Candidates::matches(
                    root.file_name().and_then(|s| s.to_str()).unwrap_or(""),
                    request,
                    false,
                )?
            {
                let (files, markers) = Fs::facts(&root)?;
                candidates.add(
                    root,
                    files,
                    markers,
                    120,
                    "registry alias or project name matched request",
                    "registry",
                    &aliases,
                )?;
            }
        }
        Some(())
    }

    pub(crate) fn entry_path(map: &serde_json::Map<String, Value>) -> Option<Option<PathBuf>> {
        let raw = map
            .get("root")
            .filter(|v| Self::truthy(v))
            .or_else(|| map.get("path"));
        match raw.and_then(Value::as_str).filter(|s| !s.is_empty()) {
            Some(raw) => Some(Some(Self::path(raw)?)),
            None => Some(None),
        }
    }

    pub(crate) fn truthy(value: &Value) -> bool {
        match value {
            Value::Null => false,
            Value::Bool(v) => *v,
            Value::Number(v) => v.as_f64() != Some(0.0),
            Value::String(v) => !v.is_empty(),
            Value::Array(v) => !v.is_empty(),
            Value::Object(v) => !v.is_empty(),
        }
    }

    pub(crate) fn path(raw: &str) -> Option<PathBuf> {
        let expanded = expand_vars(raw)?;
        if expanded == "~" || expanded.starts_with("~/") {
            return Some(python_path(
                &PathBuf::from(env::var_os("HOME")?)
                    .join(expanded.strip_prefix("~/").unwrap_or("")),
            ));
        }
        if expanded.starts_with('~') {
            return None;
        } // Named-user lookup stays Python-owned.
        Some(python_path(Path::new(&expanded)))
    }
}

fn python_path(path: &Path) -> PathBuf {
    let normalized: PathBuf = path.components().collect();
    if normalized.as_os_str().is_empty() {
        PathBuf::from(".")
    } else {
        normalized
    }
}

fn expand_vars(mut raw: &str) -> Option<String> {
    let mut expanded = String::new();
    while let Some(index) = raw.find('$') {
        expanded.push_str(&raw[..index]);
        let tail = &raw[index + 1..];
        let (name, size) = if let Some(braced) = tail.strip_prefix('{') {
            match braced.find('}') {
                Some(end) => (&braced[..end], end + 2),
                None => ("", 0),
            }
        } else {
            let end = tail
                .bytes()
                .take_while(|c| c.is_ascii_alphanumeric() || *c == b'_')
                .count();
            (&tail[..end], end)
        };
        if size == 0 {
            expanded.push('$');
            raw = tail;
            continue;
        }
        match env::var(name) {
            Ok(value) => expanded.push_str(&value),
            Err(env::VarError::NotPresent) => expanded.push_str(&raw[index..index + size + 1]),
            Err(_) => return None,
        }
        raw = &tail[size..]; // No recursive expansion of substituted values.
    }
    expanded.push_str(raw);
    Some(expanded)
}
