//! Owner: pending-checkpoint list and status text. Allowed: bound receipt
//! reader and JSON. Forbidden: action admission, Git/provider calls and writes.
//! Callers/tests: guarded completion probe and Python publication status.

use crate::{
    pending_publication_receipt::PendingPublicationReceipt,
    python_json::{InputDiagnostic, Number, ParseOutcome, PythonJson, Value as PythonValue},
};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::HashSet,
    io::ErrorKind,
    path::{Component, Path, PathBuf},
};

pub(crate) struct PendingPublicationStatus;

impl PendingPublicationStatus {
    pub(crate) fn probe(payload: &Value) -> Option<Value> {
        let receipt = Self::receipt(Path::new(payload.get("evidence")?.as_str()?))?;
        let declared = payload.get("declared")?.as_array()?;
        let mut seen = HashSet::new();
        let declared: Vec<&str> = declared
            .iter()
            .filter_map(Value::as_str)
            .filter(|name| PendingPublicationReceipt::checkpoint(name) && seen.insert(*name))
            .collect();
        let owed = Self::outstanding(&receipt, &declared)?;
        let reason = Self::reason(&owed);
        Some(json!({"owed": owed, "reason": reason}))
    }

    pub(super) fn receipt(evidence: &Path) -> Option<Value> {
        // Both status callers need only checkpoint/state pairs. Read once even
        // when opaque numbers cannot round-trip through the settlement reader.
        Self::report_receipt(evidence, PendingPublicationReceipt::read)
    }

    pub(super) fn absolute_evidence(evidence: &Path) -> Option<PathBuf> {
        // Python Path discards a trailing separator without following symlinks.
        let evidence: PathBuf = evidence.components().collect();
        std::path::absolute(evidence).ok()
    }

    fn report_receipt(
        evidence: &Path,
        mut read: impl FnMut(&Path, u64) -> Option<Result<Vec<u8>, ErrorKind>>,
    ) -> Option<Value> {
        const MAX_RECEIPT: u64 = 256 * 1024;
        const MAX_EVIDENCE: u64 = 4 * 1024 * 1024;
        // The reference binds to the lexical parent name before reading files.
        // A bare filename has no such name, even if it can be made absolute.
        let run = evidence.parent()?.file_name()?.to_str()?;
        let evidence = Self::absolute_evidence(evidence)?;
        if evidence.to_str().is_none()
            || evidence.starts_with("/dev")
            || evidence.starts_with("/proc")
            || evidence
                .components()
                .any(|part| part == Component::ParentDir)
        {
            return None;
        }
        let path = evidence.with_file_name("pending-publication.json");
        let bytes = match read(&path, MAX_RECEIPT)? {
            Ok(bytes) => bytes,
            Err(ErrorKind::NotFound) => return Some(Self::problem("missing")),
            Err(_) => return Some(Self::problem("unreadable")),
        };
        let Ok(text) = std::str::from_utf8(&bytes) else {
            return Some(Self::problem("unreadable"));
        };
        let record = match Self::parse_input(text) {
            ParseOutcome::Value(record) => record,
            ParseOutcome::Invalid => return Some(Self::problem("unreadable")),
            ParseOutcome::Unsupported => return None,
        };
        let malformed = || Self::problem("foreign or malformed");
        let Some((digest, items)) = Self::report_fields(&record, run) else {
            return Some(malformed());
        };
        let Ok(bound) = read(&evidence, MAX_EVIDENCE)? else {
            return Some(malformed());
        };
        if digest != format!("{:x}", Sha256::digest(bound)) {
            return Some(malformed());
        }
        let mut report = json!({"record": {"items": null}, "problem": ""});
        report["record"]["items"] = Value::Array(items);
        Some(report)
    }

