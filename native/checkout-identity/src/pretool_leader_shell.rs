//! owner: closed subset of `moru_project_leader.shell_allowed` for the HQ
//! leader; allowed imports: std; forbidden imports: execution, writes, state.
//! callers/tests: PretoolProcess, test_native_pretool_guards; verification:
//! leader parity with refused neighbours and unit tests below. This only says
//! Python's leader rule accepts the text. The caller must also prove the read.

/// Plain stages of listed readers. Anything not spelled here replays Python:
/// expansions, globs, comments, loops, assignments, paths as program names,
/// heredocs and every redirection except onto a descriptor or `/dev/null`.
pub(crate) fn reads(command: &str) -> bool {
    let mut stage: Vec<String> = Vec::new();
    // `2>/dev/null` leaves its descriptor in Python's argv as a plain word.
    let mut descriptor = false;
    let mut rest = command.trim_matches([' ', '\t']);
    loop {
        rest = rest.trim_start_matches([' ', '\t']);
        let separator = ["&&", "||", "|", ";", "\n"]
            .into_iter()
            .find(|s| rest.starts_with(s));
        if rest.is_empty() || separator.is_some() {
            if !allowed(&stage, descriptor) {
                return false;
            }
            let Some(separator) = separator else {
                return true;
            };
            stage.clear();
            descriptor = false;
            rest = &rest[separator.len()..];
            continue;
        }
        if let Some((redirect, tail)) = redirection(rest) {
            if stage.is_empty() {
                return false;
            }
            descriptor |= matches!(redirect, "2>/dev/null" | "1>/dev/null");
            rest = tail;
            continue;
        }
        let Some((word, tail)) = word(rest) else {
            return false;
        };
        // The program itself is never quoted.
        if stage.is_empty() && !rest.starts_with(word.as_str()) {
            return false;
        }
        // Python would read the leftover descriptor at this position, such
        // as a Git subcommand.
        if descriptor {
            return false;
        }
        stage.push(word);
        rest = tail;
    }
}

fn boundary(tail: &str) -> bool {
    tail.is_empty() || tail.starts_with([' ', '\t', '\n', ';', '|']) || tail.starts_with("&&")
}

fn redirection(rest: &str) -> Option<(&'static str, &str)> {
    ["2>&1", "2>/dev/null", "1>/dev/null", ">/dev/null"]
        .into_iter()
        .find_map(|form| {
            let tail = rest.strip_prefix(form)?;
            boundary(tail).then_some((form, tail))
        })
}

fn word(mut rest: &str) -> Option<(String, &str)> {
    let mut value = String::new();
    while !boundary(rest) {
        let first = rest.chars().next()?;
        if matches!(first, '\'' | '"') {
            let (quoted, tail) = rest[1..].split_once(first)?;
            // A backslash is literal to shell and lexer only in single quotes.
            if quoted
                .chars()
                .any(|c| c.is_control() || "<>$`#\u{2028}\u{2029}".contains(c))
                || (first == '"' && quoted.contains('\\'))
                || quoted.contains("=(")
            {
                return None;
            }
            value.push_str(quoted);
            rest = tail;
        } else if first.is_alphanumeric() || "_./-:=,@%+".contains(first) {
            value.push(first);
            rest = &rest[first.len_utf8()..];
        } else {
            return None;
        }
    }
    // A quoted operator is a separator or redirection to Python's lexer.
    (!value.chars().all(|c| ";&|(){}".contains(c))).then_some((value, rest))
}

fn allowed(stage: &[String], descriptor: bool) -> bool {
    let words: Vec<_> = stage.iter().map(String::as_str).collect();
    let Some((program, args)) = words.split_first() else {
        return false;
    };
    match *program {
        "basename" | "cat" | "cut" | "date" | "df" | "diff" | "dirname" | "du" | "echo"
        | "file" | "grep" | "head" | "jq" | "ls" | "nl" | "printf" | "ps" | "pwd" | "seq"
        | "sleep" | "stat" | "tail" | "test" | "tr" | "true" | "type" | "uname" | "wc"
        | "which" => true,
        "cd" => matches!(args, [path] if !path.starts_with('-')),
        "rg" => !args.iter().any(|a| a.starts_with("--pre")),
        "find" => !args.iter().any(|a| {
            ["-delete", "-fls", "-exec", "-ok", "-fprint"]
                .iter()
                .any(|action| a.starts_with(action))
        }),
        "sort" => args.iter().all(|a| {
            a.strip_prefix('-')
                .is_none_or(|letters| letters.chars().all(|c| "nruhfVbg".contains(c)))
        }),
        // A second operand is uniq's output file.
        "uniq" => !descriptor && args.iter().all(|a| matches!(*a, "-c" | "-d" | "-u" | "-i")),
        "sed" => {
            matches!(args, ["-n", script, files @ ..]
                if print_script(script) && files.iter().all(|f| !f.starts_with('-')))
        }
        "git" => git(args, descriptor),
        _ => false,
    }
}

fn print_script(script: &str) -> bool {
    script.split(';').all(|part| {
        part.strip_suffix('p').is_some_and(|range| {
            range
                .splitn(2, ',')
                .all(|n| !n.is_empty() && n.bytes().all(|b| b.is_ascii_digit()))
        })
    })
}

