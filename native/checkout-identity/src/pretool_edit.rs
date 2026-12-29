//! owner: isolated edits and Codex patches; allowed imports: local guards, std, serde;
//! forbidden imports: subprocesses; callers/tests: PretoolProcess, test_native_pretool_edits;
//! verification: generated launcher parity and failing Python on PATH.
#[path = "pretool_active_bash.rs"]
pub(super) mod active_bash;
#[path = "pretool_edit_adopted.rs"]
mod adopted;
#[path = "pretool_edit_delivery.rs"]
pub(super) mod delivery;
#[path = "pretool_edit_open.rs"]
mod opening;
#[path = "pretool_edit_patch.rs"]
mod patch;
#[path = "pretool_edit_records.rs"]
mod records;
#[path = "pretool_edit_run.rs"]
mod run;
use crate::pretool_firewall::Firewall;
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
    let tool = payload.get("tool_name")?.as_str()?;
    let patch = matches!(tool, "apply_patch" | "ApplyPatch");
    let subrun = env::var_os("MORU_SUB_RUN_EVIDENCE").is_some();
    let worker = subrun && !patch && runtime == "claude";
    let firewall = Firewall::enabled();
    if root.canonicalize().ok()?.as_os_str() != root.as_os_str()
        || session.len() > 128
        || !identifier(session)
        || payload.get("agent_id").is_some()
        || event.is_some_and(|v| v != "PreToolUse")
        || env::var_os("MORU_PRETOOL_RUNTIME").is_some_and(|v| v != runtime)
        || env::vars_os().any(|(key, _)| {
            let key = key.to_string_lossy();
            let scoped = firewall
                && matches!(
                    key.as_ref(),
                    "MORU_SCOPE_FIREWALL" | "MORU_OWNED_SCOPE" | "MORU_FORBIDDEN_SCOPE"
                );
            let binding = (worker || (subrun && patch && runtime == "codex"))
                && matches!(
                    key.as_ref(),
                    "MORU_SUB_RUN_EVIDENCE" | "MORU_SUB_RUN_SESSION_ID"
                );
            !binding && !scoped && OVERRIDES.split_whitespace().any(|k| key.starts_with(k))
        })
    {
        return None;
    }
    let (names, added) = if patch {
        let parsed = patch::Targets::parse(payload)?;
        (parsed.names, parsed.added)
    } else {
        (vec![edit_name(payload)?], Vec::new())
    };
    // Reject unsupported checkouts before hashing sources. Recheck under lock.
    let required = checkout(root, subrun)?;
    let open = required && runtime == "claude" && !patch && !firewall;
    if worker && !open {
        return None;
    }
    let targets = names
        .into_iter()
        .map(|name| target_path(root, name, open, patch))
        .collect::<Option<Vec<_>>>()?;
    if open {
        return opening::admit(launcher, root, session, payload, targets.first()?);
    }
    if (required && runtime != "codex") || (patch && !required) {
        return None;
    }
    CallbackGuard::root(launcher, "pretool-edit")?;
    let state = root.join(".moru");
    // state_lock resolves the logical path before deriving the lock name.
    State::safe_path(root, &state.join(".state.lock"))?;
    let _project = lock(&state.join(".state.lock.lock"))?;
    let _registry = lock(&state.join(".run-registry.json.lock"))?;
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
    let admission = run::Admission::edit(root, runtime, session, patch)?;
    let dir = &admission.directory;
    if checkout(root, subrun)? != required {
        return None;
    }
    let mut count = false;
    for (index, path) in targets.iter().enumerate() {
        let add = added.contains(&index);
        let missing = ordinary(root, path, add || tool == "Write")?;
        if add && !missing {
            return None;
        }
        count |= missing && tool == "Write";
    }
    let core = core_profile(root)?;
    let writes = if required {
        // Only Write consumes Python's new-file budget.
        records::Record::activity(root, &global, session, targets.first()?, count && !core)?
    } else {
        Vec::new()
    };
    State::empty(&state.join("claims"))?;
    // Only prove allows. Python must run the earlier guards and record any denial.
    if firewall {
        let bound = env::var("MORU_PROJECT_ROOT").ok()?;
        if patch
            || Renderer::strip(&bound) != root.to_str()?
            || Firewall::file_denial(root, edit_name(payload)?, true)?.is_some()
        {
            return None;
        }
    }
    // Last compatibility decision. Never replay after committing any record.
    let claim;
    if subrun || (patch && cfg!(target_os = "macos")) {
        claim = adopted::Claim::hold(root, &admission, session, &targets, &added)?;
        claim.deliver(dir, payload, core)?;
    } else {
        delivery::settled(dir, payload, core)?;
    }
    for write in writes {
        write.apply();
    }
    Some(())
}

fn identifier(text: &str) -> bool {
    !text.is_empty()
        && text
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
}

fn edit_name(payload: &Value) -> Option<&str> {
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
    input.get("file_path")?.as_str()
}