    fn report_fields<'a>(record: &'a PythonValue, run: &str) -> Option<(&'a str, Vec<Value>)> {
        let PythonValue::Number(Number::Integer(version)) = record.get("schema_version")? else {
            return None;
        };
        if !matches!(version.as_str(), "1" | "2")
            || record.get("run_id")?.as_str()? != run
            || record.get("base_head")?.as_str()?.is_empty()
        {
            return None;
        }
        let items = record
            .get("items")?
            .as_array()?
            .iter()
            .map(|item| {
                let checkpoint = item.get("checkpoint")?.as_str()?;
                let state = item.get("state")?.as_str()?;
                (PendingPublicationReceipt::checkpoint(checkpoint)
                    && matches!(state, "pending" | "observed"))
                .then(|| json!({"checkpoint": checkpoint, "state": state}))
            })
            .collect::<Option<_>>()?;
        Some((record.get("evidence_sha256")?.as_str()?, items))
    }

    pub(super) fn parse_input(text: &str) -> ParseOutcome {
        // This is CPython's minimum enabled digit limit. Larger numbers can
        // require the reference interpreter's exact integer conversion profile.
        match PythonJson::parse_with_diagnostic(text, Some(640), None) {
            Ok(Some(value)) => ParseOutcome::Value(value),
            Err(InputDiagnostic::Syntax(_)) => ParseOutcome::Invalid,
            _ => ParseOutcome::Unsupported,
        }
    }

    fn problem(problem: &str) -> Value {
        json!({"record": null, "problem": problem})
    }

    pub(super) fn outstanding(receipt: &Value, declared: &[&str]) -> Option<Vec<String>> {
        let record = receipt.get("record")?;
        let mut owed = Vec::new();
        if record.is_null() {
            let problem = receipt.get("problem")?.as_str()?;
            owed.extend(declared.iter().map(|name| (*name).to_owned()));
            if owed.is_empty() && problem != "missing" {
                owed.push(format!("receipt ({problem})"));
            }
            return Some(owed);
        }
        let mut recorded = HashSet::new();
        for item in record.get("items")?.as_array()? {
            let name = item.get("checkpoint")?.as_str()?;
            recorded.insert(name);
            if item.get("state")?.as_str()? == "pending" {
                owed.push(name.to_owned());
            }
        }
        owed.extend(
            declared
                .iter()
                .filter(|name| !recorded.contains(**name))
                .map(|name| (*name).to_owned()),
        );
        Some(owed)
    }

    pub(super) fn reason(owed: &[String]) -> String {
        if owed.is_empty() {
            return String::new();
        }
        format!(
            concat!(
                "Moru publication. finish passed, but declared publication is not yet observed ({}). ",
                "Perform it only under the run's admitted effect and the publication gate, then run ",
                "moru-hook pending-publication settle --run RUN_ID --checkpoint CHECKPOINT in the original checkout. Supply --observation-file PATH for a PR. ",
                "Never report it as published before then; if it cannot proceed, say it is NOT PUBLISHED and why."
            ),
            owed.join(", "),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn status_projects_only_items_from_one_bounded_read_of_each_file() {
        let evidence = Path::new("/fixture/run/preflight.json");
        let path = evidence.with_file_name("pending-publication.json");
        let raw = b"{\r\n}\r\n";
        let item = json!({"checkpoint":"publication.commit","state":"pending"});
        let mut detailed = item.clone();
        detailed["opaque"] = json!("unused");
        let record = json!({
            "schema_version": 2, "run_id": "run", "base_head": "base",
            "evidence_sha256": format!("{:x}", Sha256::digest(raw)),
            "items": [detailed, item], "opaque": "number"
        });
        for opaque in ["42", "[1.5,NaN,Infinity]", &"9".repeat(640)] {
            let text = record.to_string().replace("\"number\"", opaque);
            let mut calls = Vec::new();
            let report = PendingPublicationStatus::report_receipt(evidence, |file, limit| {
                calls.push((file.to_owned(), limit));
                Some(Ok(if file == path.as_path() {
                    text.as_bytes().to_vec()
                } else {
                    raw.to_vec()
                }))
            });
            assert_eq!(
                calls,
                [
                    (path.clone(), 256 * 1024),
                    (evidence.to_path_buf(), 4 * 1024 * 1024)
                ]
            );
            assert_eq!(
                report,
                Some(json!({"record": {"items": [item, item]}, "problem": ""}))
            );
        }
    }

    #[test]
    fn status_declines_unsupported_paths_before_reading_any_file() {
        use std::{ffi::OsStr, os::unix::ffi::OsStrExt};
        for path in [
            Path::new("preflight.json"),
            Path::new("/dev/run/preflight.json"),
            Path::new("/proc/run/preflight.json"),
            Path::new("/fixture/../run/preflight.json"),
            Path::new(OsStr::from_bytes(b"/fixture/\xff/run/preflight.json")),
        ] {
            assert!(PendingPublicationStatus::report_receipt(path, |_, _| {
                panic!("unexpected status read")
            })
            .is_none());
        }
    }
}
