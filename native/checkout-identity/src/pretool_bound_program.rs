//! owner: executable identity and simple Bash effect for an active run;
//! allowed imports: operand resolution, words, std; forbidden imports: execution, writes;
//! callers/tests: bound scope, test_native_pretool_bound;
//! verification: simple_command_kind, command_effect and runner sibling cases.
use super::{operands::Projects, words::Words};
use crate::pretool_query;
use std::{env, fs, path::Path};

const READ: &str =
    "echo nl mdfind ls realpath true cut type df seq diff cat basename fgrep printf \
    rg jq tr du grep egrep fold head column file date wc ps test mdls which stat dirname pwd tail \
    uname sleep lsof readlink shasum md5 cmp pgrep";
const WRITE: &str = "touch mkdir rmdir tee install chmod chown ln mktemp";
const CONTROL: &str = "agent-hook.py agent-mailbox.py agent_project_memory.py project-discover.py \
agent-entry.py agent-structure-check.py agent-os-status.py workflow.py agent_sub_run.py \
setup-agent-hooks.py live_device.py path_claims.py agent_lab_worker.py figma-handoff.py \
figma_validate.py codex_operator_review.py agent_retire_archives.py";

fn contains(list: &str, key: &str) -> bool {
    list.split_ascii_whitespace().any(|s| s == key)
}

// All branches before simple_command_kind's default mutation, plus
// programs special to publication, removal, worker and build policy.
// Keep their argument grammars on replay unless handled explicitly.
const SPECIAL: &str = "env command exec nohup setsid time nice script chroot sudo timeout stdbuf \
    xargs ionice doas unbuffer taskset builtin noglob eval source if else then elif do done \
    while for case esac coproc function until fi select in break continue cd pushd popd \
    ksh sh bash dash zsh agent_shell_run.py git gh vercel adb xcrun notarytool altool \
    package-release.py moru-hook moru-control rm mv cp ditto tar curl agy agy-real claude codex \
    grok gemini blender awk ffprobe ffmpeg unzip defaults footprint top sample moru-narrow mnarrow \
    uniq plutil PlistBuddy sed find sort vibeguard node node.exe tsx tsc npm npx yarn pnpm bun \
    swift-build swift-test swift-frontend swift swiftc xcodebuild pytest jest vitest make ninja \
    gradle gradlew next cargo go";

// A bare name can be a link to the installed launcher, or a shebang
// entrypoint. Inspect each candidate, including the cwd fallback. Do
// not use a successful lookup in a later callback.
fn executable(projects: &mut Projects, root: &Path, program: &str) -> Option<()> {
    if !program.starts_with(|c: char| c.is_ascii_alphabetic())
        || !program
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
    {
        return None;
    }
    let local = projects.resolve(root, program)?;
    if local != root.join(program) {
        return None;
    }
    let launcher = projects.resolve(root, "~/.moru/bin/moru-hook")?;
    for dir in env::split_paths(&env::var_os("PATH")?) {
        let path = dir.join(program);
        match fs::symlink_metadata(root.join(&path)) {
            Ok(_) => {}
            Err(e) if matches!(e.raw_os_error(), Some(libc::ENOENT | libc::ENOTDIR)) => continue,
            Err(_) => return None,
        }
        let resolved = projects.resolve(root, path.to_str()?)?;
        let name = resolved.file_name()?.to_str()?;
        if resolved == launcher || contains(CONTROL, name) {
            return None;
        }
    }
    (local != launcher).then_some(())
}

// Python resolves lifecycle scripts from the process cwd, but tests
// runner and HQ identity from the effective directory as well.
fn python(projects: &mut Projects, root: &Path, cwd: &Path, args: &[&str]) -> Option<()> {
    let idx = args.iter().take_while(|a| **a == "-B").count();
    let raw = *args.get(idx)?;
    if idx > 1 || raw.contains('$') || raw == "-c" && args.len() <= idx + 1 {
        return None;
    }
    if raw.starts_with('-') && raw != "-c" {
        return None;
    }
    if let Some(arg) = args.iter().find(|a| !a.starts_with('-')) {
        let name = Path::new(arg).file_name()?.to_str()?;
        if (name.starts_with("build-") || name.starts_with("package-")) && name.ends_with(".py") {
            return None;
        }
    }
    for base in [root, cwd] {
        let path = projects.resolve(base, raw)?;
        let name = path.file_name()?.to_str()?;
        if contains(CONTROL, name) || name == "agent_shell_run.py" || raw != "-c" {
            match fs::metadata(&path) {
                Ok(m) => {
                    if contains(CONTROL, name)
                        || (name == "agent_shell_run.py"
                            && (args.get(idx + 1) == Some(&"wait")
                                || args.iter().any(|s| matches!(*s, "--help" | "-h"))))
                        || (m.is_file() && projects.scratch(&path, root)?)
                    {
                        return None;
                    }
                }
                Err(e) if matches!(e.raw_os_error(), Some(libc::ENOENT | libc::ENOTDIR)) => {}
                _ => return None,
            }
        }
        if root == cwd {
            break;
        }
    }
    Some(())
}

