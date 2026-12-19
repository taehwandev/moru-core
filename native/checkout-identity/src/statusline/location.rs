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
        let converted;
        let path = match selected {
            None => return Some(String::new()),
            Some(Value::String(path)) => path.as_str(),
            Some(value) => {
                converted = PythonJson::string(value);
                &converted
            }
        };
        let (alias, tail) = Self::fold(path, home);
        let (prefix, gap, leaf) = Self::shorten(tail, MAX_CHARS - alias.len());
        let (start, end) = if color {
            ("\x1b[34m", "\x1b[0m")
        } else {
            ("", "")
        };
        Some([start, alias, prefix, gap, leaf, end].concat())
    }

    fn fold<'a>(path: &'a str, home: &str) -> (&'static str, &'a str) {
        match path.strip_prefix(home) {
            Some(tail) if !home.is_empty() && (tail.is_empty() || tail.starts_with('/')) => {
                ("~", tail)
            }
            _ => ("", path),
        }
    }

    fn shorten(path: &str, limit: usize) -> (&str, &str, &str) {
        let unchanged = (path, "", "");
        if path.chars().nth(limit).is_none() {
            return unchanged;
        }
        let Some((prefix_end, _)) = path.match_indices('/').nth(2) else {
            return unchanged;
        };
        let Some((_, leaf)) = path[prefix_end + 1..].rsplit_once('/') else {
            return unchanged;
        };
        (&path[..prefix_end], "/…/", leaf)
    }
}

#[cfg(test)]
mod tests {
    use super::Location;

    #[test]
    fn unicode_limits_and_empty_leaves_keep_python_split_semantics() {
        let path = format!("a/b/c/d/{}", "한".repeat(26));
        assert_eq!(Location::shorten(&path, 34), (path.as_str(), "", ""));
        assert_eq!(
            Location::shorten(&format!("{path}/"), 34),
            ("a/b/c", "/…/", "")
        );
        let tail = format!("/a/b/c/{}", "한".repeat(27));
        assert_eq!(Location::shorten(&tail, 33), ("/a/b", "/…/", &tail[7..]));
        assert_eq!(Location::fold("/users/a", "/users/a"), ("~", ""));
        let sibling = "/users/abc/work";
        assert_eq!(Location::fold(sibling, "/users/a"), ("", sibling));
    }
}
