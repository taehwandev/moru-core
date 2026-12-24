//! Owner: work-cards read/context/closed-settlement ingress and JSON formatting.
//! Allowed: std, serde_json, card owners and existing source/FS/time readers.
//! Forbidden: SQL, schema creation/migrations, lifecycle authority, caches.
//! Callers/tests: launcher_main; native card tests and transported smoke.
use crate::{
    cards_identity::CardRepository, cards_recall::CardRecall, cards_resume::CardResume,
    cards_resume_process::CardResumeProcess, cards_store::CardStore,
    cards_transaction::CardTransaction, discovery_fs::DiscoveryFs, pretool_guard::CallbackGuard,
    status_snapshot::StatusSnapshot, statusline::Renderer,
};
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    env,
    ffi::OsString,
    io::{Read, Write},
    path::PathBuf,
};

pub(crate) struct CardsProcess;

impl CardsProcess {
    pub(crate) fn resolve(launcher: &OsString, project: PathBuf) -> Option<(PathBuf, PathBuf)> {
        context(launcher, project)
    }

    pub(crate) fn state_home() -> Option<PathBuf> {
        state_home()
    }

    pub(crate) fn probe(launcher: &OsString, args: &[OsString]) -> i32 {
        if args.len() != 2
            || !matches!(
                args[1].to_str(),
                Some("list" | "context" | "count-open" | "resume-menu")
            )
            || CallbackGuard::root(launcher, "git").is_none()
        {
            return 125;
        }
        let mut bytes = Vec::new();
        if std::io::stdin()
            .take(65537)
            .read_to_end(&mut bytes)
            .is_err()
            || bytes.len() > 65536
        {
            return 125;
        }
        let result = serde_json::from_slice::<Value>(&bytes)
            .ok()
            .and_then(|payload| probe_result(&payload, args[1].to_str()?));
        let Some(result) = result else {
            return 125;
        };
        let Ok(mut output) = serde_json::to_vec(&json!({"schema_version":1,"result":result}))
        else {
            return 125;
        };
        output.push(b'\n');
        if output.len() > 1024 * 1024 {
            return 125;
        }
        if std::io::stdout().write_all(&output).is_ok() {
            0
        } else {
            1
        }
    }

    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        // Keep bundled dependency notices in distributed binaries as well as
        // in the source checkout required by the installation contract.
        std::hint::black_box(include_str!("../SQLITE-NOTICES.txt"));
        if let Some(code) = CardResumeProcess::run(launcher, &args[1..]) {
            return code;
        }
        if let Some((code, output)) = close(launcher, &args[1..]) {
            let result = if code == 0 {
                std::io::stdout().write_all(output.as_bytes())
            } else {
                std::io::stderr().write_all(output.as_bytes())
            };
            return if result.is_ok() { code } else { 1 };
        }
        let Some(output) = snapshot(launcher, &args[1..]) else {
            crate::exec_python(launcher, args);
        };
        match std::io::stdout().write_all(output.as_bytes()) {
            Ok(()) => 0,
            Err(_) => 1,
        }
    }
}

fn probe_result(payload: &Value, operation: &str) -> Option<Value> {
    let repo = payload.get("repo")?.as_str()?;
    if repo.len() != 24
        || !repo
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    {
        return None;
    }
    let state = state_home()?;
    let database = state.join("work-cards/cards.sqlite3");
    if operation == "count-open" {
        let count = match CardStore::open(&database)? {
            Some(store) => store.count_open(repo)?,
            None => 0,
        };
        return Some(json!({"count": count}));
    }
    let context = operation == "context";
    let current = if context {
        Some(payload.get("current_work_id")?.as_str()?)
    } else {
        None
    };
    let all = match operation {
        "context" => false,
        "resume-menu" if payload.as_object()?.len() == 1 => true,
        "list" => payload.get("include_settled")?.as_bool()?,
        _ => return None,
    };
    let rows = match CardStore::open(&database)? {
        Some(store) => store.snapshot(repo, all)?,
        None => json!([]),
    };
    // The Python picker owns input and dispatch. Project the same frozen menu
    // as the public CLI without transporting every typed SQLite cell.
    if operation == "resume-menu" {
        let menu = CardResume::menu(&rows)?;
        return Some(json!({"menu": menu}));
    }
    match current {
        Some(current) => CardRecall::evaluate(&rows, current),
        None => Some(json!({"rows":rows})),
    }
}

fn list_selection(args: &[OsString]) -> Option<(PathBuf, bool)> {
    let mut project = env::current_dir().ok()?;
    let mut words = args.iter();
    loop {
        let flag = words.next()?.to_str()?;
        if flag == "list" {
            let all = !words.as_slice().is_empty();
            return words.all(|word| word == "--all").then_some((project, all));
        }
        let path = if flag == "--project" {
            let value = words.next()?.to_str()?;
            // Leave option-like values to argparse unless explicitly attached.
            if value.starts_with('-') && value != "-" {
                return None;
            }
            value
        } else {
            flag.strip_prefix("--project=")?
        };
        // argparse keeps the final occurrence and pathlib maps an empty path to ".".
        project = PathBuf::from(if path.is_empty() { "." } else { path });
    }
}

