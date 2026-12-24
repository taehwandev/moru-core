//! Native next CLI and read-only advice with supported bound ledgers.
//! Imports: std, existing source guard, CLI, session and verification owners. No state writes.
#[path = "next_advice.rs"]
mod advice;
#[path = "next_cli.rs"]
mod cli;
#[path = "next_ledger.rs"]
mod ledger;
#[path = "next_paths.rs"]
mod paths;
#[path = "next_session.rs"]
pub(crate) mod session;
use crate::{
    callback_state::LocalState as State,
    next_verification::{StdinGuard, Verification, VerificationSelectors},
    pretool_guard::CallbackGuard,
    python_json::{InputDiagnostic, PythonJson},
    python_text::PythonUtf8,
    text::Text,
};
use std::{env, ffi::OsString, fs, io::Write, os::unix::fs::MetadataExt, path::Path};
pub(crate) struct NextProcess;
impl NextProcess {
    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        let Some((code, text, stderr)) = execute(launcher, &args[1..]) else {
            crate::exec_python(launcher, args);
        };
        let written = if stderr {
            std::io::stderr().write_all(text.as_bytes())
        } else {
            std::io::stdout().write_all(text.as_bytes())
        };
        if written.is_ok() {
            code
        } else {
            1
        }
    }
}
fn execute(launcher: &OsString, args: &[OsString]) -> Option<(i32, String, bool)> {
    let core = CallbackGuard::root(launcher, "git")?;
    let cwd = env::current_dir().ok()?;
    let parsed = cli::NextCli::parse(args, &cwd)?;
    if let Some(exit) = parsed.exit {
        if !cli::NextCli::plain_exit(exit.2) {
            return None;
        }
        return Some(exit);
    }
    let mut input = StdinGuard::new()?;
    let home = paths::NextPaths::home()?;
    let home = home.as_path();
    let project = paths::NextPaths::project(&parsed.project, home)?;
    let explicit = match &parsed.evidence {
        Some(path) => match fs::metadata(path) {
            Ok(meta) if meta.is_file() => Some(paths::NextPaths::existing(path)?),
            Ok(_) => None,
            Err(e)
                if matches!(
                    e.kind(),
                    std::io::ErrorKind::NotFound | std::io::ErrorKind::NotADirectory
                ) || e.raw_os_error() == Some(libc::ELOOP) =>
            {
                None
            }
            Err(_) => return None,
        },
        None => None,
    };
    let evidence = match explicit {
        Some(path) => Some(path),
        None => session::NextSession::discover(&project)?,
    };
    let verification = Verification::discover(&project)?;
    if let Some(evidence) = evidence {
        // Do not infer absence through an explicit alias that could be retargeted.
        if !verification.remaining_selectors.is_empty()
            && parsed
                .evidence
                .is_some_and(|path| cwd.join(path) != evidence)
        {
            return None;
        }
        let text = selected(
            &project,
            &evidence,
            home,
            &parsed.format,
            &verification,
            &core,
        )?;
        input.commit();
        return Some((0, text, false));
    }
    let copyable = format!(
        "{} start --project {} --rules {} --command <route> --request \"<USER_REQUEST>\" \
         --intent <safe_slug> --target-summary \"<bounded target>\"",
        VerificationSelectors::sh_quote(home.join(".moru/bin/moru-hook").to_str()?),
        VerificationSelectors::sh_quote(project.to_str()?),
        VerificationSelectors::sh_quote(core.to_str()?)
    );
    let text = render(project.to_str()?, &copyable, &verification, &parsed.format);
    input.commit();
    Some((0, text, false))
}
fn selected(
    project: &Path,
    evidence: &Path,
    home: &Path,
    format: &str,
    verification: &Verification,
    core: &Path,
) -> Option<String> {
    let ledger = paths::NextPaths::ledger(evidence)?;
    let first_batch = if verification.remaining_selectors.is_empty() {
        None
    } else {
        // ExecutionReceipts reads active bindings under both locks, in this
        // order. Hold them through the final snapshot, including explicit paths.
        let state = project.join(".moru");
        State::safe_path(&state, evidence)?;
        let project_lock = State::lock(&state.join(".state.lock.lock"))?;
        let registry_lock = State::lock(&state.join(".run-registry.json.lock"))?;
        Some((
            project_lock,
            registry_lock,
            absent_ledger_snapshot(evidence, &ledger)?,
        ))
    };
    let preflight_bytes = if first_batch.is_some() {
        State::read(evidence, 1024 * 1024)?.into_bytes()
    } else {
        fs::read(evidence).ok()?
    };
    let source = match PythonUtf8::decode(&preflight_bytes) {
        Ok(source) => source,
        Err(error) => {
            return Some(render_unreadable(
                project.to_str()?,
                evidence.to_str()?,
                format,
                &error,
            ));
        }
    };
    if let Some(error) = unreadable_json(source) {
        return Some(render_unreadable(
            project.to_str()?,
            evidence.to_str()?,
            format,
            error,
        ));
    }
    let preflight = match PythonJson::parse(source) {
        Some(value) => value,
        None => {
            let error = stable_syntax_error(source)?;
            return Some(render_unreadable(
                project.to_str()?,
                evidence.to_str()?,
                format,
                &error,
            ));
        }
    };
    // Even a ledger with no accepted gates can carry failed or interrupted
    // executions. Leave all such histories to Python's receipt reconciliation.
    let recorded = if first_batch.is_some() {
        // The reference constructs the receipt reader, including resolving
        // its rules path, even when the ledger has not yet been created.
        if let Some(rules) = preflight.get("rules").filter(|v| PythonJson::truthy(v)) {
            paths::NextPaths::existing(Path::new(rules.as_str()?))?;
        }
        Default::default()
    } else {
        ledger::NextLedger::read(evidence, &ledger, &preflight, &preflight_bytes)?
    };
    let text = advice::NextAdvice::render(
        &project,
        &evidence,
        &preflight,
        &verification,
        format,
        &home.join(".moru/bin/moru-hook"),
        &recorded,
        Some(core),
    )?;
    if let Some((_, _, snapshot)) = &first_batch {
        if absent_ledger_snapshot(evidence, &ledger)? != *snapshot {
            return None;
        }
    }
    Some(text)
}

