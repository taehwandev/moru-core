//! owner: offline experience evaluator launcher; allowed imports: existing
//! fixture/record/report owners, source and encoding guard, local date and hash;
//! forbidden imports: stores, providers or writes; callers/tests: stable alias
//! and private memory probe; verification: test_agent_experience_eval.py.
use super::{
    experience::ExperienceMetrics, experience_fixture::ExperienceFixture,
    experience_records::ExperienceRecords, memory_local_date::local_date,
};
use crate::{
    argparse_help::ArgparseHelp,
    memory_terms::MemoryTerms,
    overhead_report_text::OverheadReportText,
    pretool_guard::CallbackGuard,
    python_encoding::PythonEncoding,
    python_input_file::{FileRead, PythonInputFile},
    python_text::PythonText,
};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    ffi::OsString,
    io::{self, Write},
    path::{Component, Path, PathBuf},
};

const ENTRY: &str = "experience-eval";
const PROG: &str = "agent_experience_eval.py";
const USAGE: &[&str] = &["[-h]", "[--engine-root ENGINE_ROOT]", "[--fixture FIXTURE]"];
const DEFAULT_FIXTURE: &str = "tests/fixtures/project-memory-experience-cases.json";
const ENGINE: &str = "scripts/agent_project_memory.py";
const MEASUREMENT: &str = "rendered retrieval only; listing cases and applicability judgments are excluded from retrieval metrics";

pub(crate) struct ExperienceCli;

