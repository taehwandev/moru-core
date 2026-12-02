//! owner: ReactManifest CLI; allowed imports: std, PythonJson and private manifest modules.
//! forbidden imports: direct process execution and Python launchers.
//! callers/tests: native launcher and native manifest process fixtures.
#[path = "react_manifest_cli.rs"]
mod cli;
#[path = "react_manifest_io.rs"]
mod io;
#[path = "react_manifest_remote.rs"]
mod remote;
#[path = "react_manifest_validation.rs"]
mod validation;
use self::{cli::ReactManifestCli, io::ManifestIo, validation::ManifestValidation as V};
use crate::python_json::{PythonJson, Value};
use std::{ffi::OsString, fs, path::Path};
pub struct ReactManifest;
impl ReactManifest {
    /// None is a pre-effect decline for Python exceptions/coercions not represented here.
    pub fn run(root: &Path, args: &[OsString]) -> Option<i32> {
        let options = ReactManifestCli::parse(root, args)?;
        if let Some(status) = options.exit {
            return Some(status);
        }
        let ReactManifestCli {
            manifest,
            source,
            remote,
            ..
        } = options;
        let text = fs::read_to_string(manifest).ok()?;
        let payload = PythonJson::parse(&text)?;
        let mut failures = V::failures(&payload, root)?;
        if let Some(source) = source {
            failures.extend(ManifestIo::source_failures(&payload, &source)?);
        }
        // All compatibility decisions above happen before the first remote read.
        if remote {
            remote::compare(&payload, &mut failures);
        }
        if !failures.is_empty() {
            for f in failures {
                println!("FAIL: {f}");
            }
            return Some(1);
        }
        let entries = payload["skills"].as_array().expect("validated skills");
        let installable = entries
            .iter()
            .filter_map(Value::as_object)
            .filter(|e| e.get("installable").is_some_and(V::truthy))
            .count();
        println!("OK: React/RN external skill manifest covers {} SKILL.md files ({} installable, {} nested)",entries.len(),installable,entries.len()-installable);
        Some(0)
    }
}