// Check both sides of selection, including directory changes from a transient
// ledger replacement. Never follow a dangling ledger link as a missing file.
fn absent_ledger_snapshot(evidence: &Path, ledger: &Path) -> Option<[(u64, u64, i64, i64); 2]> {
    let directory = fs::symlink_metadata(evidence.parent()?).ok()?;
    let file = fs::symlink_metadata(evidence).ok()?;
    if !directory.is_dir() || !file.is_file() || paths::NextPaths::existing(evidence)? != evidence {
        return None;
    }
    match fs::symlink_metadata(ledger) {
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => Some(
            [directory, file].map(|meta| (meta.dev(), meta.ino(), meta.ctime(), meta.ctime_nsec())),
        ),
        _ => None,
    }
}

fn stable_syntax_error(source: &str) -> Option<String> {
    let source = Text::universal_newlines(source);
    let Err(InputDiagnostic::Syntax(legacy)) =
        PythonJson::parse_with_diagnostic(&source, None, Some(false))
    else {
        return None;
    };
    let Err(InputDiagnostic::Syntax(modern)) =
        PythonJson::parse_with_diagnostic(&source, None, Some(true))
    else {
        return None;
    };
    (legacy == modern).then_some(legacy)
}

fn unreadable_json(source: &str) -> Option<&'static str> {
    if source.starts_with('\u{feff}') {
        Some("Unexpected UTF-8 BOM (decode using utf-8-sig): line 1 column 1 (char 0)")
    } else if source.is_empty() {
        Some("Expecting value: line 1 column 1 (char 0)")
    } else {
        None
    }
}

fn render_unreadable(project: &str, evidence: &str, format: &str, error: &str) -> String {
    if format == "json" {
        let quote = |text: &str| serde_json::to_string(text).unwrap();
        return format!(
            "{{\"error\": {}, \"evidence\": {}, \"project\": {}, \"status\": \"unreadable_preflight\"}}\n",
            quote(error), quote(evidence), quote(project)
        );
    }
    format!(
        "SUCCESS next (unreadable_preflight)\n- project: {project}\n- next step: start\n- copyable command: \n"
    )
}

fn render(project: &str, copyable: &str, verification: &Verification, format: &str) -> String {
    if format == "json" {
        let quote = |text: &str| serde_json::to_string(text).unwrap();
        return format!(
            "{{\"copyable_command\": {}, \"next_step\": \"start\", \
             \"project\": {}, \"status\": \"no_active_run\", \
             \"verification\": {}}}\n",
            quote(copyable),
            quote(project),
            verification.json()
        );
    }
    let mut lines = vec![
        "SUCCESS next (no_active_run)".to_owned(),
        format!("- project: {project}"),
        "- next step: start".to_owned(),
        format!("- copyable command: {copyable}"),
    ];
    advice::NextAdvice::append_verification_markdown(&mut lines, verification);
    lines.join("\n") + "\n"
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn first_batch_declines_a_new_ledger_or_replaced_preflight() {
        let root = env::temp_dir()
            .canonicalize()
            .unwrap()
            .join(format!("moru-first-batch-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let evidence = root.join("worker.json");
        let ledger = paths::NextPaths::ledger(&evidence).unwrap();
        assert_eq!(ledger, root.join("worker-gate-evidence.json"));
        fs::write(&evidence, "{}").unwrap();
        let snapshot = || absent_ledger_snapshot(&evidence, &ledger);
        let before = snapshot().unwrap();
        assert_eq!(snapshot(), Some(before));
        fs::write(&ledger, "{}").unwrap();
        assert_eq!(snapshot(), None);
        fs::remove_file(&ledger).unwrap();
        let replacement = root.join("replacement");
        fs::write(&replacement, "{}").unwrap();
        fs::rename(replacement, &evidence).unwrap();
        assert_ne!(snapshot().unwrap(), before);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn json_preserves_python_spacing_unicode_and_empty_verification() {
        assert_eq!(
            render("/한글", "start", &Verification::default(), "json"),
            "{\"copyable_command\": \"start\", \"next_step\": \"start\", \
             \"project\": \"/한글\", \"status\": \"no_active_run\", \
             \"verification\": {\"changed_paths\": [], \"coverage_note\": \"\", \
             \"matched_test_modules\": [], \"next_verify_batch\": [], \"omissions\": [], \
             \"remaining_test_selectors\": [], \"suggested_commands\": [], \
             \"test_selectors\": []}}\n"
        );
    }

    #[test]
    fn markdown_preserves_empty_verification_guidance() {
        assert_eq!(
            render("/project", "start", &Verification::default(), "markdown"),
            "SUCCESS next (no_active_run)\n- project: /project\n- next step: start\n\
             - copyable command: start\n"
        );
    }
}
