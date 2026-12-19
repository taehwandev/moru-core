//! Owner: summarize projected Figma layout-node visibility.
//! Allowed imports: Python JSON semantics and the probe receipt. Forbidden: file/network I/O.
//! Callers/tests: Figma visibility analysis and native inventory parity checks.
use crate::python_json::PythonJson;

#[path = "figma_visibility_rows.rs"]
pub(super) mod rows;

pub(super) fn build(text: &str) -> Option<serde_json::Value> {
    rows::from_rows(&PythonJson::parse(text)?)
}
