//! owner: Bash call scope for an admitted writable session;
//! allowed imports: operands, words, std; forbidden imports: process execution and registry writes;
//! callers/tests: active_bash and test_native_pretool_bound;
//! verification: compare Python _call_scope and complete callback effects.
use super::{operands::Projects, program::Program, words::Words};
use std::{
    env, fs,
    path::{Path, PathBuf},
};

#[derive(Debug, PartialEq)]
pub(super) struct Scope {
    pub(super) projects: Projects,
    pub(super) effective: PathBuf,
    pub(super) command_cwd: PathBuf,
    pub(super) simple: bool,
    pub(super) kind: &'static str,
}

// The raw worker detector has a separate view of scripts and command
// boundaries. Do not run it on paths or prose as a substring blacklist.
fn workers(command: &str, words: &[String]) -> Option<()> {
    let injected = env::var_os("MORU_HARNESS_MODE").is_some_and(|v| v == "injected");
    let ade = env::var_os("MORU_ADE_BIN").is_some()
        && env::var_os("MORU_SESSION_ID").is_some()
        && !env::var_os("MORU_ALLOW_BACKGROUND_AGENTS").is_some_and(|v| v == "1");
    let text = command.replace(['\'', '"', '\\'], "");
    if text.contains("retire-worktree")
        || text.contains("retire-archives")
        || (ade
            && ["nohup", "setsid", "disown"]
                .iter()
                .any(|s| text.contains(s)))
    {
        return None;
    }
    for token in text.split(|c: char| c.is_whitespace() || ";&|(){}<>".contains(c)) {
        let name = token.trim_end_matches('/').rsplit('/').next()?;
        if matches!(name, "grok" | "agy" | "agy-real" | "gemini")
            || ((ade || injected) && matches!(name, "source" | "sh" | "bash" | "dash" | "zsh"))
        {
            return None;
        }
    }
    if words
        .iter()
        .any(|s| matches!(s.as_str(), "review" | "finish" | "gate-batch"))
        && words
            .iter()
            .any(|s| s.contains("agent-hook.py") || s.contains("moru-hook"))
    {
        return None;
    }
    Some(())
}

fn exceptional(words: &[String]) -> bool {
    let has = |key: &str| words.iter().any(|s| s == key);
    has("worktree") && has("remove")
        || has("branch") && (has("-D") || has("-d") || has("--delete"))
        || words
            .get(1)
            .and_then(|s| Path::new(s).file_name())
            .is_some_and(|n| n == "agent_retire_archives.py")
        || words
            .windows(2)
            .any(|w| w[0] == "." && !Words::separator(&w[1]))
}

// The hazard reader sees the whole token list, including later stages.
// Only admit a leading Git query free of even abbreviated unsafe options.
fn git_directory(projects: &mut Projects, cwd: &Path, words: &[String]) -> Option<PathBuf> {
    let mut dir = cwd.to_owned();
    if words.first()? == "git" {
        let mut tail = &words[1..];
        while let [flag, raw, rest @ ..] = tail {
            if flag != "-C" {
                break;
            }
            dir = projects.resolve(&dir, raw)?;
            if !fs::metadata(&dir).ok()?.is_dir() {
                return None;
            }
            tail = rest;
        }
        let unsafe_options="--textconv --unsafe-paths --receive-pack --upload-pack --exec --ext-diff --output --open-files-in-pager";
        for word in tail {
            let name = word.split('=').next()?;
            if name.starts_with("--")
                && name.len() > 2
                && unsafe_options
                    .split_whitespace()
                    .any(|s| s.starts_with(name))
            {
                return None;
            }
        }
    }
    Some(dir)
}

// Only a leading cd supplies a base for relative scratch redirects.
fn discard(
    projects: &mut Projects,
    root: &Path,
    prefix: Option<&Path>,
    tokens: &mut [String],
) -> Option<()> {
    let cwd = prefix.filter(|_| {
        !tokens
            .iter()
            .any(|s| matches!(s.as_str(), "cd" | "pushd" | "popd"))
    });
    for i in 1..tokens.len() {
        if matches!(tokens[i - 1].as_str(), ">" | ">>") {
            let raw = &tokens[i];
            if (raw.starts_with('/') || cwd.is_some())
                && !raw.contains(['$', '\x60', '*', '?', '[', '{', '~'])
            {
                let path = projects.resolve(cwd.unwrap_or(root), raw)?;
                if projects.scratch(&path, root)? {
                    tokens[i] = "/dev/null".into();
                }
            }
        }
    }
    Some(())
}

