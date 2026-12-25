//! owner: shared-repository Git hazard classification, protected-branch refspec matching, and worktree-only discard checks.
//! allowed imports: serde_json, std::collections::HashSet, and crate::text::Text.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: codex_pretool_policy, claude_pretool_git_hazards, and Codex/PreToolUse parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::text::Text;
use serde_json::{json, Map, Value};
use std::collections::HashSet;

const MAX_ARGS: usize = 512;

pub(super) struct CodexPretoolGitHazards;

impl CodexPretoolGitHazards {
    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "protected_branch" if obj.len() == 3 => {
                let words = Self::str_vec(obj.get("words")?)?;
                let protected = Self::opt_str_set(obj.get("protected")?)?;
                Some(json!({"matches": Self::names_protected(&words, protected.as_ref())}))
            }
            "hazard" if obj.len() == 6 => Self::hazard(obj),
            "worktree_only_discard" if obj.len() == 5 => Self::worktree_only_discard(obj),
            _ => None,
        }
    }

    fn hazard(obj: &Map<String, Value>) -> Option<Value> {
        let sub = Self::opt_str(obj.get("subcommand")?)?;
        let globals = Self::str_vec(obj.get("global_names")?)?;
        let unsafe_opt = obj.get("has_unsafe_opt")?.as_bool()?;
        let args = Self::str_vec(obj.get("arguments")?)?;
        let protected = Self::opt_str_set(obj.get("protected")?)?;
        let Some(subcommand) = sub else {
            return Some(
                json!({"reason": "uses a Git option this gate cannot read, so what it does is unknown"}),
            );
        };
        if !subcommand.is_empty()
            && globals
                .iter()
                .any(|g| matches!(g.as_str(), "-c" | "--config-env" | "--exec-path"))
        {
            return Some(
                json!({"reason": "changes configuration or executable lookup for this Git invocation"}),
            );
        }
        if unsafe_opt {
            return Some(
                json!({"reason": "names an option that can write output or execute another program"}),
            );
        }
        let flags: HashSet<&str> = args
            .iter()
            .map(|a| a.split('=').next().unwrap_or(a.as_str()))
            .collect();
        let words: Vec<&str> = args
            .iter()
            .filter(|a| !a.starts_with('-'))
            .map(String::as_str)
            .collect();
        let first = words.first().copied().unwrap_or("");
        let mut short_flags: HashSet<char> = HashSet::new();
        for arg in &args {
            if arg.starts_with('-') && !arg.starts_with("--") {
                short_flags.extend(arg[1..].chars());
            }
        }
        let reason = Self::worktree_or_branch_hazard(
            subcommand,
            &args,
            &flags,
            &short_flags,
            &words,
            protected.as_ref(),
        )
        .unwrap_or_else(|| {
            Self::shared_history_hazard(subcommand, &args, &flags, &short_flags, &words, first)
        });
        Some(json!({"reason": reason}))
    }

    fn worktree_or_branch_hazard(
        sub: &str,
        args: &[String],
        flags: &HashSet<&str>,
        short: &HashSet<char>,
        words: &[&str],
        protected: Option<&HashSet<String>>,
    ) -> Option<&'static str> {
        if sub == "branch" {
            let forced_long = flags.contains("--force")
                && (flags.contains("--delete") || flags.contains("--move"));
            if (short.contains(&'D') || short.contains(&'M') || short.contains(&'f') || forced_long)
                && Self::names_protected_slices(words, protected)
            {
                return Some("deletes or overwrites a branch this repository protects");
            }
        }
        if sub == "push" {
            if short.contains(&'f')
                || flags.contains("--force")
                || flags.contains("--force-with-lease")
                || flags.contains("--mirror")
            {
                return Some("rewrites or deletes a published branch");
            }
            let deleting = flags.contains("--delete") || short.contains(&'d');
            let tail = if words.len() > 1 { &words[1..] } else { &[] };
            let colon_deletes: Vec<&str> = tail
                .iter()
                .copied()
                .filter(|w| w.starts_with(':'))
                .collect();
            if deleting || !colon_deletes.is_empty() {
                let target_words = if colon_deletes.is_empty() {
                    tail
                } else {
                    &colon_deletes
                };
                if Self::names_protected_slices(target_words, protected) {
                    return Some("deletes a published branch this repository protects");
                }
            }
            if words.iter().any(|w| w.starts_with('+')) {
                return Some("force-pushes: a leading + in a refspec rewrites the remote");
            }
        }
        if sub == "reset" && flags.contains("--hard") {
            return Some("discards committed work reachable only from here");
        }
        if sub == "clean" && !(short.contains(&'n') || flags.contains("--dry-run")) {
            return Some("deletes untracked work from this worktree");
        }
        if sub == "restore" && !(flags.contains("--staged") && !flags.contains("--worktree")) {
            return Some("discards uncommitted work from this worktree");
        }
        if sub == "checkout"
            && (short.contains(&'B')
                || short.contains(&'f')
                || flags.contains("--force")
                || args.iter().any(|a| a == "--"))
        {
            return Some("discards work or overwrites a branch");
        }
        if sub == "switch"
            && (short.contains(&'C')
                || short.contains(&'f')
                || flags.contains("--discard-changes")
                || flags.contains("--force")
                || flags.contains("--force-create"))
        {
            return Some("discards work or overwrites a branch");
        }
        None
    }

    fn shared_history_hazard(
        sub: &str,
        args: &[String],
        flags: &HashSet<&str>,
        short: &HashSet<char>,
        words: &[&str],
        first: &str,
    ) -> &'static str {
        if sub == "tag"
            && (short.contains(&'d')
                || short.contains(&'f')
                || flags.contains("--delete")
                || flags.contains("--force"))
        {
            return "deletes or overwrites a tag every worktree shares";
        }
        let update_ref_help =
            flags.len() == 1 && (flags.contains("-h") || flags.contains("--help"));
        if sub == "update-ref" && !args.is_empty() && !update_ref_help {
            return "writes a shared ref directly, past the commands that check it";
        }
        if matches!(sub, "filter-branch" | "filter-repo") {
            return "rewrites the entire shared history";
        }
        if sub == "reflog" && matches!(first, "expire" | "delete") {
            return "removes the reflog, which is how the rest of this list is undone";
        }
        if sub == "gc" && flags.contains("--prune") {
            return "prunes objects the reflog would otherwise recover";
        }
        if sub == "prune" {
            return "deletes unreachable objects from the shared object store";
        }
        if sub == "replace" && (flags.contains("-d") || flags.contains("--delete")) {
            return "deletes a replacement ref every worktree shares";
        }
        if sub == "remote" && matches!(first, "remove" | "rm" | "set-url") {
            return "changes a remote every worktree shares";
        }
        if sub == "stash" && matches!(first, "drop" | "clear") {
            return "drops stashed work every worktree shares";
        }
        if sub == "worktree" && (flags.contains("-f") || flags.contains("--force")) {
            return "forces past git's own refusal to overwrite or drop a worktree";
        }
        if sub == "submodule" && matches!(first, "deinit" | "foreach" | "set-url") {
            return "removes files, changes shared config, or executes a nested command";
        }
        if sub == "config" {
            if ["--get", "--get-all", "--get-regexp", "--list"]
                .iter()
                .any(|g| flags.contains(g))
            {
                return "";
            }
            if ["-f", "--file", "--global", "--system"]
                .iter()
                .any(|f| flags.contains(f))
            {
                return "changes Git configuration outside this repository";
            }
            if words.contains(&"core.hooksPath") {
                return "changes the executable hooks path every worktree shares";
            }
        }
        ""
    }

    fn worktree_only_discard(obj: &Map<String, Value>) -> Option<Value> {
        let sub = Self::opt_str(obj.get("subcommand")?)?;
        let prefix_len = obj.get("token_minus_arg_len")?.as_u64()?;
        let unsafe_opt = obj.get("has_unsafe_opt")?.as_bool()?;
        let args = Self::str_vec(obj.get("arguments")?)?;
        let ok = if !matches!(sub, Some("checkout" | "restore")) || prefix_len != 2 || unsafe_opt {
            false
        } else if sub == Some("restore") {
            true
        } else if let Some(sep) = args.iter().position(|a| a == "--") {
            sep + 1 < args.len() && !args[..sep].iter().any(|a| a.starts_with('-'))
        } else {
            false
        };
        Some(json!({"worktree_only": ok}))
    }

    fn names_protected(words: &[String], protected: Option<&HashSet<String>>) -> bool {
        let slices: Vec<&str> = words.iter().map(String::as_str).collect();
        Self::names_protected_slices(&slices, protected)
    }

    fn names_protected_slices(words: &[&str], protected: Option<&HashSet<String>>) -> bool {
        let Some(prot) = protected else {
            return true;
        };
        if words.is_empty() {
            return true;
        }
        for word in words {
            let mut cand = Text::py_strip(word.rsplit(':').next().unwrap_or(""));
            if cand.is_empty() {
                continue;
            }
            for prefix in ["refs/heads/", "heads/"] {
                if let Some(rest) = cand.strip_prefix(prefix) {
                    cand = rest;
                }
            }
            if prot.contains(cand) {
                return true;
            }
        }
        false
    }

    fn opt_str(v: &Value) -> Option<Option<&str>> {
        if v.is_null() {
            Some(None)
        } else {
            Some(Some(v.as_str()?))
        }
    }

    fn str_vec(v: &Value) -> Option<Vec<String>> {
        let arr = v.as_array()?;
        if arr.len() > MAX_ARGS {
            return None;
        }
        arr.iter()
            .map(|item| item.as_str().map(str::to_owned))
            .collect()
    }

    fn opt_str_set(v: &Value) -> Option<Option<HashSet<String>>> {
        if v.is_null() {
            Some(None)
        } else {
            Some(Some(Self::str_vec(v)?.into_iter().collect()))
        }
    }
}