impl ExperienceCli {
    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        let output = match Self::report(launcher, &args[1..]) {
            Some(Ok(output)) => output,
            Some(Err(error)) => {
                let Some(width) = plain_width() else {
                    crate::exec_python(launcher, args);
                };
                let usage = ArgparseHelp::usage(PROG, USAGE, width);
                let _ = write!(io::stderr().lock(), "{usage}{PROG}: error: {error}\n");
                return 2;
            }
            None => crate::exec_python(launcher, args),
        };
        let mut stdout = io::stdout().lock();
        i32::from(
            stdout
                .write_all(output.as_bytes())
                .and_then(|()| stdout.flush())
                .is_err(),
        )
    }

    fn report(launcher: &OsString, args: &[OsString]) -> Option<Result<String, String>> {
        if !PythonEncoding::utf8() {
            return None;
        }
        let root = CallbackGuard::root(launcher, ENTRY)?;
        match early_action(args)? {
            EarlyAction::Help => return plain_help().map(Ok),
            EarlyAction::Ambiguous(text) => {
                return Some(Err(format!(
                    "ambiguous option: {text} could match --help, --engine-root, --fixture"
                )))
            }
            EarlyAction::Continue => {}
        }
        let fixture_path = match fixture_path(&root, args)? {
            Ok(path) => path,
            Err(error) => return Some(Err(error)),
        };
        // A conservative digit limit allows exact fallback for larger inputs.
        let (fixture, bytes) = match ExperienceFixture::decode(fixture_path.as_os_str(), 640, true)?
        {
            Ok(fixture) => fixture,
            Err(error) => return Some(Err(error)),
        };
        if !portable_text(&fixture) {
            return None;
        }
        if let Err(error) = ExperienceFixture::validate(&fixture) {
            return Some(Err(error));
        }
        Self::render(&root, snapshot(&fixture_path, &bytes)?, fixture).map(Ok)
    }

    fn limits() -> Option<Value> {
        Some(json!({
            "items": env!("MORU_EXPERIENCE_MAX_RECALL_ITEMS").parse::<u64>().ok()?,
            "chars": env!("MORU_EXPERIENCE_MAX_RECALL_CHARS").parse::<u64>().ok()?,
            "previous": env!("MORU_EXPERIENCE_MAX_PREVIOUS_CHARS").parse::<u64>().ok()?,
        }))
    }

    fn render(root: &Path, source: Value, mut fixture: Value) -> Option<String> {
        let today = local_date()?;
        let mut evaluation = json!({
            "today": today, "unicode": MemoryTerms::version(),
            "limits": Self::limits()?,
        });
        evaluation["records"] = fixture.get_mut("records")?.take();
        evaluation["cases"] = fixture.get_mut("cases")?.take();
        let report = Self::evaluate(evaluation)?;
        if local_date()? != today {
            return None;
        }
        let mut output = Self::assemble(root, source, &today, report)?;
        output.push('\n');
        Some(output)
    }

    pub(super) fn complete(root: &Path, mut payload: Value) -> Option<Value> {
        let fixture = PathBuf::from(payload.get("fixture")?.as_str()?);
        let fields = payload.as_object()?.len();
        let custom = payload.get("case_ids").is_some();
        let digits = if fields == 2 && payload.get("evaluation").is_some() {
            payload.get("evaluation")?.get("today")?.as_str()?;
            640
        } else {
            if fields != 5 + usize::from(custom)
                || payload.get("unicode")?.as_str()? != MemoryTerms::version()
                || Path::new(payload.get("engine")?.as_str()?) != root.join(ENGINE)
                || !payload.get("today")?.is_string()
                || (custom && !payload.get("case_ids")?.as_bool()?)
                || (!custom && fixture != root.join(DEFAULT_FIXTURE))
            {
                return None;
            }
            usize::try_from(payload.get("digit_limit")?.as_u64()?).ok()?
        };
        // The report, input digest and ordered case identities share one read.
        let (mut data, bytes) =
            ExperienceFixture::decode(fixture.as_os_str(), digits, false)?.ok()?;
        ExperienceFixture::validate(&data).ok()?;
        let source = snapshot(&fixture, &bytes)?;
        let mut packet = json!({"text": null});
        if custom {
            packet["case_ids"] = Value::Array(
                data["cases"]
                    .as_array()?
                    .iter()
                    .map(|case| case["id"].clone())
                    .collect(),
            );
        }
        let evaluation = if let Some(input) = payload.get_mut("evaluation") {
            // Reject stale rows supplied by older callers after file replacement.
            for key in ["records", "cases"] {
                if input.get(key)? != data.get(key)? {
                    return None;
                }
            }
            input.take()
        } else {
            let mut evaluation = json!({
                "today":payload.get("today")?, "unicode":MemoryTerms::version(),
                "limits": Self::limits()?
            });
            evaluation["records"] = data.get_mut("records")?.take();
            evaluation["cases"] = data.get_mut("cases")?.take();
            evaluation
        };
        let today = evaluation.get("today")?.as_str()?.to_owned();
        let report = Self::evaluate(evaluation)?;
        packet["case_count"] = report.get("case_count")?.as_u64()?.into();
        packet["text"] = Self::assemble(root, source, &today, report)?.into();
        packet["evaluation_date"] = today.into();
        Some(packet)
    }

    fn assemble(root: &Path, source: Value, today: &str, report: Value) -> Option<String> {
        let mut result = json!({
            "schema_version": 1, "synthetic": true, "evaluation_date": today,
            "measurement": MEASUREMENT,
        });
        let Value::Object(fields) = report else {
            return None;
        };
        result.as_object_mut()?.extend(fields);
        result["inputs"] = json!({
            "engine": provenance(&root.join(ENGINE))?,
            "fixture": source,
        });
        OverheadReportText::json(&result)
    }

    pub(super) fn evaluate(mut payload: Value) -> Option<Value> {
        if payload.as_object()?.len() != 5
            || payload.get("unicode")?.as_str()? != MemoryTerms::version()
        {
            return None;
        }
        let today = payload.get("today")?.as_str()?.to_owned();
        ExperienceRecords::prepare_rows(payload.get_mut("records")?.as_array_mut()?, &today)?;
        ExperienceMetrics::recall(&payload)
    }

    pub(super) fn input_provenance(payload: &Value) -> Option<Value> {
        let engine = Path::new(payload.get("engine")?.as_str()?);
        let fixture = Path::new(payload.get("fixture")?.as_str()?);
        Some(json!({"engine": provenance(engine)?, "fixture": provenance(fixture)?}))
    }

    pub(super) fn report_text(payload: &Value) -> Option<Value> {
        let report = payload.get("report")?;
        report.as_object()?;
        Some(json!({"text": OverheadReportText::json(report)?}))
    }
}