pub(super) struct Program;
fn import_roots(projects: &mut Projects, cwd: &Path) -> Option<()> {
    for dir in ["scripts", "tests"] {
        let path = projects.resolve(cwd, dir)?;
        if path != cwd.join(dir) {
            return None;
        }
        projects.directory(&path)?;
    }
    Some(())
}

impl Program {
    pub(super) fn python_stdin(projects: &mut Projects, root: &Path) -> Option<()> {
        executable(projects, root, "python3")
    }

    // The runner does not classify the payload of an ordinary program as
    // another build. A Python script and a shell runner transport differ
    // here: only publication follows the latter's argv.
    pub(super) fn classify(
        projects: &mut Projects,
        root: &Path,
        cwd: &Path,
        argv: &[&str],
    ) -> Option<&'static str> {
        let (&program, args) = argv.split_first()?;
        // PYTHONPATH is not an inert prefix. Python reports an unknown
        // effect for the whole invocation, even if the script is a reader.
        if let ["PYTHONPATH=scripts:tests", "python3", "-B", rest @ ..] = argv {
            import_roots(projects, cwd)?;
            executable(projects, root, "python3")?;
            // The raw build guard requires a complete module invocation.
            let script = match rest {
                ["-m", "unittest", args @ ..] => {
                    return super::words::targets(args).then_some("unknown")
                }
                [path] | ["-W", "ignore", path] => *path,
                _ => return None,
            };
            if script.starts_with('-')
                || !script.ends_with(".py")
                || script.contains(".env")
                || !script
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"._-/".contains(&b))
            {
                return None;
            }
            Words::publication(&["python3", script], 0)?;
            python(projects, root, cwd, &[script])?;
            return Some("unknown");
        }
        executable(projects, root, program)?;
        match program {
            "python" | "python3" => {
                if args.contains(&"-m") && args.iter().any(|s| s.starts_with("PYTHONPATH=")) {
                    import_roots(projects, cwd)?;
                }
                Words::publication(argv, 0)?;
                python(projects, root, cwd, args)?;
                Some("unknown")
            }
            "rg" if args.iter().any(|s| s.split('=').next() == Some("--pre")) => Some("unknown"),
            _ if contains(READ, program) => Some("read_only"),
            "touch" | "mkdir" if args.iter().any(|s| s.starts_with(['~', '/'])) => None,
            _ if contains(WRITE, program) => Some("mutating"),

            "node"
                if matches!(args.first(), Some(&"-e" | &"--eval" | &"-p" | &"--print"))
                    && args.len() >= 2
                    && !args.contains(&"--label") =>
            {
                Some("unknown")
            }
            "sed" if matches!(args, ["-n", range, ..] if range.contains(',')) => {
                // Verify the program as a stdin filter and inspect each
                // literal input separately without joining quoted filenames.
                let range = args[1];
                if !range
                    .bytes()
                    .all(|b| b.is_ascii_digit() || b",p".contains(&b))
                {
                    return None;
                }
                crate::pretool_files::FileQuery::stdin_filter(&format!("sed -n {range}"))?;
                for path in &args[2..] {
                    crate::pretool_files::FileQuery::input(cwd, path, false)?;
                }
                Some("read_only")
            }
            "git" | "sed" | "sort" | "find" | "uniq" | "awk"
                if argv.iter().all(|s| {
                    s.bytes()
                        .all(|b| b.is_ascii_alphanumeric() || b"_-./:".contains(&b))
                }) =>
            {
                if program == "git" {
                    let mut tail = args;
                    while let ["-C", _, rest @ ..] = tail {
                        tail = rest;
                    }
                    if !matches!(
                        tail.first(),
                        Some(
                            &"status"
                                | &"log"
                                | &"diff"
                                | &"show"
                                | &"rev-parse"
                                | &"rev-list"
                                | &"merge-base"
                                | &"ls-files"
                                | &"ls-tree"
                        )
                    ) {
                        return None;
                    }
                }
                let line = argv.join(" ");
                (pretool_query::executable(&line, cwd, true)? == program).then_some("read_only")
            }
            _ => Self::ordinary(program).then_some("unknown"),
        }
    }

    pub(super) fn ordinary(program: &str) -> bool {
        program.starts_with(|c: char| c.is_ascii_alphabetic())
            && program
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
            && !(contains(SPECIAL, program)
                || contains(CONTROL, program)
                || program.starts_with("python")
                || matches!(
                    program.to_ascii_lowercase().as_str(),
                    "unity" | "unity.exe" | "il2cpp" | "il2cpp.exe"
                )
                || matches!(
                    program.split(['-', '.']).next().unwrap_or_default(),
                    "build" | "builds" | "test" | "tests" | "package" | "packages"
                )
                || program.ends_with(".sh")
                || program.ends_with(".zsh")
                || program.ends_with(".bash"))
    }
}
