//! owner: Pure `gh` CLI read-only and REST GET/HEAD API classification for PretoolBashReadonlyPolicy.
//! allowed imports: none (pure std slice matching).
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: pretool_bash_builtins_policy and PreToolUse Bash read-only parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

const READ_ONLY_GH_SUBCOMMANDS: &[(&str, &str)] = &[
    ("auth", "status"),
    ("issue", "list"),
    ("issue", "status"),
    ("issue", "view"),
    ("label", "list"),
    ("pr", "checks"),
    ("pr", "diff"),
    ("pr", "list"),
    ("pr", "status"),
    ("pr", "view"),
    ("release", "list"),
    ("release", "view"),
    ("repo", "list"),
    ("repo", "view"),
    ("run", "list"),
    ("run", "view"),
    ("search", "code"),
    ("search", "issues"),
    ("search", "prs"),
    ("search", "repos"),
    ("workflow", "list"),
    ("workflow", "view"),
];

const GH_WRITE_OPTIONS: &[&str] = &[
    "-X",
    "--method",
    "-f",
    "-F",
    "--input",
    "--raw-field",
    "--field",
    "-D",
    "--dir",
];

pub(super) struct PretoolBashGhPolicy;

impl PretoolBashGhPolicy {
    pub(super) fn gh_command_kind(args: &[String]) -> &'static str {
        if args.first().map(String::as_str) == Some("api") {
            return if Self::gh_api_read_only(&args[1..]) {
                "read_only"
            } else {
                "mutating"
            };
        }
        if args
            .iter()
            .map(|a| a.split('=').next().unwrap_or(a.as_str()))
            .any(|n| GH_WRITE_OPTIONS.contains(&n))
        {
            return "mutating";
        }
        let words: Vec<&str> = args
            .iter()
            .filter(|a| !a.starts_with('-'))
            .map(String::as_str)
            .collect();
        if words.len() >= 2 && READ_ONLY_GH_SUBCOMMANDS.contains(&(words[0], words[1])) {
            "read_only"
        } else {
            "mutating"
        }
    }

    fn gh_api_read_only(args: &[String]) -> bool {
        let valued = [
            "--method",
            "-X",
            "--jq",
            "-q",
            "--template",
            "-t",
            "--hostname",
            "--preview",
            "-p",
        ];
        let switches = [
            "--include",
            "-i",
            "--paginate",
            "--slurp",
            "--silent",
            "--verbose",
        ];
        let (mut endpoint, mut method, mut index): (Option<&str>, Option<&str>, usize) =
            (None, None, 0);
        while index < args.len() {
            let word = &args[index];
            let (flag, val_opt) = match word.split_once('=') {
                Some((f, v)) => (f, Some(v)),
                None => (word.as_str(), None),
            };
            if valued.contains(&flag) {
                let value = match val_opt {
                    Some(v) => v,
                    None => {
                        index += 1;
                        if index >= args.len() {
                            return false;
                        }
                        args[index].as_str()
                    }
                };
                if value.is_empty() {
                    return false;
                }
                if matches!(flag, "--method" | "-X") {
                    if method.is_some() || !matches!(value, "GET" | "HEAD") {
                        return false;
                    }
                    method = Some(value);
                }
            } else if switches.contains(&word.as_str()) {
            } else if word.starts_with('-') || endpoint.is_some() {
                return false;
            } else {
                endpoint = Some(word.as_str());
            }
            index += 1;
        }
        let Some(ep) = endpoint else {
            return false;
        };
        let path = ep.split('?').next().unwrap_or("").trim_matches('/');
        !path.is_empty()
            && path != "graphql"
            && path
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"_{}./-".contains(&b))
            && !path.split('/').any(|p| matches!(p, "." | ".."))
    }
}
