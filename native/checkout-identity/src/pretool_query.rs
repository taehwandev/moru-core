//! Closed plain-query grammar. No shell parsing, execution, or policy mutation.
use crate::pretool_files::FileQuery;
use std::path::Path;

pub(crate) fn executable(command: &str, cwd: &Path, literal_inputs: bool) -> Option<&'static str> {
    if let Some(query) = FileQuery::command(command, literal_inputs) {
        return Some(query.executable());
    }
    let parsed = crate::literal_args::LiteralArgs::parse(command)?;
    let tokens: Vec<_> = parsed.iter().map(String::as_str).collect();
    if matches!(tokens.as_slice(), ["pwd"] | ["pwd", "-L" | "-P"]) {
        return Some("pwd");
    }
    if tokens.first() != Some(&"git") {
        return None;
    }
    let mut rest = &tokens[1..];
    rest = rest.strip_prefix(&["--no-optional-locks"]).unwrap_or(rest);
    if let ["-C", path, args @ ..] = rest {
        if literal_inputs && (path.contains('/') || cwd.join(path).is_dir()) {
            FileQuery::input(cwd, path, true)?;
        } else if FileQuery::literal_path(path) && path.contains('/') {
            let dir = cwd.join(path);
            // A failed qualified -C ends Git before the subcommand. Still
            // require a proven reader and never follow a dangling link.
            if !dir
                .symlink_metadata()
                .is_err_and(|e| e.kind() == std::io::ErrorKind::NotFound)
                || !dir.parent()?.is_dir()
            {
                FileQuery::query_directory(dir)?;
            }
        } else {
            let target = if FileQuery::literal_path(path) {
                cwd.join(path).canonicalize().ok()?
            } else {
                crate::pretool_files::sibling::SiblingPath::parse(path)?.existing(cwd)?
            };
            if !target.is_dir() {
                return None;
            }
        }
        rest = args;
    }
    let rest = rest.strip_prefix(&["--no-optional-locks"]).unwrap_or(rest);
    let rest = rest.strip_prefix(&["--no-pager"]).unwrap_or(rest);
    git_query(rest, cwd, literal_inputs && !tokens.contains(&"-C"))
}

// Raw displays and no-index comparisons can name filesystem inputs. Require
// a known base, no injected diff configuration and explicit path boundaries.
fn display_inputs(rest: &[&str], cwd: &Path, local: bool) -> Option<()> {
    if !local
        || ["GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"]
            .iter()
            .any(|key| std::env::var_os(key).is_some_and(|v| v != "/dev/null"))
        || [
            "GIT_EXTERNAL_DIFF",
            "GIT_CONFIG",
            "GIT_CONFIG_COUNT",
            "GIT_CONFIG_PARAMETERS",
            "GIT_DIFF_OPTS",
        ]
        .iter()
        .any(|key| std::env::var_os(key).is_some())
    {
        return None;
    }
    if let ["diff", "--no-index", args @ ..] = rest {
        let inputs = match args {
            ["--numstat" | "--stat" | "--full-index" | "--name-only", paths @ ..] => paths,
            _ => args,
        };
        let inputs = inputs.strip_prefix(&["--"]).unwrap_or(inputs);
        if inputs.len() != 2 {
            return None;
        }
        for path in inputs {
            FileQuery::input(cwd, path, false)?;
            // A directory would let Git infer an unchecked child path.
            if cwd.join(path).is_dir() {
                return None;
            }
        }
    } else {
        let mut args = rest.splitn(2, |arg| *arg == "--");
        if args.next()?.iter().any(|s| {
            s.contains('/')
                || s.starts_with("--pretty=")
                || (s.starts_with("--format=") && *s != "--format=")
        }) {
            return None;
        }
        for path in args.next().unwrap_or_default() {
            FileQuery::input(cwd, path, false)?;
        }
    }
    Some(())
}