fn target_path(root: &Path, name: &str, opening: bool, patch: bool) -> Option<PathBuf> {
    let target = root.join(name);
    let relative = target.strip_prefix(root).ok()?;
    let name = relative.to_str()?.to_ascii_lowercase();
    let extensions = [
        "rs", "py", "md", "txt", "ts", "tsx", "js", "jsx", "kt", "swift", "go",
    ];
    let sensitive = "secret credential token password private key template env sample example id_";
    let ext = relative.extension()?.to_str()?;
    if target.components().collect::<PathBuf>().as_os_str() != target.as_os_str()
        || !(extensions.contains(&ext)
            || (opening || patch) && matches!(ext, "cs" | "shader")
            || opening && ext == "mjs"
            || patch && (ext == "rb" || name.ends_with(".shader.meta")))
        || !name.rsplit('/').enumerate().all(|(index, part)| {
            if opening && index == 0 && ext == "swift" {
                if let Some((base, category)) = part
                    .strip_suffix(".swift")
                    .and_then(|stem| stem.split_once('+'))
                {
                    return identifier(base) && identifier(category);
                }
            }
            let plain = if opening && !matches!(part, ".git" | ".moru") {
                part.strip_prefix('.').unwrap_or(part)
            } else {
                part
            };
            plain.split('.').all(identifier)
        })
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

fn ordinary(root: &Path, path: &Path, write: bool) -> Option<bool> {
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
        Ok(meta) if meta.is_file() && meta.nlink() == 1 => Some(false),
        Err(e) if write && e.kind() == ErrorKind::NotFound => Some(true),
        _ => None,
    }
}

// Ticketed branches and any extensions to the policy remain Python-owned.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Policy {
    schema_version: u8,
    require_linked_worktree: bool,
    protected_branches: Vec<String>,
    #[serde(default)]
    require_workflow_entry: bool,
}

fn isolated(root: &Path) -> Option<bool> {
    checkout(root, false)
}

fn checkout(root: &Path, worker: bool) -> Option<bool> {
    let policy = root.join(".agents/shared/worktree-policy.json");
    State::safe_path(root, &policy)?;
    // No declaration earns no entry waiver. A linked worker on a topic
    // branch satisfies even the routing default. Never infer this on main.
    if worker && absent(&policy).is_some() {
        return check_branch(
            root,
            Policy {
                schema_version: 1,
                require_linked_worktree: true,
                protected_branches: vec!["develop".into(), "main".into()],
                require_workflow_entry: true,
            },
        );
    }
    // Serde also accepts positional structs. Python treats arrays as an
    // invalid declaration and falls back to protected checkout defaults.
    let text = State::read(&policy, 16384)?;
    text.trim_start().strip_prefix('{')?;
    let policy: Policy = serde_json::from_str(&text).ok()?;
    if policy.schema_version != 1 || policy.protected_branches.is_empty() {
        return None;
    }
    check_branch(root, policy)
}

fn check_branch(root: &Path, policy: Policy) -> Option<bool> {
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
    if policy.require_workflow_entry {
        governed(root, &git, &common)?;
    }
    let head = State::read(&git.join("HEAD"), 1024)?;
    let branch = head.trim_end().strip_prefix("ref: refs/heads/")?;
    (!matches!(branch, "" | "main" | "master" | "develop")
        && branch.split('/').all(identifier)
        && policy
            .protected_branches
            .iter()
            .all(|b| !b.is_empty() && b.is_ascii() && !b.bytes().any(|c| c <= 32) && b != branch))
    .then_some(policy.require_workflow_entry)
}

// Python discards disposable checkouts in temp anchored to a real repository.
fn governed(root: &Path, git: &Path, common: &Path) -> Option<()> {
    let fixed = "/tmp /private/tmp /var/folders /private/var/folders /var/tmp /usr/tmp";
    let selected = ["TMPDIR", "TEMP", "TMP"]
        .into_iter()
        .filter_map(env::var_os);
    for base in fixed
        .split_whitespace()
        .map(PathBuf::from)
        .chain(selected.map(PathBuf::from))
    {
        let Ok(base) = base.canonicalize() else {
            continue;
        };
        if root.starts_with(&base)
            && (!common.starts_with(&base)
                || (git == common && State::read(&git.join("config"), 65536)?.contains("url")))
        {
            return None;
        }
    }
    Some(())
}

fn core_profile(root: &Path) -> Option<bool> {
    if let Some(value) = env::var_os("MORU_WORKFLOW_PROFILE") {
        return match value.to_str()? {
            "core" => Some(true),
            "standard" => Some(false),
            _ => None,
        };
    }
    let file = root.join("AGENTS.md");
    if absent(&file).is_some() {
        return Some(false);
    }
    let text = State::read(&file, 65536)?;
    let Some((_, body)) = text.split_once("<!-- BEGIN MANAGED MORU CORE ROUTING -->") else {
        return Some(false);
    };
    let (block, _) = body.split_once("<!-- END MANAGED MORU CORE ROUTING -->")?;
    match block.trim_start().lines().next() {
        Some("<!-- moru-profile: core -->") => Some(true),
        Some("<!-- moru-profile: standard -->") => Some(false),
        _ => (!block.contains("<!--")).then_some(false),
    }
}

fn lock(path: &Path) -> Option<fs::File> {
    use std::os::{fd::AsRawFd, unix::fs::OpenOptionsExt};
    // Require Python's append access, without creating a missing lock on replay.
    let file = fs::OpenOptions::new()
        .read(true)
        .append(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
        .ok()?;
    let meta = file.metadata().ok()?;
    if !meta.is_file() || meta.nlink() != 1 || meta.permissions().readonly() {
        return None;
    }
    (unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } == 0).then_some(file)
}
