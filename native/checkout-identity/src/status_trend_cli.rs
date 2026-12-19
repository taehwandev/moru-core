//! Owner: status report CLI selection and rendering. Allowed imports: goal usage and trend pipeline,
//! discovery, source guard, Python JSON/text and status clock. Forbidden: writes and subprocesses.
//! Callers/tests: status process dispatch and native status command tests.
use crate::{
    argparse_help::ArgparseHelp,
    completion_process::{status_trend_pipeline, status_trend_projects},
    discovery_fs::DiscoveryFs,
    pretool_guard::CallbackGuard,
    python_json::{Number, Object, PythonJson, Value as PythonValue},
    python_text::PythonText,
    status_snapshot::StatusSnapshot,
};
use serde_json::{json, Value};
use std::{
    env,
    ffi::OsStr,
    io::{self, IsTerminal},
    path::{Path, PathBuf},
};

impl StatusOptions<'_> {
    pub(crate) fn help(launcher: &OsStr) -> Option<String> {
        CallbackGuard::root(launcher, "agent-os-status")?;
        if io::stdout().is_terminal()
            || env::var_os("FORCE_COLOR").is_some_and(|setting| !setting.is_empty())
            || env::var_os("LANGUAGE").is_some_and(|setting| !setting.is_empty())
        {
            return None;
        }
        for key in ["LC_ALL", "LC_MESSAGES", "LANG"] {
            if let Some(locale) = env::var_os(key) {
                if !matches!(
                    locale.to_str()?,
                    "" | "C" | "POSIX" | "C.UTF-8" | "en_US.UTF-8"
                ) {
                    return None;
                }
            }
        }
        let columns = match env::var_os("COLUMNS") {
            Some(value) => value.to_str()?.parse::<usize>().ok()?,
            None => 80,
        };
        if !(72..=512).contains(&columns) {
            return None;
        }
        // Newer argparse wraps between the members of the exclusive report group.
        let group: &[&str] = if env!("MORU_ARGPARSE_SPLIT_GROUPS") == "1" {
            &[
                "[--long-runs |",
                "--efficiency-trends |",
                "--goal-usage ROLLOUT]",
            ]
        } else {
            &["[--long-runs | --efficiency-trends | --goal-usage ROLLOUT]"]
        };
        let mut parts = vec!["[-h]", "[--project PROJECT]", "[--validate]"];
        parts.extend_from_slice(group);
        parts.extend_from_slice(&[
            "[--work-type {unknown,fix,feature,refactor,review,validation}]",
            "[--all-projects]",
            "[--workspace-root WORKSPACE_ROOT]",
            "[--month MONTH]",
            "[--spill-db SPILL_DB]",
            "[--codex-db CODEX_DB]",
        ]);
        Some(ArgparseHelp::help(
            "agent-os-status.py",
            &parts,
            "Show Moru Core runtime status",
            env!("MORU_ARGPARSE_OPTIONS_TITLE"),
            &[
                ("-h, --help", "show this help message and exit"),
                ("--project PROJECT", ""),
                ("--validate", "validate the external status contract"),
                (
                    "--long-runs",
                    "list shell and HQ runs, flagging stale updates",
                ),
                (
                    "--efficiency-trends",
                    "report content-free run efficiency and cohort trends",
                ),
                (
                    "--goal-usage ROLLOUT",
                    "report aggregate Codex Goal turn usage from one local rollout",
                ),
                (
                    "--work-type {unknown,fix,feature,refactor,review,validation}",
                    "operator-supplied cohort for --goal-usage",
                ),
                (
                    "--all-projects",
                    "aggregate across governed projects under --workspace-root",
                ),
                (
                    "--workspace-root WORKSPACE_ROOT",
                    "workspace root for --all-projects",
                ),
                (
                    "--month MONTH",
                    "optional YYYY-MM prefix filter for efficiency trends",
                ),
                ("--spill-db SPILL_DB", "override Spill events.sqlite3 path"),
                ("--codex-db CODEX_DB", "override Codex state_5.sqlite path"),
            ],
            columns - 2,
        ))
    }
}