#[derive(Debug, PartialEq)]
enum EarlyAction<'a> {
    Help,
    Ambiguous(&'a str),
    Continue,
}

// The empty prefix is the only ambiguous prefix of these three long options.
// Some interpreters classify it before processing even a leading help action.
fn early_action(args: &[OsString]) -> Option<EarlyAction<'_>> {
    let prescan = env!("MORU_ARGPARSE_AMBIGUITY") == "prescan";
    for raw in args.iter().take(if prescan { args.len() } else { 1 }) {
        let text = raw.to_str()?;
        if text == "--" {
            break;
        }
        if text.starts_with("--=") {
            return text
                .bytes()
                .all(|b| b.is_ascii_graphic())
                .then_some(EarlyAction::Ambiguous(text));
        }
    }
    let help = matches!(
        args.first().and_then(|arg| arg.to_str()),
        Some("-h" | "--h" | "--he" | "--hel" | "--help")
    );
    Some(if help {
        EarlyAction::Help
    } else {
        EarlyAction::Continue
    })
}

fn fixture_path(root: &Path, args: &[OsString]) -> Option<Result<PathBuf, String>> {
    let mut words = args.iter();
    let (mut fixture, mut engine) = (None, None);
    while let Some(raw) = words.next() {
        let raw = raw.to_str()?;
        let (flag, inline) = raw
            .split_once('=')
            .map_or((raw, None), |(flag, text)| (flag, Some(text)));
        let (name, destination) = match flag {
            flag if flag.len() > 2 && "--fixture".starts_with(flag) => ("--fixture", &mut fixture),
            flag if flag.len() > 2 && "--engine-root".starts_with(flag) => {
                ("--engine-root", &mut engine)
            }
            _ => return None, // Unproven ordering and diagnostics stay with argparse.
        };
        let path = match inline {
            Some(path) => path,
            None => {
                let Some(value) = words.next() else {
                    return Some(Err(format!("argument {name}: expected one argument")));
                };
                value
                    .to_str()
                    .filter(|word| PythonText::ordinary_option_value(word))?
            }
        };
        if path.starts_with("//") {
            return None;
        }
        // Match pathlib's lexical spelling before opening or reporting a path.
        let normalized: PathBuf = Path::new(path)
            .components()
            .filter(|part| *part != Component::CurDir)
            .collect();
        *destination = Some(if normalized.as_os_str().is_empty() {
            ".".into()
        } else {
            normalized
        });
    }
    if let Some(engine) = engine {
        if engine.canonicalize().ok()? != root.join("scripts").canonicalize().ok()? {
            return None;
        }
    }
    Some(Ok(fixture.unwrap_or_else(|| root.join(DEFAULT_FIXTURE))))
}

fn plain_width() -> Option<usize> {
    if std::env::var_os("FORCE_COLOR").is_some()
        || unsafe { libc::isatty(1) != 0 || libc::isatty(2) != 0 }
    {
        return None;
    }
    let columns = match std::env::var("COLUMNS") {
        Ok(value) if value.is_ascii() => value.trim().parse::<usize>().ok()?,
        Err(std::env::VarError::NotPresent) => 80,
        _ => return None,
    };
    (32..=512).contains(&columns).then(|| columns - 2)
}