fn git_query(rest: &[&str], cwd: &Path, local: bool) -> Option<&'static str> {
    if (rest.first() == Some(&"diff") && rest.iter().any(|s| matches!(*s, "--raw" | "--shortstat")))
        || (rest.first() == Some(&"log")
            && rest
                .iter()
                .any(|s| matches!(*s, "--raw" | "--no-abbrev" | "--no-renames" | "--format=")))
    {
        display_inputs(rest, cwd, local)?;
    }
    match rest {
        ["check-ignore", args @ ..] if local => {
            let args = match args {
                ["-v" | "--verbose" | "-q" | "--quiet", tail @ ..] => tail,
                _ => args,
            };
            let inputs = args.strip_prefix(&["--"]).unwrap_or(args);
            (paths(inputs)
                && inputs
                    .iter()
                    .all(|p| FileQuery::input(cwd, p, false).is_some()))
            .then_some("git")
        }
        ["grep", args @ ..] => {
            let args = match args {
                [flag, tail @ ..]
                    if flag.strip_prefix('-').is_some_and(|letters| {
                        !letters.is_empty() && letters.chars().all(|ch| "nliFEIw".contains(ch))
                    }) =>
                {
                    tail
                }
                _ => args,
            };
            let (pattern, tail) = args.strip_prefix(&["-e"]).unwrap_or(args).split_first()?;
            if pattern.is_empty() || pattern.starts_with(['-', '=']) {
                return None;
            }
            (tail.is_empty() || paths(tail.strip_prefix(&["--"]).unwrap_or(tail))).then_some("git")
        }
        ["diff", "--no-index", ..] => display_inputs(rest, cwd, local).map(|_| "git"),
        ["diff", args @ ..] if diff_args(args) => Some("git"),
        ["branch", args @ ..] if branch_args(args) => Some("git"),
        ["for-each-ref", args @ ..] if ref_listing(args) => Some("git"),
        ["merge-base", left, right] | ["merge-base", "--is-ancestor", left, right]
            if history_tip(left) && history_tip(right) =>
        {
            Some("git")
        }
        ["rev-list", "--count", rev]
        | ["rev-list", "--left-right", "--count", rev]
        | ["rev-list", "--count", "--left-right", rev]
            if history_tip(rev) || history_range(rev) =>
        {
            Some("git")
        }
        ["ls-tree", "-r", "--name-only", rev] | ["ls-tree", "--name-only", rev]
            if history_tip(rev) =>
        {
            Some("git")
        }
        ["ls-files", args @ ..] if files_args(args) => Some("git"),
        ["rev-parse", "--short" | "--verify" | "--abbrev-ref" | "--symbolic-full-name", rev]
            if history_tip(rev) =>
        {
            Some("git")
        }
        ["rev-parse", refs @ ..]
            if !refs.is_empty()
                && refs
                    .iter()
                    .all(|rev| history_tip(rev) || matches!(*rev, "HEAD^" | "HEAD~")) =>
        {
            Some("git")
        }
        ["rev-parse", "--git-dir"
        | "--git-common-dir"
        | "--show-prefix"
        | "--is-inside-work-tree"
        | "--absolute-git-dir"
        | "--show-superproject-working-tree"]
        | ["worktree", "list"]
        | ["worktree", "list", "--porcelain" | "-v" | "--verbose"]
        | ["worktree", "list", "--porcelain", "-z"] => Some("git"),
        ["status", args @ ..] if status_args(args) => Some("git"),
        ["stash", "list", format]
            if format.strip_prefix("--format=").is_some_and(|value| {
                !value.is_empty()
                    && value.len() <= 256
                    && value
                        .bytes()
                        .all(|b| b.is_ascii_alphanumeric() || b"% :,_-./".contains(&b))
            }) =>
        {
            Some("git")
        }
        ["reflog", "show"]
        | ["stash", "list"]
        | ["remote", "-v"]
        | ["remote", "get-url", "origin"]
        | ["rev-parse", "--show-toplevel"]
        | ["tag", "--list"]
        | ["tag", "--list", "--sort=-version:refname"] => Some("git"),
        [kind @ ("log" | "show"), args @ ..] if log_args(args, *kind == "log") => Some("git"),
        _ => None,
    }
}

