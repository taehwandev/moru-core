mod gauge;
mod grok;
mod location;
mod model;
mod py;
mod quota;
#[cfg(test)]
#[path = "renderer_tests.rs"]
mod tests;

use crate::python_json::{Object as Map, ParseOutcome, PythonJson, Value};

pub(crate) use grok::GrokStatusline;

use location::Location;
use model::ModelName;
use py::Py;
use quota::Quota;

pub(crate) struct Renderer;

impl Renderer {
    /// Returns None when the Python compatibility path must be used.
    pub(crate) fn render(payload: &str, home: &str, color: bool) -> Option<String> {
        // json.loads accepts only JSON whitespace, unlike str.strip().
        let text = payload.trim_matches([' ', '\t', '\r', '\n']);
        let root = if text.is_empty() {
            Value::Object(Map::new())
        } else {
            match PythonJson::parse_outcome(text) {
                ParseOutcome::Value(value) => value,
                ParseOutcome::Invalid => Value::Object(Map::new()),
                ParseOutcome::Unsupported => return None,
            }
        };
        let Value::Object(root) = root else {
            return Some(String::new());
        };
        Some(Self::compose([
            ModelName::resolve(&root)?,
            Location::resolve(&root, home, color)?,
            Quota::render(&root, color)?,
        ]))
    }

    fn compose<const N: usize>(parts: [String; N]) -> String {
        let mut visible = parts.into_iter().filter(|part| !part.is_empty());
        let mut line = visible.next().unwrap_or_default();
        for part in visible {
            line.reserve(" · ".len() + part.len());
            line.push_str(" · ");
            line.push_str(&part);
        }
        line
    }

    pub(crate) fn strip(text: &str) -> &str {
        Py::strip(text)
    }
}