impl Scope {
    pub(super) fn inspect(command: &str, root: &Path, global: &Path) -> Option<Self> {
        if command.contains("<<") {
            return Self::heredoc(command, root, global);
        }
        let words = Words::split(command)?;
        workers(command, &words)?;
        if command.contains('$') && words.iter().any(|s| s.contains("agent_shell_run.py")) {
            return None;
        }
        let mut projects = Projects::new(global)?;
        let (effective, tokens) = match words.as_slice() {
            [cd, dir, and, tail @ ..] if cd == "cd" && and == "&&" => {
                let p = projects.resolve(root, dir)?;
                if !fs::metadata(&p).ok()?.is_dir() {
                    return None;
                }
                (p, tail)
            }
            other => (root.to_owned(), other),
        };
        let mut normalized = tokens.to_vec();
        let prefix = (tokens.len() != words.len()).then_some(effective.as_path());
        discard(&mut projects, root, prefix, &mut normalized)?;
        let tokens = normalized.as_slice();
        if exceptional(tokens) {
            return None;
        }
        let command_cwd = git_directory(&mut projects, &effective, tokens)?;
        let simple = !tokens
            .iter()
            .any(|s| Words::separator(s) || matches!(s.as_str(), ">" | ">>" | "<"));
        let mut kind = "read_only";
        let mut targets: Vec<&String> = Vec::new();
        for part in tokens.split(|s| Words::separator(s)) {
            let mut argv = Vec::new();
            let mut redirected = false;
            let mut it = part.iter().map(String::as_str);
            while let Some(token) = it.next() {
                if matches!(token, ">" | ">>" | "<") {
                    redirected = true;
                    let target = it.next()?;
                    if argv.is_empty()
                        || it.clone().next().is_some()
                        || matches!(target, ">" | ">>" | "<")
                    {
                        return None;
                    }
                    if token != "<" && target != "/dev/null" {
                        kind = "mutating";
                    }
                } else {
                    argv.push(token);
                }
            }
            let effect = Program::classify(&mut projects, root, &effective, &argv)?;
            if effect != "read_only" || redirected {
                targets.extend(part);
            }
            if effect == "mutating" || kind == "read_only" {
                kind = effect;
            }
        }
        if kind == "unknown" && tokens.iter().any(|s| s == ">" || s == ">>") {
            kind = "mutating";
        }
        projects.directory(&command_cwd)?;
        for token in targets {
            if !matches!(token.as_str(), ">" | ">>" | "<") {
                projects.operand(&command_cwd, token)?;
            }
        }
        Some(Self {
            projects,
            effective,
            command_cwd,
            simple,
            kind,
        })
    }

    // Python keeps interpreter input intact. Its multiline lexer returns
    // no argv, so command_effect is unknown and ownership uses raw paths.
    fn heredoc(command: &str, root: &Path, global: &Path) -> Option<Self> {
        let (header, rest) = command.split_once('\n')?;
        let (consumer, delimiter) = header.split_once("<<")?;
        if !matches!(
            consumer.trim_end_matches([' ', '\t']),
            "python3 -" | "python3 -B -"
        ) || rest.contains("<<")
            || command.contains(['$', '`', '\u{2028}', '\u{2029}'])
            || command
                .chars()
                .any(|c| c.is_control() && !matches!(c, '\n' | '\t'))
            || command.contains("\\\n")
        {
            return None;
        }
        let quoted = delimiter.trim_matches([' ', '\t']);
        let quote = quoted.chars().next()?;
        let tag = quoted.strip_prefix(quote)?.strip_suffix(quote)?;
        if !matches!(quote, '\'' | '"')
            || !tag.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_')
            || !tag.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
        {
            return None;
        }
        let mut lines = rest.split('\n');
        let end = lines.find(|line| line.trim() == tag)?;
        if end != tag {
            return None;
        }
        // A following line is a separate shell program. Admit only one
        // complete read sequence, never another body or an opaque suffix.
        let tail = lines
            .filter(|line| !line.trim_matches([' ', '\t']).is_empty())
            .collect::<Vec<_>>();
        match tail.as_slice() {
            [] => {}
            [line] if !line.contains(['<', '>']) && !super::super::super::worker_syntax(line) => {
                crate::pretool_scope::read_sequence(line, root)?;
            }
            _ => return None,
        }
        workers(command, &[])?;
        let normalized = command.replace(['\'', '"', '\\'], "");
        if [
            "agent_shell_run.py",
            "agent_sub_run.py",
            "agent-hook.py",
            "moru-hook",
            ".env",
            "subprocess",
            "os.system",
            "retire-",
            "rmtree",
        ]
        .iter()
        .any(|s| normalized.contains(s))
            || command
                .split(|c: char| !c.is_alphanumeric() && c != '_')
                .any(|word| {
                    matches!(
                        word,
                        "push"
                            | "publish"
                            | "release"
                            | "deploy"
                            | "upload"
                            | "tag"
                            | "eval"
                            | "merge"
                            | "gh"
                            | "xargs"
                            | "rm"
                            | "remove"
                            | "unlink"
                            | "rmdir"
                            | "delete"
                    )
                })
        {
            return None;
        }
        let mut projects = Projects::new(global)?;
        Program::python_stdin(&mut projects, root)?;
        projects.directory(root)?;
        projects.raw(root, command)?;
        Some(Self {
            projects,
            effective: root.to_owned(),
            command_cwd: root.to_owned(),
            simple: false,
            kind: "unknown",
        })
    }
}