#[derive(Default)]
pub(crate) struct StatusOptions<'a> {
    pub(crate) validated: bool,
    pub(crate) long_runs: bool,
    pub(crate) efficiency_trends: bool,
    pub(crate) goal_usage: Option<&'a str>,
    work_type: Option<&'a str>,
    pub(crate) project: Option<&'a str>,
    all: bool,
    workspace: Option<&'a str>,
    spill: Option<&'a str>,
    codex: Option<&'a str>,
    month: &'a str,
}

impl<'a> StatusOptions<'a> {
    const FLAGS: [&'static str; 12] = [
        "--goal-usage",
        "--work-type",
        "--help",
        "--project",
        "--validate",
        "--long-runs",
        "--efficiency-trends",
        "--all-projects",
        "--workspace-root",
        "--spill-db",
        "--codex-db",
        "--month",
    ];

    pub(crate) fn from_words(words: &[&'a str]) -> Option<Self> {
        let mut options = Self::default();
        let mut iter = words.iter().copied();
        while let Some(arg) = iter.next() {
            let (key, attached) = arg
                .split_once('=')
                .map_or((arg, None), |(key, value)| (key, Some(value)));
            if key == "--" {
                return None;
            }
            let mut matching = Self::FLAGS.into_iter().filter(|flag| flag.starts_with(key));
            let key = matching.next()?;
            if matching.next().is_some() {
                return None;
            }
            match key {
                "--help" => return None,
                "--efficiency-trends" | "--long-runs" | "--validate" | "--all-projects" => {
                    if attached.is_some() {
                        return None;
                    }
                    match key {
                        "--efficiency-trends" => options.efficiency_trends = true,
                        "--long-runs" => options.long_runs = true,
                        "--validate" => options.validated = true,
                        _ => options.all = true,
                    }
                    continue;
                }
                _ => {}
            }
            let value = match attached {
                Some(value) => value,
                None => iter
                    .next()
                    .filter(|value| PythonText::ordinary_option_value(value))?,
            };
            match key {
                "--project" => options.project = Some(value),
                "--workspace-root" => options.workspace = Some(value),
                "--spill-db" => options.spill = Some(value),
                "--codex-db" => options.codex = Some(value),
                "--month" => options.month = value,
                "--goal-usage" => options.goal_usage = Some(value),
                "--work-type"
                    if matches!(
                        value,
                        "unknown" | "fix" | "feature" | "refactor" | "review" | "validation"
                    ) =>
                {
                    options.work_type = Some(value)
                }
                _ => return None,
            }
        }
        // argparse validates every --work-type occurrence independently of
        // report selection. Only the goal report consumes its last value.
        if (options.long_runs && options.efficiency_trends)
            || (options.goal_usage.is_some() && (options.long_runs || options.efficiency_trends))
        {
            return None;
        }
        Some(options)
    }
}

fn expand(value: &str) -> Option<PathBuf> {
    if value.starts_with("//") {
        return None;
    }
    DiscoveryFs::expand(Path::new(if value.is_empty() { "." } else { value }))
}

#[cfg(test)]
mod cohort_tests {
    use super::StatusOptions;

    #[test]
    fn validates_cohorts_independently_of_report_selection() {
        for flag in [
            "--long-runs",
            "--efficiency-trends",
            "--validate",
            "--goal-usage=file",
        ] {
            let parsed =
                StatusOptions::from_words(&[flag, "--work-t=fix", "--work-type", "review"])
                    .unwrap();
            assert_eq!(parsed.work_type, Some("review"));
            assert!(
                StatusOptions::from_words(&[flag, "--work-type=bad", "--work-type=fix"]).is_none()
            );
            assert!(StatusOptions::from_words(&[flag, "--w=fix"]).is_none());
        }
        assert!(StatusOptions::from_words(&[
            "--long-runs",
            "--goal-usage=file",
            "--work-type=fix"
        ])
        .is_none());
    }
}

impl StatusOptions<'_> {
    pub(crate) fn goal_report(&self, launcher: &OsStr) -> Option<String> {
        CallbackGuard::root(launcher, "agent-os-status")?;
        let report = crate::goal_rollout_usage::read(
            Path::new(self.goal_usage?),
            self.work_type.unwrap_or("unknown"),
        )
        .ok()??;
        report_line(report, true)
    }