fn plain_help() -> Option<String> {
    let width = plain_width()?;
    let description = env!("MORU_EXPERIENCE_DESCRIPTION");
    if description.is_empty() {
        return None;
    }
    Some(ArgparseHelp::help(
        PROG,
        USAGE,
        description,
        env!("MORU_ARGPARSE_OPTIONS_TITLE"),
        &[
            ("-h, --help", "show this help message and exit"),
            ("--engine-root ENGINE_ROOT", ""),
            ("--fixture FIXTURE", ""),
        ],
        width,
    ))
}

fn portable_text(value: &Value) -> bool {
    // The launcher cannot query the runtime interpreter's Unicode database.
    // These established Latin, CJK, kana and Hangul code points have stable term,
    // case and whitespace classifications across the supported interpreters.
    fn text(value: &str) -> bool {
        !unstable_dotted_component(value)
            && value.chars().all(|ch| {
                ch.is_ascii()
                    || matches!(
                        ch,
                        '\u{00a0}'..='\u{00ff}'
                            | '\u{3001}'..='\u{3002}'
                            | '\u{300c}'..='\u{300f}'
                            | '\u{3041}'..='\u{3096}'
                            | '\u{3099}'..='\u{309f}'
                            | '\u{30a0}'..='\u{30ff}'
                            | '\u{4e00}'..='\u{9fa5}'
                            | '\u{ac00}'..='\u{d7a3}'
                    )
            })
    }
    match value {
        Value::String(value) => text(value),
        Value::Array(values) => values.iter().all(portable_text),
        Value::Object(values) => values
            .iter()
            .all(|(key, value)| text(key) && portable_text(value)),
        _ => true,
    }
}

// A component starting with two dots can have a version-dependent pathlib
// stem, including before a trailing "/.". Interior dots are stable.
fn unstable_dotted_component(value: &str) -> bool {
    value
        .split(|ch: char| !ch.is_alphanumeric() && !matches!(ch, '_' | '-' | '.'))
        .any(|component| component.starts_with(".."))
}

fn provenance(path: &Path) -> Option<Value> {
    let FileRead::Bytes(bytes) = PythonInputFile::read(path.as_os_str(), 4 * 1024 * 1024, false)?
    else {
        return None;
    };
    snapshot(path, &bytes)
}

#[test]
fn help_and_ambiguity_respect_the_argument_parser_profile() {
    use EarlyAction::*;
    let args = ["--=x", "--=y"].map(OsString::from);
    assert_eq!(early_action(&args), Some(Ambiguous("--=x")));
    let args = ["--help", "--", "--=x"].map(OsString::from);
    assert_eq!(early_action(&args), Some(Help));
    assert_eq!(early_action(&["--fixture=--=x".into()]), Some(Continue));
    assert_eq!(early_action(&["--=a b".into()]), None);
    let args = ["--hel", "--=x", "--=y"].map(OsString::from);
    let expected = if env!("MORU_ARGPARSE_AMBIGUITY") == "prescan" {
        Ambiguous("--=x")
    } else {
        Help
    };
    assert_eq!(early_action(&args), Some(expected));
}

#[test]
fn kana_and_unambiguous_dash_paths_keep_the_native_profile() {
    assert!(portable_text(
        &json!({"body":"「ガイド」を読み、てすと。か\u{3099}"})
    ));
    assert!(!portable_text(&json!({"body":"\u{3097}"})));
    assert!(!portable_text(&json!({"request":"src/..かな"})));
    for word in ["-", "-2", "-.5", "-1.5"] {
        let args = ["--fixture".into(), OsString::from(word)];
        assert_eq!(
            fixture_path(Path::new("."), &args).unwrap().unwrap(),
            Path::new(word)
        );
    }
    for option in ["--help", "--engine-root", "-1e4", "--"] {
        let args = ["--fixture".into(), OsString::from(option)];
        assert!(fixture_path(Path::new("."), &args).is_none());
    }
}

fn snapshot(path: &Path, bytes: &[u8]) -> Option<Value> {
    let resolved = path.canonicalize().ok()?;
    Some(json!({"path": resolved.to_str()?, "sha256": format!("{:x}", Sha256::digest(bytes))}))
}
