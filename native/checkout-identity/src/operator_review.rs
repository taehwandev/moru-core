//! owner: operator decision CLI; allowed imports: source guard, JSON, argparse and atomic files;
//! forbidden imports: request creation and policy inference;
//! callers/tests: launcher and test_native_operator_review; verification: parity and flock contention.
use crate::{
    argparse_help::ArgparseHelp,
    atomic_sibling::AtomicSibling,
    pretool_guard::CallbackGuard,
    python_json::{Object, PythonJson, Value},
    statusline::Renderer,
};
use std::{
    env,
    ffi::{CString, OsString},
    fs::{self, File, OpenOptions},
    os::unix::{fs::OpenOptionsExt, io::AsRawFd},
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

const INVALID: &str = "invalid operator request id";
const REFUSED: &str = "operator request is missing, expired, foreign or already settled";
const STORAGE: &str = "cannot update operator review state";
const PROG: &str = "codex_operator_review.py";
type Outcome<T> = Result<T, &'static str>;

struct Answer<'a> {
    id: &'a str,
    decision: &'a str,
    session: String,
    directory: PathBuf,
    width: usize,
}

// Python owns expanduser (including named accounts) and undecodable overrides.
// Never substitute a different authority store for an unsupported path.
fn state_directory(state: Option<OsString>, home: Option<OsString>) -> Option<PathBuf> {
    let state = state.unwrap_or_default();
    let root = match Renderer::strip(state.to_str()?) {
        "" => PathBuf::from(home?).join(".moru"),
        path => PathBuf::from(path),
    };
    root.is_absolute()
        .then(|| root.join("codex-operator-review"))
}

#[test]
fn operator_review_state_selection() {
    use std::os::unix::ffi::OsStringExt;
    let home = Some(OsString::from("/fixture"));
    for path in ["~", " ~/x ", "~user/x", "relative"] {
        assert_eq!(state_directory(Some(path.into()), home.clone()), None);
    }
    let bytes = OsString::from_vec(b"/fixture/\xff".to_vec());
    assert_eq!(state_directory(Some(bytes), home.clone()), None);
    for path in ["", "relative"] {
        assert_eq!(state_directory(None, Some(path.into())), None);
    }
    assert_eq!(
        state_directory(Some("  ".into()), home),
        Some("/fixture/.moru/codex-operator-review".into())
    );
}

fn arguments(args: &[OsString]) -> Option<Answer<'_>> {
    let [first, a, second, b] = args else {
        return None;
    };
    let (id, decision) = match (first.to_str()?, second.to_str()?) {
        ("--request-id", "--decision") => (a.to_str()?, b.to_str()?),
        ("--decision", "--request-id") => (b.to_str()?, a.to_str()?),
        _ => return None,
    };
    if id.starts_with('-') || !matches!(decision, "approve" | "always" | "reject" | "revoke") {
        return None;
    }
    let session = env::var_os("CODEX_THREAD_ID")
        .unwrap_or_default()
        .into_string()
        .ok()?;
    let directory = state_directory(env::var_os("MORU_STATE_HOME"), env::var_os("HOME"))?;
    let columns = env::var("COLUMNS").map_or(Some(80), |n| n.parse::<usize>().ok())?;
    if !(72..=512).contains(&columns) || env::var_os("FORCE_COLOR").is_some() {
        return None;
    }
    Some(Answer {
        id,
        decision,
        session,
        directory,
        width: columns - 2,
    })
}

pub(crate) fn dispatch(launcher: &OsString, args: &[OsString]) {
    if !args.first().is_some_and(|arg| arg == "operator-review") {
        return;
    }
    let Some(answer) = arguments(&args[1..])
        .filter(|_| CallbackGuard::root(launcher, "operator-review").is_some())
    else {
        crate::exec_python(launcher, args);
    };
    // Even acquiring the first lock may create state. No replay beyond this point.
    crate::finish(match resolve(&answer) {
        Ok(()) => {
            println!("Operator answer recorded for the exact Codex scope.");
            0
        }
        Err(message) => {
            let usage = ArgparseHelp::usage(
                PROG,
                &[
                    "[-h]",
                    "--request-id",
                    "REQUEST_ID",
                    "--decision",
                    "{approve,always,reject,revoke}",
                ],
                answer.width,
            );
            eprint!("{usage}{PROG}: error: {message}\n");
            2
        }
    })
}