    pub(crate) fn trend_snapshot(&self, launcher: &OsStr) -> Option<String> {
        CallbackGuard::root(launcher, "agent-os-status")?;
        let home = PathBuf::from(env::var_os("HOME")?);
        let projects = if self.all {
            let workspace = match self.workspace {
                Some(value) => expand(value)?,
                None => home.join("git"),
            };
            let root = DiscoveryFs::resolve_allow_missing(&workspace)?;
            let result = status_trend_projects::discover(&json!({"root": root.to_str()?}))?;
            result
                .get("projects")?
                .as_array()?
                .iter()
                .map(|p| Some(PathBuf::from(p.as_str()?)))
                .collect::<Option<Vec<_>>>()?
        } else {
            let project = match self.project {
                Some(value) => expand(value)?,
                None => env::current_dir().ok()?,
            };
            vec![DiscoveryFs::resolve_allow_missing(&project)?]
        };
        let spill = match self.spill {
            Some(value) => expand(value)?,
            None => home.join("Library/Application Support/Spill/token-metering/events.sqlite3"),
        };
        let codex = match self.codex {
            Some(value) => expand(value)?,
            None => home.join(".codex/state_5.sqlite"),
        };
        let month = self.month.trim_matches(PythonText::whitespace);
        let mut report = status_trend_pipeline::report(&projects, &spill, &codex, month)?;
        report.as_object_mut()?.insert(
            "captured_at".into(),
            Value::String(StatusSnapshot::capture_time()?),
        );
        report_line(report, false)
    }
}

// Keep the report's existing strings. Only its final Python-compatible
// representation needs a text buffer.
fn report_line(mut report: Value, ascii: bool) -> Option<String> {
    report.sort_all_objects();
    let mut line = PythonJson::render(&project(report, 0)?, false, ascii)?;
    line.push('\n');
    Some(line)
}

fn project(value: Value, depth: usize) -> Option<PythonValue> {
    if depth > 128 {
        return None;
    }
    Some(match value {
        Value::Null => PythonValue::Null,
        Value::Bool(flag) => PythonValue::Bool(flag),
        Value::String(text) => PythonValue::String(text),
        Value::Number(n) => PythonValue::Number(if n.is_f64() {
            Number::Float(n.as_f64()?)
        } else {
            Number::Integer(n.to_string())
        }),
        Value::Array(items) => PythonValue::Array(
            items
                .into_iter()
                .map(|item| project(item, depth + 1))
                .collect::<Option<_>>()?,
        ),
        Value::Object(items) => {
            let mut object = Object::new();
            for (key, item) in items {
                object.insert(key, project(item, depth + 1)?);
            }
            PythonValue::Object(object)
        }
    })
}

#[cfg(test)]
mod rendering {
    use super::*;

    #[test]
    fn direct_projection_matches_text_round_trip() {
        let mut value =
            json!({"한": [null, true, -0.0, 1e-8, u64::MAX], "a": {"z": "😀", "b": -1}});
        value.sort_all_objects();
        let original = PythonJson::parse(&value.to_string()).unwrap();
        for ascii in [true, false] {
            assert_eq!(
                report_line(value.clone(), ascii).unwrap(),
                PythonJson::render(&original, false, ascii).unwrap() + "\n"
            );
        }
        assert!(project(Value::Null, 129).is_none());
    }
}
