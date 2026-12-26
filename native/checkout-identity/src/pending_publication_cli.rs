//! Owner: pending-publication launcher status and local settlement. Allowed:
//! bound receipt operations, bounded continuation reads and read-only local Git.
//! Forbidden: Git mutations, remote/provider calls and granting authority.

use crate::{
    argparse_help::ArgparseHelp,
    completion_process::pending_publication_settlement::LocalSettlement,
    pending_publication_partition::PendingPublicationPartition,
    pending_publication_receipt::PendingPublicationReceipt,
    pending_publication_status::PendingPublicationStatus, pretool_guard::CallbackGuard,
    python_encoding::PythonEncoding, python_json::ParseOutcome, registry_read::RegistryRead,
};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::HashSet,
    env,
    ffi::OsString,
    fs::File,
    io::{self, ErrorKind, Read, Write},
    path::{Path, PathBuf},
};

pub(crate) struct PendingPublicationCli;

impl PendingPublicationCli {
    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        if env::var_os("MORU_LAUNCHER_BACKEND").is_some_and(|mode| mode != "auto" && mode != "rust")
            || CallbackGuard::root(launcher, "pending-publication").is_none()
            || !PythonEncoding::utf8()
        {
            crate::exec_python(launcher, args);
        }
        let response = match args.get(1).and_then(|value| value.to_str()) {
            Some("-h" | "--help") if args.len() == 2 => Self::help().map(|text| (0, text)),
            Some("settle") => Self::settle(args),
            _ => Self::status(args).map(|text| (0, text)),
        };
        let Some((status, text)) = response else {
            crate::exec_python(launcher, args);
        };
        let mut output = io::stdout().lock();
        if writeln!(output, "{text}")
            .and_then(|_| output.flush())
            .is_err()
        {
            1
        } else {
            status
        }
    }

    fn help() -> Option<String> {
        let enabled = |name| env::var_os(name).is_some_and(|value| !value.is_empty());
        if enabled("LANGUAGE")
            || enabled("PYTHONIOENCODING")
            || (env!("MORU_NEXT_ARGPARSE_COLOR") == "true"
                && !enabled("NO_COLOR")
                && (enabled("FORCE_COLOR") || unsafe { libc::isatty(1) == 1 }))
        {
            return None;
        }
        for name in ["LC_ALL", "LC_MESSAGES", "LANG"] {
            if let Some(locale) = env::var_os(name).filter(|value| !value.is_empty()) {
                let language = locale.to_str()?.split(['.', '@']).next()?;
                if !matches!(language, "C" | "POSIX" | "en_US" | "en_GB") {
                    return None;
                }
                break;
            }
        }
        let columns = match env::var_os("COLUMNS") {
            Some(value) => value.to_str()?.trim().parse::<usize>().ok()?,
            None => {
                let mut size: libc::winsize = unsafe { std::mem::zeroed() };
                if unsafe { libc::ioctl(1, libc::TIOCGWINSZ, &mut size) } == 0 {
                    usize::from(size.ws_col)
                } else {
                    80
                }
            }
        };
        if !(60..=10000).contains(&columns) {
            return None;
        }
        let usage = ArgparseHelp::usage_with_positionals(
            "agent_pending_publication.py",
            &[
                "[-h]",
                "[--run RUN]",
                "[--project PROJECT]",
                "[--evidence EVIDENCE]",
                "[--checkpoint CHECKPOINT]",
                "[--observation-file OBSERVATION_FILE]",
                "[--keep-reason KEEP_REASON]",
            ],
            &["{settle,status,closeout}"],
            columns - 2,
        );
        let options_title = env!("MORU_ARGPARSE_OPTIONS_TITLE");
        Some(format!(
            "{usage}\npositional arguments:\n  {{settle,status,closeout}}\n\n{options_title}\n  -h, --help            show this help message and exit\n  --run RUN\n  --project PROJECT\n  --evidence EVIDENCE\n  --checkpoint CHECKPOINT\n  --observation-file OBSERVATION_FILE\n  --keep-reason KEEP_REASON"
        ))
    }

    fn settle(args: &[OsString]) -> Option<(i32, String)> {
        let (project, evidence, checkpoint) = Self::settle_options(args.get(2..)?)?;
        if !LocalSettlement::supports(checkpoint) {
            return None;
        }
        let project = Path::new(if project.is_empty() { "." } else { project })
            .canonicalize()
            .ok()?;
        let evidence: PathBuf = env::current_dir()
            .ok()?
            .join(evidence)
            .components()
            .collect();
        if evidence != evidence.canonicalize().ok()?
            || evidence.file_name()?.to_str()? != "preflight.json"
        {
            return None;
        }
        let run = evidence.parent()?;
        if run.parent()? != project.join(".moru/runs")
            || !PendingPublicationReceipt::is_id(run.file_name()?.to_str()?)
        {
            return None;
        }
        let binding = json!({
            "state_dir": project.join(".moru").to_str()?,
            "evidence_key": format!("{:x}", Sha256::digest(evidence.strip_prefix(&project).ok()?.to_str()?.as_bytes())),
            "legacy_key": format!("{:x}", Sha256::digest(b".moru/preflight.json")),
        });
        let registry = project.join(".moru/run-registry.json");
        let completed = match registry.symlink_metadata() {
            Err(error) if error.kind() == ErrorKind::NotFound => false,
            _ => RegistryRead::inspect("completed-binding", &binding)?.as_bool()?,
        };
        if !completed {
            return Some(Self::settle_failure(
                "publication settlement requires an exact completed run for this project",
            ));
        }
        let preflight = Self::report_input(&evidence, 4 * 1024 * 1024)?.unwrap_or(Value::Null);
        let envelope = &preflight["route"]["request_classification"]["intent_envelope"];
        if envelope["authority"] != "envelope"
            || envelope["schema_valid"] != true
            || !envelope["failures"].as_array().is_some_and(Vec::is_empty)
            || !matches!(
                envelope["effective_effect"].as_str(),
                Some("git_write" | "external_write" | "destructive")
            )
        {
            return Some(Self::settle_failure(
                "publication checkpoint is outside the run's admitted effect",
            ));
        }
        let evidence_text = evidence.to_str()?;
        let receipt = PendingPublicationReceipt::probe(&json!({"evidence": evidence_text}))?;
        let record = receipt.get("record")?;
        if record.is_null() {
            let problem = receipt.get("problem")?.as_str()?;
            return Some(Self::settle_failure(&format!(
                "no usable pending publication record for this run ({problem})"
            )));
        }
        let result = LocalSettlement::prepare(&json!({
            "project": project.to_str()?,
            "record": record,
            "checkpoint": checkpoint,
            "binding": binding,
        }))?;
        let reason = result.get("reason")?.as_str()?;
        if !reason.is_empty() {
            return Some(Self::settle_failure(reason));
        }
        let mut entropy = [0u8; 16];
        File::open("/dev/urandom")
            .ok()?
            .read_exact(&mut entropy)
            .ok()?;
        let temporary: String = entropy.iter().map(|byte| format!("{byte:02x}")).collect();
        let stored = PendingPublicationReceipt::replace(&json!({
            "evidence": evidence_text, "record": result.get("record")?, "temporary": temporary,
        }))?;
        // A concrete replacement result is terminal. Never invoke Python after a write attempt.
        let outcome = match stored.get("error") {
            Some(Value::Null) => (0, "publication observation recorded".into()),
            error => Self::settle_failure(&format!(
                "observation could not be stored ({})",
                error.and_then(Value::as_str).unwrap_or("OSError")
            )),
        };
        Some(outcome)
    }

    fn settle_options(args: &[OsString]) -> Option<(&str, &str, &str)> {
        const OPTIONS: [&str; 4] = ["project", "evidence", "checkpoint", "observation-file"];
        let mut values = [None; 4];
        let mut args = args.iter();
        while let Some(option) = args.next() {
            let option = option.to_str()?.strip_prefix("--")?;
            let (name, assigned) = match option.split_once('=') {
                Some((name, value)) => (name, Some(value)),
                None => (option, None),
            };
            if name.is_empty() {
                return None;
            }
            let mut matching = OPTIONS
                .iter()
                .enumerate()
                .filter(|(_, option)| option.starts_with(name));
            let (index, _) = matching.next()?;
            if matching.next().is_some() {
                return None;
            }
            let value = match assigned {
                Some(value) => value,
                None => {
                    let value = args.next()?.to_str()?;
                    if value.starts_with('-') && value != "-" {
                        return None;
                    }
                    value
                }
            };
            values[index] = Some(value);
        }
        // The observation file is ignored only after selecting a local checkpoint.
        Some((values[0]?, values[1]?, values[2]?))
    }

    fn settle_failure(reason: &str) -> (i32, String) {
        (2, format!("FAIL publication settle: {reason}"))
    }

    fn status(args: &[OsString]) -> Option<String> {
        let (project, evidence) = Self::status_options(&args[1..])?;
        let project = if project.is_empty() { "." } else { project };
        let project = Path::new(project).canonicalize().ok()?;
        let evidence = Path::new(evidence);
        let run_id = evidence.parent()?.file_name()?;
        let packet = project
            .join(".moru")
            .join("runs")
            .join(run_id)
            .join("continuation.json");
        let receipt = PendingPublicationStatus::receipt(evidence)?;
        let possible = Self::possible_checkpoints(&packet, evidence)?;
        let rows: HashSet<_> = receipt
            .get("record")?
            .get("items")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(|item| item.get("checkpoint")?.as_str())
            .collect();
        let mut unrecorded = possible
            .iter()
            .filter(|name| !rows.contains(name.as_str()))
            .peekable();
        if unrecorded.peek().is_some() {
            let preflight = Self::preflight_for_report(evidence)?;
            if preflight.is_object()
                && PendingPublicationPartition::might_defer(
                    &preflight,
                    unrecorded.map(String::as_str),
                )?
            {
                return None;
            }
        }

        // Admitting any subset of already recorded names cannot change the
        // outstanding list. Trust is still required to add any other name.
        let owed = PendingPublicationStatus::outstanding(&receipt, &[])?;
        Some(if owed.is_empty() {
            "no pending publication".into()
        } else {
            PendingPublicationStatus::reason(&owed)
        })
    }

    fn status_options(args: &[OsString]) -> Option<(&str, &str)> {
        let mut project = None;
        let mut evidence = None;
        let mut status = false;
        let mut words = args.iter();
        while let Some(word) = words.next() {
            let word = word.to_str()?;
            if word == "status" && !status {
                status = true;
                continue;
            }
            let (name, attached) = word
                .split_once('=')
                .map_or((word, None), |(name, value)| (name, Some(value)));
            let value = match attached {
                Some(value) => value,
                None => words
                    .next()?
                    .to_str()
                    .filter(|value| !value.starts_with('-') || *value == "-")?,
            };
            match name {
                "--project" => project = Some(value),
                "--evidence" => evidence = Some(value),
                // These options are accepted by the reference but unused for status.
                "--checkpoint" | "--observation-file" => {}
                _ => return None,
            }
        }
        status.then_some((project?, evidence?))
    }

    fn possible_checkpoints(packet: &Path, evidence: &Path) -> Option<Vec<String>> {
        let packet = match Self::report_input(packet, 256 * 1024)? {
            Err(ErrorKind::NotFound) => return Some(Vec::new()),
            Ok(packet) if packet.is_object() => packet,
            _ => {
                // The reference reads preflight before rejecting the packet.
                // An unsupported route shape there still belongs to Python.
                let preflight = Self::preflight_for_report(evidence)?;
                if preflight
                    .get("route")
                    .is_some_and(|route| !route.is_null() && !route.is_object())
                {
                    return None;
                }
                return Some(Vec::new());
            }
        };
        let work = packet.get("work")?.as_object()?;
        let Some(remaining) = work.get("remaining_work").filter(|value| !value.is_null()) else {
            // Missing or null declarations cannot contribute a new checkpoint.
            return Some(Vec::new());
        };
        let remaining = remaining.as_array()?;
        Some(
            remaining
                .iter()
                .filter_map(|item| item.get("checkpoint")?.as_str())
                .filter(|name| PendingPublicationReceipt::checkpoint(name))
                .map(str::to_owned)
                .collect(),
        )
    }

    fn preflight_for_report(evidence: &Path) -> Option<Value> {
        let evidence = PendingPublicationStatus::absolute_evidence(evidence)?;
        Some(Self::report_input(&evidence, 4 * 1024 * 1024)?.unwrap_or(Value::Null))
    }

    // Both reference readers discard unreadable or invalid JSON inputs.
    // A parse profile that Python might accept still requires its reader.
    fn report_input(path: &Path, limit: u64) -> Option<Result<Value, ErrorKind>> {
        let bytes = match PendingPublicationReceipt::read(path, limit)? {
            Ok(bytes) => bytes,
            Err(error) => return Some(Err(error)),
        };
        let Ok(text) = std::str::from_utf8(&bytes) else {
            return Some(Ok(Value::Null));
        };
        match serde_json::from_str(text) {
            Ok(value) => Some(Ok(value)),
            Err(_)
                if matches!(
                    PendingPublicationStatus::parse_input(text),
                    ParseOutcome::Invalid
                ) =>
            {
                Some(Ok(Value::Null))
            }
            Err(_) => None,
        }
    }
}