fn snapshot(launcher: &OsString, args: &[OsString]) -> Option<String> {
    let (project, all) = list_selection(args)?;
    CallbackGuard::root(launcher, "git")?;
    let project = DiscoveryFs::resolve_allow_missing(&project)?;
    let state = state_home()?;
    let Some(store) = CardStore::open(&state.join("work-cards/cards.sqlite3"))? else {
        return Some("[]\n".into());
    };
    let repo = CardRepository::key(&project)?;
    render(&store.list(&repo, all)?)
}

fn context(launcher: &OsString, project: PathBuf) -> Option<(PathBuf, PathBuf)> {
    CallbackGuard::root(launcher, "git")?;
    context_path(project)
}

fn context_path(project: PathBuf) -> Option<(PathBuf, PathBuf)> {
    let project = DiscoveryFs::resolve(&project)?;
    Some((project, state_home()?))
}

fn state_home() -> Option<PathBuf> {
    let state = match env::var("MORU_STATE_HOME") {
        Ok(value) if !Renderer::strip(&value).is_empty() => PathBuf::from(Renderer::strip(&value)),
        Err(env::VarError::NotUnicode(_)) => return None,
        _ => PathBuf::from(env::var_os("HOME")?).join(".moru"),
    };
    Some(state)
}

fn close(launcher: &OsString, args: &[OsString]) -> Option<(i32, String)> {
    let words = args
        .iter()
        .map(|s| s.to_str())
        .collect::<Option<Vec<_>>>()?;
    let (project, words) = match words.as_slice() {
        ["--project", path, rest @ ..] => (PathBuf::from(path), rest),
        rest => (env::current_dir().ok()?, rest),
    };
    let (work, state) = match words {
        ["close", work] => (*work, "done"),
        ["close", work, "--state", state @ ("done" | "cancelled")] => (*work, *state),
        _ => return None,
    };
    if work.len() != 32
        || !work
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    {
        return None;
    }
    // Preserve Python's user-store protection for test process trees.
    if env::var("MORU_STATE_HOME")
        .ok()
        .is_none_or(|s| Renderer::strip(&s).is_empty())
        && env::var("MORU_UNDER_UNITTEST")
            .map(|s| !Renderer::strip(&s).is_empty())
            .unwrap_or_else(|error| matches!(error, env::VarError::NotUnicode(_)))
    {
        return None;
    }
    let (project, home) = context(launcher, project)?;
    let repo = CardRepository::key(&project)?;
    let stamp = StatusSnapshot::capture_time()?;
    let store = CardTransaction::open(&home.join("work-cards/cards.sqlite3"))?;
    Some(match store.settle(&repo, work, state, &stamp) {
        Ok(true) => (
            0,
            format!("{{\"state\": \"{state}\", \"work_id\": \"{work}\"}}\n"),
        ),
        Ok(false) => (
            2,
            "work cards: no active card with that work id in this repository\n".into(),
        ),
        Err(error) => (
            2,
            format!("work cards: {}\n", CardTransaction::message(error)),
        ),
    })
}

fn render(cards: &[BTreeMap<String, Value>]) -> Option<String> {
    let mut rows = Vec::new();
    for card in cards {
        let mut fields = Vec::new();
        for (name, value) in card {
            fields.push(format!(
                "{}: {}",
                serde_json::to_string(name).ok()?,
                serde_json::to_string(value).ok()?
            ));
        }
        rows.push(format!("{{{}}}", fields.join(", ")));
    }
    Some(format!("[{}]\n", rows.join(", ")))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn list_selection_keeps_the_last_project_and_only_list_options() {
        let parse = |words: &[&str]| {
            let args: Vec<_> = words.iter().copied().map(OsString::from).collect();
            list_selection(&args)
        };
        for (args, expected, all) in [
            (vec!["--project=경로 = 한글", "list"], "경로 = 한글", false),
            (
                vec!["--project", "a", "--project=b", "list", "--all"],
                "b",
                true,
            ),
            (vec!["--project=a", "--project", "", "list"], ".", false),
            (vec!["--project=", "list", "--all", "--all"], ".", true),
            (vec!["--project=--flag", "list"], "--flag", false),
            (vec!["--project", "-", "list"], "-", false),
        ] {
            assert_eq!(parse(&args), Some((PathBuf::from(expected), all)));
        }
        for args in [
            vec!["--project", "--flag", "list"],
            vec!["--project", "--project=b", "list"],
            vec!["--project", "list"],
            vec!["--all", "list"],
            vec!["list", "--all=false"],
            vec!["list", "--project=a"],
            vec!["--project=a", "resume"],
            vec!["--project=a", "close", "work"],
        ] {
            assert_eq!(parse(&args), None, "{args:?}");
        }
    }

    #[test]
    fn output_keeps_python_spacing_unicode_and_nulls() {
        let mut row = BTreeMap::new();
        row.insert("summary".into(), serde_json::json!("한글😀\n"));
        row.insert("command".into(), Value::Null);
        assert_eq!(
            render(&[row]).unwrap(),
            "[{\"command\": null, \"summary\": \"한글😀\\n\"}]\n"
        );
    }
}
