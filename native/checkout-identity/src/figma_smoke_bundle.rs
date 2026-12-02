//! owner: offline bundle receipt and summary diagnostics; allowed imports:
//! smoke inspector, bounded read-only file and JSON helpers; forbidden imports:
//! extraction, network and writes; callers/tests: smoke CLI and offline fixtures;
//! verification: receipt parity and terminal diagnostics for ordinary bad summaries.
use crate::{
    figma_process::FigmaProcess,
    python_input_file::{FileRead, PythonInputFile},
    python_json::{InputDiagnostic, PythonJson},
    python_text::PythonUtf8,
    text::Text,
};
use std::{io, path::Path};

pub(super) fn inspect_bundle(
    bundle: &Path,
    quick: bool,
    scale: f64,
) -> Option<io::Result<serde_json::Value>> {
    if let Some(receipt) = FigmaProcess::inspect_smoke_bundle(bundle, quick, scale) {
        return Some(Ok(receipt));
    }
    let error = summary_error(bundle)?;
    Some(Err(io::Error::other(format!(
        "cannot read summary: {error}"
    ))))
}

fn summary_error(bundle: &Path) -> Option<String> {
    let path = bundle.join("summary/design-summary.json");
    // A declined bundle can be a compatibility case. Only turn a modeled
    // failure of the bounded summary read into a terminal smoke error.
    let bytes = match PythonInputFile::read(path.as_os_str(), 8 * 1024 * 1024, false)? {
        FileRead::Bytes(bytes) => bytes,
        FileRead::Error(error) => return Some(error),
        FileRead::TooLarge => return None,
    };
    let text = match PythonUtf8::decode(&bytes) {
        Ok(text) => Text::universal_newlines(text),
        Err(error) => return Some(error),
    };
    match PythonJson::parse_with_diagnostic(&text, None, None) {
        Err(InputDiagnostic::Syntax(error)) => Some(error),
        Ok(Some(value)) if !value.is_object() => Some("summary is not an object".into()),
        _ => None,
    }
}
