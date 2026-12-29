//! owner: first-parent skill evidence; allowed imports: bounded reads, SHA, JSON;
//! forbidden imports: mutations, lifecycle; callers/tests: skill delivery report;
//! verification: test_native_skill_delivery merge, replacement and truncation cases.
use super::{digest, hex};
use crate::read_process::capture_raw;
use serde_json::Value;
use std::{env, fs, process::Command, time::Duration};

fn git(args: &[&str]) -> Option<Vec<u8>> {
    let (out, _, ok) = capture_raw(
        Command::new("git").arg("--no-replace-objects").args(args),
        Duration::from_secs(10),
    )
    .ok()??;
    ok.then_some(out)
}

fn revision(name: &str) -> Option<String> {
    let id = String::from_utf8(git(&["rev-parse", "--verify", name])?).ok()?;
    let id = id.trim();
    (hex(id, 40) || hex(id, 64)).then(|| id.to_owned())
}

fn repository() -> Option<String> {
    let paths =
        String::from_utf8(git(&["rev-parse", "--show-toplevel", "--git-common-dir"])?).ok()?;
    let mut lines = paths.lines();
    let top = fs::canonicalize(lines.next()?).ok()?;
    let common = fs::canonicalize(lines.next()?).ok()?;
    (lines.next().is_none() && top == env::current_dir().ok()?)
        .then(|| digest(common.as_os_str().as_encoded_bytes()))
}

// Outer None means incomplete evidence. Stop at the first match, just as the
// reference generator does, even if older history would exceed the limit.
fn find(binding: &Value, base: &str, tip: &str) -> Option<Option<(String, bool)>> {
    if git(&["merge-base", base, tip])?.trim_ascii() != base.as_bytes() {
        return Some(None);
    }
    let raw = git(&[
        "log",
        "--first-parent",
        "--diff-merges=first-parent",
        "--no-renames",
        "--no-abbrev",
        "--raw",
        "-z",
        "--format=@%H",
        "-n",
        "257",
        &format!("{base}..{tip}"),
    ])?;
    let mut parts = raw.split(|b| *b == 0);
    let (mut commit, mut count, mut changed) = ("", 0, false);
    let path = binding.get("path")?;
    while let Some(part) = parts.next() {
        if let Some(id) = part.strip_prefix(b"@") {
            count += 1;
            if count > 256 {
                return None;
            }
            commit = std::str::from_utf8(id).ok()?;
        } else if part.starts_with(b":") || part.starts_with(b"\n:") {
            if path != &digest(parts.next()?) {
                continue;
            }
            let mut fields = std::str::from_utf8(part).ok()?.split_ascii_whitespace();
            if matches!(fields.nth(1)?, "100644" | "100755") {
                let blob = fields.nth(1)?;
                if binding.get("content")? == &digest(&git(&["cat-file", "blob", blob])?) {
                    return Some(Some((commit.to_owned(), changed)));
                }
            }
            changed = true;
        }
    }
    Some(None)
}

pub(super) fn delivery(binding: &Value, branch: &str) -> Option<(&'static str, Option<String>)> {
    if binding.get("repository")? != &repository()? {
        return Some(("other_repository", None));
    }
    let base = binding["base"].as_str()?;
    if !hex(base, 40) && !hex(base, 64) {
        return None;
    }
    let reference = format!("refs/heads/{branch}");
    git(&["check-ref-format", &reference])?;
    let tip = revision(&reference)?;
    git(&["cat-file", "-e", &format!("{base}^{{commit}}")])?;
    if let Some((id, changed)) = find(binding, base, &tip)? {
        return Some((
            if changed {
                "changed_since"
            } else {
                "integrated"
            },
            Some(id),
        ));
    }
    let head = revision("HEAD")?;
    if head != tip {
        if let Some((id, false)) = find(binding, base, &head)? {
            return Some(("committed_here", Some(id)));
        }
    }
    Some(("unconfirmed", None))
}