fn status_args(args: &[&str]) -> bool {
    let (mut display, mut branch, mut untracked) = (false, false, false);
    for (i, arg) in args.iter().enumerate() {
        match *arg {
            "--" => return paths(&args[i + 1..]),
            "-s" | "--short" | "--porcelain" | "--porcelain=v1" | "--porcelain=v2" if !display => {
                display = true
            }
            "-sb" if !display && !branch => (display, branch) = (true, true),
            "--ignored" if !args.contains(&"--branch") && !args.contains(&"-sb") => {}
            "--branch" if !branch => branch = true,
            path if path.contains('/') && FileQuery::literal_path(path) => {
                return paths(&args[i..])
            }
            "-uno"
            | "-uall"
            | "--untracked-files=no"
            | "--untracked-files=all"
            | "--untracked-files=normal"
                if !untracked =>
            {
                untracked = true
            }
            _ => return false,
        }
    }
    true
}

// Display fields only. No user-supplied directives, quoting modes or script output.
fn ref_format(arg: &str) -> bool {
    arg.strip_prefix("--format=").is_some_and(|fmt| {
        fmt.len() <= 256
            && fmt.split(' ').all(|field| {
                matches!(
                    field,
                    "%(refname:short)"
                        | "%(refname)"
                        | "%(objectname)"
                        | "%(objectname:short)"
                        | "%(committerdate:short)"
                        | "%(committerdate:relative)"
                        | "%(subject)"
                        | "%(upstream:short)"
                        | "%(worktreepath)"
                )
            })
    })
}

fn ref_listing(args: &[&str]) -> bool {
    let args = args
        .strip_prefix(&["--sort=-committerdate"])
        .unwrap_or(args);
    matches!(args, [fmt, "refs/heads" | "refs/remotes" | "refs/tags"] if ref_format(fmt))
}

fn branch_args(args: &[&str]) -> bool {
    if let ["--list", pattern] = args {
        if !pattern.starts_with('-') {
            return !pattern.is_empty();
        }
    }
    // A name after display switches alone creates a branch. Only a revision
    // argument consumed by an explicit listing option can be positional here.
    let mut rest = args;
    while let Some((arg, tail)) = rest.split_first() {
        rest = tail;
        match *arg {
            "--contains" | "--merged" | "--no-merged" => {
                if tail.first().is_some_and(|rev| history_tip(rev)) {
                    rest = &tail[1..];
                }
            }
            "--list" | "--show-current" | "--no-color" | "--sort=-committerdate" => {}
            flag if ref_format(flag) => {}
            flag if flag
                .strip_prefix('-')
                .is_some_and(|s| !s.is_empty() && s.chars().all(|c| "arv".contains(c))) => {}
            _ => return false,
        }
    }
    true
}

fn files_args(mut args: &[&str]) -> bool {
    while let Some((arg, tail)) = args.split_first() {
        match *arg {
            "--cached" | "--stage" | "--others" | "--exclude-standard" | "--modified"
            | "--deleted" | "--unmerged" | "--full-name" | "-z" | "-s" | "-m" | "-o" => args = tail,
            "--" => return paths(tail),
            _ => return paths(args),
        }
    }
    true
}

fn paths(args: &[&str]) -> bool {
    !args.is_empty() && args.iter().all(|path| FileQuery::literal_path(path))
}

fn diff_args(mut args: &[&str]) -> bool {
    let mut cached = false;
    let mut selector = false;
    let mut revisions = 0;
    while let Some(word) = args.first() {
        match *word {
            "--cached" | "--staged" if !cached => cached = true,
            "--stat" | "--shortstat" | "--raw" | "--check" | "--name-only" | "--name-status"
            | "--numstat"
                if !selector =>
            {
                selector = true
            }
            "--" => return (revisions > 0 && args.len() == 1) || paths(&args[1..]),
            "--exit-code"
            | "--no-renames"
            | "--color=never"
            | "--no-color"
            | "--no-ext-diff"
            | "--no-textconv"
            | "--quiet"
            | "-w"
            | "-p"
            | "--binary"
            | "--minimal"
            | "--ignore-space-change"
            | "--ignore-all-space" => {}
            s if s
                .strip_prefix("-U")
                .or_else(|| s.strip_prefix("--unified="))
                .is_some_and(|n| n.parse::<u16>().is_ok()) => {}
            rev if revisions < 2 && history_tip(rev) => revisions += 1,
            range if revisions == 0 && history_range(range) => revisions = 2,
            path if path.contains('/')
                && !path.contains("..")
                && path.contains('.')
                && FileQuery::literal_path(path) =>
            {
                return paths(args)
            }
            _ => return false,
        }
        args = &args[1..];
    }
    true
}

