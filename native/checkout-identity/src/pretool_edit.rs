//! owner: isolated Edit/Write deferral; allowed imports: local guards, std, serde;
//! forbidden imports: subprocesses or writes; callers/tests: PretoolProcess, test_native_pretool_edits;
//! verification: generated launcher parity and failing Python on PATH.
#[path = "pretool_edit_run.rs"]
mod run;
use crate::statusline::Renderer;
use crate::{callback_state::LocalState as State, pretool_guard::CallbackGuard};
use serde::Deserialize;
use serde_json::Value;
use std::path::{Path, PathBuf};
use std::{env, ffi::OsStr, fs, io::ErrorKind, os::unix::fs::MetadataExt};

const OVERRIDES: &str = "MORU_CLAUDE_GATE MORU_CODEX_GATE MORU_WORKER_ MORU_SUB_RUN MORU_SCOPE_ \
    MORU_OWNED_ MORU_FORBIDDEN_ MORU_PARENT_ MORU_ALLOW_MAIN_ MORU_REQUIRE_LINKED_ \
    GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR";

pub(super) fn quiet(launcher: &OsStr, alias: &OsStr, payload: &Value) -> Option<()> {
    let runtime = alias.to_str()?.strip_suffix("-pretool-gate")?;
    let root = Path::new(payload.get("cwd")?.as_str()?);
    let session = payload.get("session_id")?.as_str()?;
    let event = payload.get("hook_event_name");
    if root.canonicalize().ok()?.as_os_str() != root.as_os_str()
        || session.len() > 128
        || !identifier(session)
        || payload.get("agent_id").is_some()
        || event.is_some_and(|v| v != "PreToolUse")
        || env::var_os("MORU_PRETOOL_RUNTIME").is_some_and(|v| v != runtime)
        || env::vars_os().any(|(key, _)| {
            let key = key.to_string_lossy();
            OVERRIDES.split_whitespace().any(|k| key.starts_with(k))
        })
    {
        return None;
    }
    let target = target_path(root, payload)?;
    // Reject unsupported checkouts before hashing sources. Recheck under lock.
    isolated(root)?;
    CallbackGuard::root(launcher, "pretool-edit")?;
    let state = root.join(".moru");
    State::safe_path(root, &state)?;
    let _project = State::lock(&state.join(".state.lock.lock"))?;
    let _registry = State::lock(&state.join(".run-registry.json.lock"))?;
    if env::var_os("MORU_SESSION_ID").is_some() {
        for dir in root.ancestors().take(12) {
            absent(&dir.join(".moru/hq/owner.json"))?;
        }
    }
    let global = match env::var_os("MORU_STATE_HOME") {
        Some(value) if Renderer::strip(value.to_str()?) == value.to_str()? => PathBuf::from(value),
        Some(_) => return None,
        None => PathBuf::from(env::var_os("HOME")?).join(".moru"),
    };
    let staged = global.join("skill-learning/staged");
    State::safe_path(Path::new("/"), &staged)?;
    State::empty(&staged)?;
    run::admitted(root, runtime, session, payload)?;
    isolated(root)?;
    ordinary(root, &target, payload["tool_name"] == "Write")?;
    State::empty(&state.join("claims"))
}

fn identifier(text: &str) -> bool {
    !text.is_empty()
        && text
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
}

fn target_path(root: &Path, payload: &Value) -> Option<PathBuf> {
    let input = payload.get("tool_input")?.as_object()?;
    match payload.get("tool_name")?.as_str()? {
        "Write" if input.len() == 2 => {
            input.get("content")?.as_str()?;
        }
        "Edit" => {
            input.get("old_string")?.as_str()?;
            input.get("new_string")?.as_str()?;
            if input.len() != 3 + usize::from(input.contains_key("replace_all"))
                || input.get("replace_all").is_some_and(|v| !v.is_boolean())
            {
                return None;
            }
        }
        _ => return None,
    }
    let target = root.join(input.get("file_path")?.as_str()?);
    let relative = target.strip_prefix(root).ok()?;
    let name = relative.to_str()?.to_ascii_lowercase();
    let extensions = [
        "rs", "py", "md", "txt", "ts", "tsx", "js", "jsx", "kt", "swift", "go",
    ];
    let sensitive = "secret credential token password private key template env sample example id_";
    if !extensions.contains(&relative.extension()?.to_str()?)
        || !name.split(['/', '.']).all(identifier)
        || sensitive.split_whitespace().any(|term| name.contains(term))
    {
        return None;
    }
    Some(target)
}

fn absent(path: &Path) -> Option<()> {
    fs::symlink_metadata(path)
        .is_err_and(|e| e.kind() == ErrorKind::NotFound)
        .then_some(())
}

fn ordinary(root: &Path, path: &Path, write: bool) -> Option<()> {
    State::safe_path(root, path)?;
    let parent = path.parent()?;
    if !parent.is_dir() || parent.canonicalize().ok()?.as_os_str() != parent.as_os_str() {
        return None;
    }
    for nested in parent.ancestors().take_while(|dir| *dir != root) {
        absent(&nested.join(".git"))?;
        absent(&nested.join(".moru"))?;
    }
    match fs::symlink_metadata(path) {
        Ok(meta) if meta.is_file() && meta.nlink() == 1 => Some(()),
        Err(e) if write && e.kind() == ErrorKind::NotFound => Some(()),
        _ => None,
    }
}

// Only the closed, simple policy that reaches _isolated_no_workflow_verdict.
// Entry-required policies can owe a checkpoint, activity record or file budget.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Policy {
    schema_version: u8,
    require_linked_worktree: bool,
    protected_branches: Vec<String>,
    #[serde(default)]
    require_workflow_entry: bool,
}

fn isolated(root: &Path) -> Option<()> {
    let policy = root.join(".agents/shared/worktree-policy.json");
    State::safe_path(root, &policy)?;
    let policy: Policy = serde_json::from_str(&State::read(&policy, 16384)?).ok()?;
    if policy.schema_version != 1
        || policy.require_workflow_entry
        || policy.protected_branches.is_empty()
    {
        return None;
    }
    let marker = root.join(".git");
    let (git, common) = match fs::symlink_metadata(&marker).ok()? {
        meta if meta.is_dir() && !policy.require_linked_worktree => {
            absent(&marker.join("commondir"))?;
            (marker.clone(), marker)
        }
        meta if meta.is_file() => {
            let text = State::read(&marker, 4096)?;
            let path = PathBuf::from(text.trim_end().strip_prefix("gitdir: ")?);
            if !path.is_absolute()
                || path.canonicalize().ok()?.as_os_str() != path.as_os_str()
                || path.parent()?.file_name()? != "worktrees"
                || State::read(&path.join("gitdir"), 4096)?.trim_end() != marker.to_str()?
                || State::read(&path.join("commondir"), 64)?.trim_end() != "../.."
            {
                return None;
            }
            let common = path.parent()?.parent()?.to_owned();
            (path, common)
        }
        _ => return None,
    };
    if !fs::symlink_metadata(common.join("objects")).ok()?.is_dir() {
        return None;
    }
    let head = State::read(&git.join("HEAD"), 1024)?;
    let branch = head.trim_end().strip_prefix("ref: refs/heads/")?;
    (!matches!(branch, "" | "main" | "master" | "develop")
        && branch.split('/').all(identifier)
        && policy
            .protected_branches
            .iter()
            .all(|b| !b.is_empty() && b.is_ascii() && !b.bytes().any(|c| c <= 32) && b != branch))
    .then_some(())
}
