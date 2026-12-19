use crate::python_json::{Object as Map, PythonJson, Value};

use super::py::Py;

const MAX_CHARS: usize = 34;

pub(crate) struct Location;

impl Location {
    /// Selected truthy values use Python str(), including nested collection representations.
    pub(crate) fn resolve(root: &Map, home: &str, color: bool) -> Option<String> {
        let workspace = match root.get("workspace") {
            Some(Value::Object(workspace)) => Py::pick(workspace, &["project_dir", "current_dir"]),
            _ => None,
        };
        let selected = workspace.or_else(|| Py::pick(root, &["cwd"]));
        let path = match selected {
            None => return Some(String::new()),
            Some(value) => PythonJson::string(value),
        };
        let shown = Self::shorten(Self::fold(path, home));
        Some(if color {
            format!("\x1b[34m{shown}\x1b[0m")
        } else {
            shown
        })
    }

    fn fold(mut path: String, home: &str) -> String {
        if home.is_empty() {
            return path;
        }
        if path == home {
            return "~".to_string();
        }
        if path
            .strip_prefix(home)
            .is_some_and(|tail| tail.starts_with('/'))
        {
            path.replace_range(..home.len(), "~");
        }
        path
    }

    fn shorten(path: String) -> String {
        if path.chars().nth(MAX_CHARS).is_none() {
            return path;
        }
        let Some((prefix_end, _)) = path.match_indices('/').nth(2) else {
            return path;
        };
        let Some((_, leaf)) = path[prefix_end + 1..].rsplit_once('/') else {
            return path;
        };
        format!("{}/…/{leaf}", &path[..prefix_end])
    }
}

#[cfg(test)]
mod tests {
    use super::Location;

    #[test]
    fn unicode_limits_and_empty_leaves_keep_python_split_semantics() {
        let path = format!("a/b/c/d/{}", "한".repeat(26));
        assert_eq!(Location::shorten(path.clone()), path);
        assert_eq!(Location::shorten(format!("{path}/")), "a/b/c/…/");
        let sibling = "/users/abc/work";
        assert_eq!(Location::fold(sibling.into(), "/users/a"), sibling);
    }
}