fn log_args(mut args: &[&str], log: bool) -> bool {
    let mut format = false;
    let mut count = false;
    while let Some((word, tail)) = args.split_first() {
        args = tail;
        match *word {
            "--" => return paths(tail),
            "--format=" if !format => {
                format = true;
                continue;
            }
            "--first-parent" | "--reverse" | "--merges" | "--abbrev-commit" | "--raw"
            | "--no-abbrev" | "--no-renames"
                if log =>
            {
                continue
            }
            "-i" | "--regexp-ignore-case" | "--fixed-strings" if log => continue,
            value
                if log
                    && ["--grep=", "--since=", "--until=", "--author="]
                        .iter()
                        .any(|p| {
                            value
                                .strip_prefix(p)
                                .is_some_and(|v| !v.is_empty() && !v.starts_with('-'))
                        }) =>
            {
                continue
            }
            "--date=short" | "--date=iso" | "--date=iso-strict" | "--date=relative"
            | "--date=local" => continue,
            "--decorate" | "--no-decorate" | "--graph" | "--all" | "--no-merges" => continue,
            "--stat" | "--name-only" | "--name-status" | "--no-patch" | "--no-color" | "-p"
            | "-s" => continue,
            _ => {}
        }
        if *word == "-n" && !count && tail.first().is_some_and(|n| log_count(n)) {
            args = &tail[1..];
            count = true;
        } else if !count
            && ["--max-count=", "-n", "-"]
                .iter()
                .any(|prefix| word.strip_prefix(prefix).is_some_and(log_count))
        {
            count = true;
        } else if revision(word)
            || (log && (history_tip(word) || history_range(word)))
            || word.split_once(':').is_some_and(|(tip, path)| {
                history_tip(tip) && !path.starts_with('/') && FileQuery::literal_path(path)
            })
        {
            continue;
        } else if !format
            && (*word == "--oneline"
                || ["--format=", "--pretty="].iter().any(|prefix| {
                    word.strip_prefix(prefix)
                        .is_some_and(|v| !v.is_empty() && v.len() <= 512)
                }))
        {
            format = true;
        } else {
            return false;
        }
    }
    true
}

// Use only in revision slots. A bare name can create a branch or tag.
fn history_tip(word: &str) -> bool {
    revision(word) || matches!(word, "main" | "master") || qualified_ref(word)
}

fn qualified_ref(word: &str) -> bool {
    word.len() <= 255
        && word.contains('/')
        && !word.contains("..")
        && word.split('/').all(|part| {
            part.as_bytes()
                .first()
                .is_some_and(u8::is_ascii_alphanumeric)
                && !part.ends_with('.')
                && !part.ends_with(".lock")
                && part
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c))
        })
}

fn history_range(word: &str) -> bool {
    word.split_once("..").is_some_and(|(left, right)| {
        history_tip(left) && history_tip(right.strip_prefix('.').unwrap_or(right))
    })
}

fn revision(word: &str) -> bool {
    if word == "HEAD"
        || ((7..=64).contains(&word.len()) && word.bytes().all(|b| b.is_ascii_hexdigit()))
    {
        return true;
    }
    ["HEAD~", "HEAD^"].iter().any(|prefix| {
        word.strip_prefix(prefix).is_some_and(|n| {
            !n.is_empty()
                && n.bytes().all(|b| b.is_ascii_digit())
                && n.parse::<u32>().is_ok_and(|v| (1..=1000).contains(&v))
        })
    })
}

fn log_count(n: &str) -> bool {
    n.bytes().all(|b| b.is_ascii_digit()) && n.parse::<u32>().is_ok_and(|n| (1..=1000).contains(&n))
}

#[cfg(test)]
#[path = "pretool_query_tests.rs"]
mod tests;
