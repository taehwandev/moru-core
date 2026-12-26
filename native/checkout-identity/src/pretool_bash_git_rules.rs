//! owner: Pure Git option vocabularies and subcommand read-only/bootstrap/mutating classifier for PretoolBashGitPolicy.
//! allowed imports: none (pure std slice matching).
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: pretool_bash_git_policy and PreToolUse Bash/Git parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

pub(super) const GIT_SAFE_VALUE_OPTIONS: &[&str] = &["-C", "--git-dir", "--work-tree"];
pub(super) const GIT_INFO_OPTIONS: &[&str] = &[
    "--version",
    "-v",
    "--help",
    "-h",
    "--exec-path",
    "--html-path",
    "--info-path",
    "--man-path",
];
pub(super) const GIT_SAFE_FLAG_OPTIONS: &[&str] = &[
    "--bare",
    "--glob-pathspecs",
    "--icase-pathspecs",
    "--literal-pathspecs",
    "--no-optional-locks",
    "--no-pager",
    "--no-replace-objects",
    "--noglob-pathspecs",
    "-P",
];
pub(super) const GIT_VALUE_OPTIONS: &[&str] = &[
    "-C",
    "-c",
    "--attr-source",
    "--config-env",
    "--git-dir",
    "--namespace",
    "--super-prefix",
    "--work-tree",
];
pub(super) const GIT_EXTRA_FLAG_OPTIONS: &[&str] = &[
    "--exec-path",
    "--help",
    "--html-path",
    "--info-path",
    "--man-path",
    "--no-advice",
    "--no-lazy-fetch",
    "--paginate",
    "--version",
    "-h",
    "-p",
];

const UNSAFE_GIT_OPTIONS: &[&str] = &[
    "--exec",
    "--ext-diff",
    "--open-files-in-pager",
    "--output",
    "--receive-pack",
    "--textconv",
    "--unsafe-paths",
    "--upload-pack",
];
const READ_ONLY_GIT_SUBCOMMANDS: &[&str] = &[
    "annotate",
    "blame",
    "cat-file",
    "check-ignore",
    "cherry",
    "count-objects",
    "describe",
    "diff",
    "diff-files",
    "diff-index",
    "diff-tree",
    "for-each-ref",
    "grep",
    "help",
    "log",
    "ls-files",
    "ls-remote",
    "ls-tree",
    "merge-base",
    "name-rev",
    "patch-id",
    "range-diff",
    "rev-list",
    "rev-parse",
    "shortlog",
    "show",
    "show-ref",
    "status",
    "var",
    "verify-commit",
    "verify-tag",
    "version",
    "whatchanged",
];
const TAG_WRITE_OPTIONS: &[&str] = &[
    "-a",
    "-d",
    "-e",
    "-f",
    "-m",
    "-s",
    "-u",
    "-F",
    "--annotate",
    "--delete",
    "--edit",
    "--file",
    "--force",
    "--local-user",
    "--message",
    "--sign",
];
const CONFIG_READ_SCOPES: &[&str] = &[
    "--global",
    "--local",
    "--system",
    "--worktree",
    "--show-origin",
    "--show-scope",
    "-z",
    "--null",
];

pub(super) struct PretoolBashGitRules;

impl PretoolBashGitRules {
    pub(super) fn names_unsafe_git_option(argument: &str) -> bool {
        let name = argument.split('=').next().unwrap_or(argument);
        name.starts_with("--")
            && name.len() > 2
            && UNSAFE_GIT_OPTIONS.iter().any(|u| u.starts_with(name))
    }

    pub(super) fn classify_subcommand(
        command: &str,
        args: &[String],
        branch_read_only: bool,
    ) -> &'static str {
        if READ_ONLY_GIT_SUBCOMMANDS.contains(&command) {
            return "read_only";
        }
        let words: Vec<&str> = args
            .iter()
            .filter(|a| !a.starts_with('-'))
            .map(String::as_str)
            .collect();
        let has_name = |list: &[&str]| {
            args.iter()
                .map(|a| a.split('=').next().unwrap_or(a.as_str()))
                .any(|n| list.contains(&n))
        };
        match command {
            "tag" => {
                if has_name(TAG_WRITE_OPTIONS) {
                    "mutating"
                } else if words.is_empty()
                    || has_name(&[
                        "-l",
                        "--list",
                        "--contains",
                        "--points-at",
                        "--merged",
                        "--no-merged",
                    ])
                {
                    "read_only"
                } else {
                    "mutating"
                }
            }
            "stash" => {
                if args
                    .first()
                    .map_or(false, |a| matches!(a.as_str(), "list" | "show"))
                {
                    "read_only"
                } else {
                    "mutating"
                }
            }
            "reflog" => {
                if args.first().map_or(true, |a| {
                    matches!(a.as_str(), "show" | "exists") || a.starts_with('-')
                }) {
                    "read_only"
                } else {
                    "mutating"
                }
            }
            "submodule" => {
                if args
                    .first()
                    .map_or(false, |a| matches!(a.as_str(), "status" | "summary"))
                {
                    "read_only"
                } else {
                    "mutating"
                }
            }
            "symbolic-ref" => {
                if has_name(&["-d", "--delete"]) || words.len() > 1 {
                    "mutating"
                } else {
                    "read_only"
                }
            }
            "branch" => {
                let options: Vec<&str> = args
                    .iter()
                    .filter(|a| a.starts_with('-'))
                    .map(String::as_str)
                    .collect();
                if !options.is_empty()
                    && !words.is_empty()
                    && options.iter().all(|o| matches!(*o, "-d" | "--delete"))
                {
                    "bootstrap"
                } else if branch_read_only {
                    "read_only"
                } else {
                    "mutating"
                }
            }
            "remote" => Self::remote_kind(args),
            "config" => {
                if has_name(&["--get", "--get-all", "--get-regexp", "--list"])
                    || args
                        .first()
                        .map_or(false, |a| matches!(a.as_str(), "get" | "list"))
                    || (words.len() == 1
                        && args
                            .iter()
                            .filter(|a| a.starts_with('-'))
                            .all(|o| CONFIG_READ_SCOPES.contains(&o.as_str())))
                {
                    "read_only"
                } else {
                    "mutating"
                }
            }
            "worktree" => match args.first().map(String::as_str) {
                Some("list") => "read_only",
                Some("add" | "remove" | "prune") => {
                    if args[1..]
                        .iter()
                        .any(|a| matches!(a.as_str(), "-f" | "--force"))
                    {
                        "mutating"
                    } else {
                        "bootstrap"
                    }
                }
                _ => "mutating",
            },
            "fetch" => "needs_git_config",
            _ => "mutating",
        }
    }

    fn remote_kind(args: &[String]) -> &'static str {
        if args.first().map(String::as_str) == Some("prune") {
            let tail = &args[1..];
            let has_remotes = tail.iter().any(|a| !a.starts_with('-'));
            let opts: Vec<&str> = tail
                .iter()
                .filter(|a| a.starts_with('-'))
                .map(String::as_str)
                .collect();
            if !has_remotes || opts.iter().any(|o| !matches!(*o, "-n" | "--dry-run")) {
                "mutating"
            } else if !opts.is_empty() {
                "read_only"
            } else {
                "needs_git_config"
            }
        } else if args
            .first()
            .map_or(true, |a| matches!(a.as_str(), "-v" | "get-url"))
        {
            "read_only"
        } else {
            "mutating"
        }
    }
}
