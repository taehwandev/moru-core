//! Owner: read-only mailbox status CLI and exact text/JSON output.
//! Allowed: std and existing source, filesystem, repository and status readers.
//! Forbidden: send/receive, packet interpretation, state writes and authority.
//! Callers/tests: launcher_main; native mailbox-status and transported smoke.
use crate::{
    cards_identity::CardRepository, discovery_fs::DiscoveryFs as Fs, mailbox_state::Mailboxes,
    mailbox_status_state::MailboxStatusState as Status, pretool_guard::CallbackGuard,
    runtime_identity::RuntimeIdentity, statusline::Renderer,
};
use std::{env, ffi::OsString, io::Write, path::PathBuf};

pub(crate) struct MailboxStatusProcess;

impl MailboxStatusProcess {
    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        let Some(text) = snapshot(launcher, &args[1..]) else {
            crate::exec_python(launcher, args);
        };
        match std::io::stdout().write_all(text.as_bytes()) {
            Ok(()) => 0,
            Err(_) => 1,
        }
    }
}

#[derive(Debug, PartialEq)]
enum View {
    Text,
    Json,
    PendingResults,
}

fn status_options(args: &[OsString]) -> Option<(Option<PathBuf>, &str, View)> {
    let mut words = args.iter().map(|v| v.to_str());
    if words.next()?? != "status" {
        return None;
    }
    let (mut project, mut runtime, mut json) = (None, None, false);
    let mut targeted = false;
    while let Some(word) = words.next() {
        match word? {
            "--project" if project.is_none() => {
                let path = words.next()??;
                // Let argparse decide ambiguous option-looking values. Inline paths are explicit.
                if path.is_empty() || path.starts_with('-') {
                    return None;
                }
                project = Some(PathBuf::from(path));
            }
            "--runtime" if runtime.is_none() => runtime = Some(words.next()??),
            "--json" if !json => json = true,
            arg if !targeted
                && (arg == "--to-moru-session" || arg.starts_with("--to-moru-session=")) =>
            {
                let id = match arg.strip_prefix("--to-moru-session=") {
                    Some(id) => id,
                    None => words.next()??,
                };
                if id.is_empty()
                    || id.len() > 128
                    || id.starts_with('-')
                    || !id
                        .bytes()
                        .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-' | b'.'))
                {
                    return None;
                }
                targeted = true;
            }
            arg if project.is_none() && arg.starts_with("--project=") => {
                let path = arg.strip_prefix("--project=")?;
                if path.is_empty() {
                    return None;
                }
                project = Some(PathBuf::from(path));
            }
            arg if runtime.is_none() && arg.starts_with("--runtime=") => {
                runtime = Some(arg.strip_prefix("--runtime=")?);
            }
            _ => return None,
        }
    }
    // Only an explicitly bound tool and its own ID can avoid Python's ancestry lookup.
    let selected = match runtime {
        Some(value) => value,
        None => RuntimeIdentity::explicit_bound()?.0,
    };
    let runtime = match selected {
        "agy" | "antigravity" => "antigravity",
        value @ ("claude" | "codex" | "grok") => value,
        _ => return None,
    };
    let view = if targeted {
        View::PendingResults
    } else if json {
        View::Json
    } else {
        View::Text
    };
    Some((project, runtime, view))
}

fn snapshot(launcher: &OsString, args: &[OsString]) -> Option<String> {
    let (project, runtime, view) = status_options(args)?;
    CallbackGuard::root(launcher, "git")?;
    let cwd = env::current_dir().ok()?;
    let project = match project {
        Some(path) => Fs::resolve(&Fs::expand(&path)?)?,
        None => {
            let cwd = Fs::resolve(&cwd)?;
            cwd.ancestors()
                .find(|path| path.join(".git").exists())?
                .to_owned()
        }
    };
    if !project.is_dir() {
        return None;
    }
    if view == View::PendingResults {
        Mailboxes::quiet_result_status(&project, runtime)?;
        return Some("[]\n".to_owned());
    }
    let home = PathBuf::from(env::var_os("HOME")?);
    let raw = match env::var("MORU_STATE_HOME") {
        Ok(value) if !Renderer::strip(&value).is_empty() => PathBuf::from(Renderer::strip(&value)),
        Err(env::VarError::NotUnicode(_)) => return None,
        _ => home.join(".moru"),
    };
    let expanded = Fs::expand(&raw)?;
    let absolute = if expanded.is_absolute() {
        expanded
    } else {
        cwd.join(expanded)
    };
    let state = Fs::resolve(absolute.parent()?)?.join(absolute.file_name()?);
    let (local_pending, local_expired, local_acked, local_rejected) =
        Status::legacy(&project, runtime)?;
    let repository = CardRepository::mailbox_key(&project)?;
    let (pending, expired, reference_acked, rejected) =
        Status::reference(&state, &repository, runtime)?;
    let pending = local_pending + pending;
    let expired = local_expired + expired;
    let acked = local_acked + reference_acked;
    let rejected = local_rejected + rejected;
    Some(if view == View::Json {
        format!("{{\"acked\": {acked}, \"expired\": {expired}, \"pending\": {pending}, \"rejected\": {rejected}, \"runtime\": \"{runtime}\"}}\n")
    } else {
        format!(
            "{runtime}: pending={pending} expired={expired} acked={acked} rejected={rejected}\n"
        )
    })
}

#[test]
fn explicit_status_options_preserve_runtime_and_project_boundaries() {
    let args = ["status", "--runtime=grok", "--project=a=b 한글", "--json"].map(OsString::from);
    assert_eq!(
        status_options(&args),
        Some((Some(PathBuf::from("a=b 한글")), "grok", View::Json))
    );
    for arg in ["--runtime=GROK", "--runtime=unknown", "--runtime="] {
        assert!(status_options(&["status", arg].map(OsString::from)).is_none());
    }
    for arg in [
        "--runtime=codex",
        "--project=elsewhere",
        "--to-moru-session=",
    ] {
        let mut invalid = args.to_vec();
        invalid.push(OsString::from(arg));
        assert!(status_options(&invalid).is_none());
    }
    assert!(status_options(&["receive", "--runtime=grok"].map(OsString::from)).is_none());
    let ambiguous = ["status", "--runtime=codex", "--project", "--json"].map(OsString::from);
    assert!(status_options(&ambiguous).is_none());
    let inline = ["status", "--runtime=codex", "--project=--json"].map(OsString::from);
    assert_eq!(
        status_options(&inline),
        Some((Some(PathBuf::from("--json")), "codex", View::Text))
    );
    let mut targeted = args.to_vec();
    targeted.push("--to-moru-session=terminal.A-1".into());
    assert_eq!(status_options(&targeted).unwrap().2, View::PendingResults);
    targeted.push("--to-moru-session=other".into());
    assert!(status_options(&targeted).is_none());
}