fn git(mut args: &[&str], descriptor: bool) -> bool {
    loop {
        args = match args {
            ["--no-optional-locks" | "--no-pager", tail @ ..] => tail,
            ["-C", path, tail @ ..] if !path.starts_with('-') => tail,
            _ => break,
        };
    }
    let Some((subcommand, args)) = args.split_first() else {
        return false;
    };
    if args.iter().any(|a| a.starts_with("-O") || unsafe_option(a)) {
        return false;
    }
    match *subcommand {
        "check-ignore" | "diff" | "for-each-ref" | "grep" | "log" | "ls-files" | "ls-tree"
        | "merge-base" | "rev-list" | "rev-parse" | "show" | "status" => true,
        "worktree" => args.first() == Some(&"list"),
        "stash" => args.first() == Some(&"list"),
        "reflog" => args.first() == Some(&"show"),
        "remote" => matches!(args.first(), Some(&("-v" | "get-url"))),
        "tag" => matches!(args, ["--list"] | ["--list", "--sort=-version:refname"]),
        // A name creates a branch, including a redirection's descriptor.
        "branch" => {
            !descriptor
                && args
                    .iter()
                    .all(|a| matches!(*a, "-a" | "-r" | "-v" | "-vv" | "--list" | "--show-current"))
        }
        _ => false,
    }
}

// Git accepts any unambiguous prefix of these long options.
fn unsafe_option(argument: &str) -> bool {
    let name = argument.split('=').next().unwrap_or_default();
    name.starts_with("--")
        && name.len() > 2
        && [
            "--exec",
            "--ext-diff",
            "--open-files-in-pager",
            "--output",
            "--receive-pack",
            "--textconv",
            "--unsafe-paths",
            "--upload-pack",
        ]
        .iter()
        .any(|option| option.starts_with(name))
}

#[cfg(test)]
mod tests {
    use super::reads;
    use std::{path::Path, process::Command};

    const ACCEPTED: &[&str] = &[
        "ls -la",
        "cat notes | head -5",
        "cd src && pwd",
        "git status --short 2>&1 | wc -l",
        "git -C src log --oneline -5 2>/dev/null",
        "rg -n 'a|b' src; git branch --show-current",
        "grep -E \"alpha|beta\" notes >/dev/null || echo no",
        "find src -maxdepth 2 -name '*.rs' | sort -u | uniq -c",
        "sed -n '1,20p;30p' notes\nwc -l notes",
        "git worktree list --porcelain && git stash list && git remote -v",
        "git tag --list && git reflog show && git check-ignore -v notes",
        "printf '%s\\n' ok",
    ];
    const REFUSED: &[&str] = &[
        "ls > out",
        "ls >out",
        "ls 2>out",
        "ls >> out",
        "ls >/dev/nullx",
        "cat < notes",
        "cat <<X",
        "echo $HOME",
        "echo \"$x\"",
        "echo '$(rm x)'",
        "echo `date`",
        "ls *.rs",
        "ls ~",
        "ls {a,b}",
        "ls \\; rm x",
        "grep \"a\\b\" notes",
        "echo 'a\\' > out",
        "ls # note",
        "ls & rm x",
        "ls ;; pwd",
        "ls |",
        "grep ';' notes",
        "grep '>' notes",
        "'cat' notes",
        "2>&1 cat notes",
        "LC_ALL=C ls",
        "/bin/ls",
        "rm x",
        "cargo test",
        "python3 -c pass",
        "for f in a; do cat f; done",
        "rg --pre sh x",
        "find . -delete",
        "find . -exec rm x",
        "sort -o out notes",
        "sort --output=out notes",
        "uniq notes out",
        "uniq -c 2>/dev/null",
        "sed -i s/a/b/ notes",
        "sed -n 1w notes",
        "sed -n 1p -i notes",
        "git push",
        "git -c a=b status",
        "git diff --output=out",
        "git diff --out=out",
        "git log --textconv",
        "git grep -Osh x",
        "git branch new",
        "git branch 2>/dev/null",
        "git branch -D main",
        "git tag v1",
        "git stash",
        "git reflog expire",
        "git remote add a b",
        "git worktree add x",
        "git fetch",
        "git config --get user.name",
        "git 2>/dev/null rev-parse",
        "ls 2>/dev/null src",
    ];

    #[test]
    fn closed_grammar() {
        for command in ACCEPTED {
            assert!(reads(command), "{command}");
        }
        for command in REFUSED {
            assert!(!reads(command), "{command}");
        }
    }

    #[test]
    fn python_accepts_every_accepted_form() {
        let scripts = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../scripts");
        let code = "import sys, pathlib; sys.path.insert(0, sys.argv[1]); \
            from moru_project_leader import shell_allowed; \
            bad = [c for c in sys.argv[2:] if not shell_allowed(c, pathlib.Path.cwd())]; \
            sys.exit(repr(bad) if bad else 0)";
        let status = Command::new("python3")
            .args(["-B", "-c", code])
            .arg(scripts)
            .args(ACCEPTED)
            .status()
            .unwrap();
        assert!(status.success());
    }
}