fn checked_id(id: &str) -> Outcome<&str> {
    (id.len() == 64 && id.bytes().all(|c| matches!(c,b'a'..=b'f'|b'0'..=b'9')))
        .then_some(id)
        .ok_or(INVALID)
}

fn lock(path: &Path) -> Outcome<File> {
    let parent = path.parent().ok_or(STORAGE)?;
    fs::create_dir_all(parent).map_err(|_| STORAGE)?;
    // A symlink would change Python's resolved lock target. Fail closed.
    if path.is_symlink() {
        return Err(STORAGE);
    }
    let name = path.file_name().and_then(|n| n.to_str()).ok_or(STORAGE)?;
    let file = OpenOptions::new()
        .create(true)
        .read(true)
        .append(true)
        .custom_flags(libc::O_NOFOLLOW)
        .open(parent.join(format!(".{name}.lock")))
        .map_err(|_| STORAGE)?;
    loop {
        if unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX) } == 0 {
            return Ok(file);
        }
        if std::io::Error::last_os_error().kind() != std::io::ErrorKind::Interrupted {
            return Err(STORAGE);
        }
    }
}

fn write(path: &Path, text: &str) -> Outcome<()> {
    let dir = File::open(path.parent().ok_or(STORAGE)?).map_err(|_| STORAGE)?;
    let name = path.file_name().and_then(|n| n.to_str()).ok_or(STORAGE)?;
    let tmp = CString::new(format!("{name}.{}.tmp", std::process::id())).map_err(|_| STORAGE)?;
    let target = CString::new(name).map_err(|_| STORAGE)?;
    AtomicSibling::InheritUmask
        .replace(&dir, &tmp, &target, text.as_bytes())
        .map_err(|_| STORAGE)
}

fn resolve(answer: &Answer) -> Outcome<()> {
    if answer.session.is_empty() {
        return Err("explicit decision and current Codex session required");
    }
    let path = answer
        .directory
        .join(format!("{}.json", checked_id(answer.id)?));
    let _record_lock = lock(&path)?;
    let raw = fs::read_to_string(&path).unwrap_or_default();
    let mut record = match PythonJson::parse(&raw) {
        Some(Value::Object(obj)) => obj,
        _ => Object::new(),
    };
    let revoke = answer.decision == "revoke";
    let field = |key| record.get(key).and_then(Value::as_str).unwrap_or("");
    let code = field("code");
    // Revocation withdraws standing authority across sessions, even after expiry.
    if !revoke {
        let Some(Value::Number(expiry)) = record.get("expires_at") else {
            return Err(REFUSED);
        };
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_err(|_| REFUSED)?
            .as_secs_f64();
        if field("session_id") != answer.session
            || field("status") != "pending"
            || !matches!(
                code,
                "ticketed_product_branch"
                    | "unreadable_command_effect"
                    | "paused_run_refused"
                    | "hq_new_project_confirmation"
            )
            || !expiry
                .as_float()
                .is_some_and(|end| end.is_finite() && now < end)
        {
            return Err(REFUSED);
        }
    }
    let standing = if revoke || answer.decision == "always" {
        let id = checked_id(field("approval_id"))?;
        let target = answer.directory.join("standing").join(format!("{id}.json"));
        Some((
            target,
            format!(r#"{{"approval_id": "{id}", "code": "{code}", "status": "always"}}"#),
        ))
    } else {
        None
    };
    let status = match answer.decision {
        "approve" => "approved",
        "reject" => "rejected",
        "always" => "always",
        "revoke" => "revoked",
        _ => return Err(REFUSED),
    };
    record.insert("status".into(), Value::String(status.into()));
    let text = PythonJson::render(&Value::Object(record), false, true).ok_or(REFUSED)?;
    if let Some((target, approval)) = standing {
        let _standing_lock = lock(&target)?;
        if revoke {
            if !target.is_file() {
                return Err("standing approval is missing or already revoked");
            }
            fs::remove_file(target).map_err(|_| STORAGE)?;
        } else {
            write(&target, &approval)?;
        }
    }
    write(&path, &text)
}
