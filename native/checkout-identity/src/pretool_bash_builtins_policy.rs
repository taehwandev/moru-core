//! owner: Pure built-in Bash command read-only classification (`find`, `sort`, `xargs`, `rg`, `vibeguard`, `npx`, `gh`, allowlisted readers).
//! allowed imports: std::collections::HashSet and private pretool_bash_gh_policy submodule.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: pretool_bash_readonly_policy and PreToolUse Bash read-only parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "pretool_bash_gh_policy.rs"]
mod pretool_bash_gh_policy;

use pretool_bash_gh_policy::PretoolBashGhPolicy;
use std::collections::HashSet;

const READ_ONLY_COMMANDS: &[&str] = &[
    "[", "basename", "cat", "cd", "column", "cut", "date", "df", "diff", "dirname", "du", "echo",
    "egrep", "fgrep", "file", "fold", "grep", "head", "jq", "ls", "mdfind", "mdls", "nl", "printf",
    "ps", "pwd", "realpath", "rg", "seq", "sleep", "stat", "tail", "test", "tr", "true", "type",
    "uname", "wc", "which",
];

const XARGS_READERS: &[&str] = &[
    "basename",
    "cat",
    "dirname",
    "du",
    "egrep",
    "fgrep",
    "grep",
    "head",
    "jq",
    "ls",
    "md5",
    "readlink",
    "realpath",
    "sha256sum",
    "shasum",
    "stat",
    "tail",
    "wc",
];

pub(super) struct PretoolBashBuiltinsPolicy;

impl PretoolBashBuiltinsPolicy {
    pub(super) fn classify(exe: &str, args: &[String]) -> Option<&'static str> {
        let kind = match exe {
            "xargs" => match Self::xargs_runs_reader(args) {
                Some(true) => "read_only",
                Some(false) => "mutating",
                None => return None,
            },
            "find" => {
                let writes = args.iter().any(|a| {
                    matches!(a.as_str(), "-delete" | "-fls")
                        || a.starts_with("-exec")
                        || a.starts_with("-ok")
                        || a.starts_with("-fprint")
                });
                if writes {
                    "mutating"
                } else {
                    "read_only"
                }
            }
            "sort" => {
                if Self::sort_writes(args) {
                    "mutating"
                } else {
                    "read_only"
                }
            }
            "gh" => PretoolBashGhPolicy::gh_command_kind(args),
            "vibeguard" => Self::vibeguard_kind(args),
            "npx" => Self::npx_vibeguard_kind(args),
            _ if READ_ONLY_COMMANDS.contains(&exe) => {
                if exe == "rg" && args.iter().any(|a| a == "--pre" || a.starts_with("--pre=")) {
                    "mutating"
                } else {
                    "read_only"
                }
            }
            _ => "unhandled",
        };
        Some(kind)
    }

    fn xargs_runs_reader(args: &[String]) -> Option<bool> {
        let mut index = 0;
        while index < args.len() && args[index].starts_with('-') {
            let word = &args[index];
            if matches!(word.as_str(), "-0" | "-r" | "--null" | "--no-run-if-empty") {
                index += 1;
            } else if matches!(word.as_str(), "-n" | "-L" | "-P") {
                index += 2;
            } else if let Some(rest) = word
                .strip_prefix("-n")
                .or_else(|| word.strip_prefix("-L"))
                .or_else(|| word.strip_prefix("-P"))
            {
                if !rest.is_ascii() {
                    return None;
                }
                if !rest.bytes().all(|b| b.is_ascii_digit()) {
                    return Some(false);
                }
                index += 1;
            } else {
                return Some(false);
            }
        }
        let program = args.get(index..).unwrap_or(&[]);
        let Some(head) = program.first() else {
            return Some(false);
        };
        if head == "rg" {
            return Some(
                program.iter().any(|w| w == "--")
                    && !program
                        .iter()
                        .any(|w| w == "--pre" || w.starts_with("--pre=")),
            );
        }
        Some(XARGS_READERS.contains(&head.as_str()))
    }

    fn sort_writes(args: &[String]) -> bool {
        let unsafe_long = ["--compress-program", "--output", "--temporary-directory"];
        for arg in args {
            let name = arg.split('=').next().unwrap_or(arg.as_str());
            if name.starts_with("--") {
                if name.len() > 2 && unsafe_long.iter().any(|opt| opt.starts_with(name)) {
                    return true;
                }
            } else if name.starts_with('-') && name[1..].chars().any(|c| matches!(c, 'o' | 'T')) {
                return true;
            }
        }
        false
    }

    fn vibeguard_kind(args: &[String]) -> &'static str {
        let slices: Vec<&str> = args.iter().map(String::as_str).collect();
        if matches!(
            slices.as_slice(),
            ["evidence"] | ["evidence", "."] | ["evidence", "--json"] | ["evidence", ".", "--json"]
        ) {
            return "read_only";
        }
        let writes = args.iter().any(|a| a == "--fix" || a.starts_with("--fix="));
        if slices.first() == Some(&"audit") && !writes {
            "read_only"
        } else {
            "mutating"
        }
    }

    fn npx_vibeguard_kind(args: &[String]) -> &'static str {
        let mut idx = 0;
        while idx < args.len() && matches!(args[idx].as_str(), "--yes" | "-y" | "--no-install") {
            idx += 1;
        }
        let rest = &args[idx..];
        let writes = rest.iter().any(|a| a == "--fix" || a.starts_with("--fix="));
        if rest.len() > 1 && rest[1] == "audit" && !writes {
            let pkg = rest[0].as_str();
            let ok = pkg == "@taehwandev/vibeguard"
                || pkg
                    .strip_prefix("@taehwandev/vibeguard@")
                    .map_or(false, |tag| {
                        !tag.is_empty() && !tag.chars().any(|c| c == '/' || c.is_whitespace())
                    });
            if ok {
                return "read_only";
            }
        }
        "mutating"
    }

    pub(super) fn pending_publication_kind(args: &[String]) -> Option<&'static str> {
        if args.is_empty()
            || !matches!(args[0].as_str(), "status" | "settle" | "closeout")
            || args.len() % 2 == 0
        {
            return None;
        }
        let mut keys: HashSet<&str> = HashSet::new();
        let mut checkpoint = "";
        for pair in args[1..].chunks_exact(2) {
            let (k, v) = (pair[0].as_str(), pair[1].as_str());
            if v.is_empty() || v.starts_with('-') || !keys.insert(k) {
                return None;
            }
            if k == "--checkpoint" {
                checkpoint = v;
            }
        }
        let mut req: HashSet<&str> = HashSet::from(["--project", "--evidence"]);
        match args[0].as_str() {
            "status" => (keys == req).then_some("read_only"),
            "closeout" => {
                if keys.contains("--keep-reason") {
                    req.insert("--keep-reason");
                }
                (keys == req).then_some("runtime_control")
            }
            _ => {
                req.insert("--checkpoint");
                if checkpoint.starts_with("publication.pull-request/")
                    && keys.contains("--observation-file")
                {
                    req.insert("--observation-file");
                }
                (keys == req).then_some("runtime_control")
            }
        }
    }
}
