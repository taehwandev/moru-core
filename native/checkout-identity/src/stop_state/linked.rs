//! owner: linked task registration and integration branch judgment; allowed imports: Checkouts, read_process, std, JSON;
//! forbidden imports: Git mutation, credentials, provider clients; callers/tests: HQ preflight and test_native_hq_checkout;
//! verification: direct Git parity in disposable repositories.
use super::Checkouts;
use crate::read_process::capture_raw;
use serde_json::{json, Value};
use std::{env, fs, path::Path, process::Command, time::Duration};

fn git(root: &Path, args: &[&str]) -> Option<String> {
    let mut command = Command::new("git");
    command.env_remove("GIT_PAGER").args(["--no-replace-objects", "-C"]).arg(root).args(args);
    let (out, _, success) = capture_raw(&mut command, Duration::from_secs(5)).ok()??;
    success.then_some(())?;
    let mut s = String::from_utf8(out).ok()?;
    if s.ends_with('\n') {
        s.pop();
    }
    Some(s)
}

fn registered_task(root: &Path, work: &Path) -> Option<(String, String)> {
    let common = root.join(".git");
    // These commands never edit, prompt, contact a remote or update the index.
    if env::vars_os().any(|(key, _)| {
        key.as_encoded_bytes().starts_with(b"GIT_")
            && !matches!(
                key.to_str(),
                Some("GIT_EDITOR" | "GIT_SEQUENCE_EDITOR" | "GIT_PAGER" | "GIT_TERMINAL_PROMPT" | "GIT_OPTIONAL_LOCKS" | "GIT_ASKPASS")
            )
    })
        || root == work
        || root.starts_with(work)
        || !work.is_dir()
        || !fs::symlink_metadata(work.join(".git")).ok()?.is_file()
        || !common.is_dir()
        || [root, work, &common].iter().any(|p| p.canonicalize().ok().as_deref().map(Path::as_os_str) != Some(p.as_os_str()))
        || git(root, &["rev-parse", "--git-common-dir", "--is-bare-repository"])?.lines().last()? != "false"
    {
        return None;
    }
    let path = work.to_str()?;
    if path.contains('\n') {
        return None;
    }
    let listing = git(root, &["worktree", "list", "--porcelain", "-z"])?;
    let mut blocks = listing.split("\0\0");
    if !blocks.next()?.starts_with(&format!("worktree {}\0", root.display())) {
        return None;
    }
    let prefix = format!("worktree {path}\0");
    let mut matches = blocks.filter(|b| b.starts_with(&prefix));
    let fields = matches.next()?.split('\0');
    if matches.next().is_some() || fields.clone().any(|s| s.starts_with("locked") || s.starts_with("prunable")) {
        return None;
    }
    let one = |prefix: &str| {
        let mut values = fields.clone().filter_map(|s| s.strip_prefix(prefix));
        let first = values.next()?;
        values.next().is_none().then_some(first.to_owned())
    };
    let branch = one("branch refs/heads/")?;
    let head = one("HEAD ")?;
    let reference = format!("refs/heads/{branch}");
    if branch.is_empty()
        || work.starts_with(&common)
        || (work.starts_with(root) && !git(root, &["--literal-pathspecs", "ls-files", "-z", "--", path])?.is_empty())
        || listing.split("\0\0").filter(|b| b.split('\0').any(|s| s == format!("branch {reference}"))).count() != 1
    {
        return None;
    }
    let admin = git(work, &["rev-parse", "--absolute-git-dir"])?;
    let admin = Path::new(&admin);
    if admin.parent()? != common.join("worktrees")
        || admin.canonicalize().ok()? != admin
        || ["gitdir", "HEAD", "commondir"].iter().any(|f| admin.join(f).is_symlink())
        || git(work, &["rev-parse", "--show-toplevel", "--path-format=absolute", "--git-common-dir"])?
            != format!("{path}\n{}", common.display())
        || git(work, &["symbolic-ref", "HEAD"])? != reference
        || git(work, &["rev-parse", "--verify", "HEAD^{commit}"])? != head
        || git(root, &["show-ref", "--verify", "--hash", &reference])? != head
    {
        return None;
    }
    Some((branch, head))
}

// Only admit the closed, basic policy used by the edit guard. Ticket and publication extensions defer.
fn declared(root: &Path) -> Option<Vec<String>> {
    let path = root.join(".agents/shared/worktree-policy.json");
    if !path.try_exists().ok()? && !path.is_symlink() {
        return Some(Vec::new());
    }
    let raw = Checkouts::read_claim(root, &path, &mut 16384)?;
    let v: Value = serde_json::from_str(&raw).ok()?;
    if v["schema_version"] != 1
        || !v["require_linked_worktree"].is_boolean()
        || v.as_object()?.keys().any(|k| {
            !matches!(k.as_str(), "schema_version" | "require_linked_worktree" | "protected_branches" | "require_workflow_entry")
        })
        || v.get("require_workflow_entry").is_some_and(|v| !v.is_boolean())
    {
        return None;
    }
    let names: Vec<String> = serde_json::from_value(v["protected_branches"].clone()).ok()?;
    (!names.is_empty() && names.iter().all(|s| !s.trim().is_empty())).then_some(names)
}

fn default_integration_ref(root: &Path, protected: &[String]) -> Option<String> {
    let remotes = git(root, &["remote"])?;
    let published = "refs/remotes/origin/";
    let refs = git(root, &["for-each-ref", "--format=%(refname)", published])?;
    let names = ["main", "master", "trunk", "develop"];
    let candidates: Vec<String> = if remotes.lines().any(|s| s == "origin") || !refs.is_empty() {
        match git(root, &["symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"]) {
            Some(s) if s.starts_with(published) => vec![s],
            _ => names.iter().map(|s| format!("{published}{s}")).collect(),
        }
    } else if remotes.is_empty() {
        let current = git(root, &["symbolic-ref", "--quiet", "--short", "HEAD"])?;
        let configured = git(root, &["config", "--get", "init.defaultBranch"]);
        // Without a declaration, an operator override or routing bridge can protect main.
        if protected.is_empty() && current == "main" && configured.as_deref().is_some_and(|v| v != "main") {
            return None;
        }
        let first = if protected.contains(&current) || current == "develop" { Some(current) } else { configured };
        first.iter().map(String::as_str).chain(names).filter(|s| !s.is_empty()).map(|s| format!("refs/heads/{s}")).collect()
    } else {
        return None;
    };
    candidates.into_iter().find(|r| git(root, &["rev-parse", "--verify", &format!("{r}^{{commit}}")]).is_some())
}

fn protected_branch(name: &str, base: &str, declared: &[String]) -> bool {
    matches!(name, "main" | "master" | "trunk" | "develop")
        || declared.iter().any(|s| s == name)
        || base == format!("refs/heads/{name}")
        || base == format!("refs/remotes/origin/{name}")
}

pub(crate) fn judgment(root: &Path, work: &Path) -> Option<Value> {
    let (branch, head) = registered_task(root, work)?;
    let names = declared(root)?;
    let base = default_integration_ref(root, &names)?;
    let protected = protected_branch(&branch, &base, &names);
    // Only the internal HQ directory is exempt from require_owned's authenticated account lookup.
    let requires_owner = work.parent()? != root.join(".moru/worktrees");
    Some(json!({"branch":branch,"head":head,"base":base,"protected":protected,"requiresOwner":requires_owner}))
}
