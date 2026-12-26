//! owner: Claude/shared PreToolUse worktree policy evaluation, publication-prefix matching, worktree/ticket denial rendering, and schema dispatch.
//! allowed imports: serde_json and private pretool_worktree_schema submodule.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: completion_process, claude_worktree_gate, and PreToolUse worktree policy parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "pretool_worktree_schema.rs"]
mod pretool_worktree_schema;

use pretool_worktree_schema::PretoolWorktreeSchema;
use serde_json::{json, Map, Value};

const MAX_LIST: usize = 256;
const MAIN_CHECKOUT_OVERRIDE_ENV: &str = "MORU_ALLOW_MAIN_CHECKOUT_EDIT";

pub(super) struct PretoolWorktreePolicy;

impl PretoolWorktreePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "pretool-worktree-policy-validate" => PretoolWorktreeSchema::validate(payload),
            "pretool-worktree-policy-eval" => Self::eval_policy(payload),
            _ => None,
        }
    }

    fn eval_policy(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "project_publication_kind" if obj.len() == 4 => Self::project_publication_kind(obj),
            "worktree_deny_reason" if obj.len() == 9 => Self::worktree_deny_reason(obj),
            "worktree_denial" if obj.len() == 11 => Self::worktree_denial(obj),
            "ticket_product_path" if obj.len() == 8 => Self::ticket_product_path(obj),
            _ => None,
        }
    }

    fn project_publication_kind(obj: &Map<String, Value>) -> Option<Value> {
        let cwd_matches = obj.get("cwd_matches_root")?.as_bool()?;
        let tokens = Self::str_vec(obj.get("tokens")?)?;
        let rules = obj.get("rules")?.as_array()?;
        if rules.len() > MAX_LIST {
            return None;
        }
        if !cwd_matches {
            return Some(json!({"publication_kind": ""}));
        }
        let mut best: (usize, &'static str) = (0, "");
        for rule in rules {
            let r = rule.as_object()?;
            let prefix = Self::str_vec(r.get("argv_prefix")?)?;
            let publishes = r.get("publishes")?.as_bool()?;
            if tokens.len() >= prefix.len() && tokens[..prefix.len()] == prefix[..] {
                let kind = if publishes {
                    "publishes"
                } else {
                    "not_publication"
                };
                if (prefix.len(), kind) > best {
                    best = (prefix.len(), kind);
                }
            }
        }
        Some(json!({"publication_kind": best.1}))
    }

    fn worktree_deny_reason(obj: &Map<String, Value>) -> Option<Value> {
        let reason = Self::format_deny_reason(
            obj.get("root")?.as_str()?,
            obj.get("branch")?.as_str()?,
            obj.get("is_main_checkout")?.as_bool()?,
            obj.get("require_linked_worktree")?.as_bool()?,
            obj.get("cause")?.as_str()?,
            obj.get("named")?.as_str()?,
            obj.get("remedy")?.as_str()?,
            obj.get("is_codex_runtime")?.as_bool()?,
        );
        Some(json!({"reason": reason}))
    }

    fn worktree_denial(obj: &Map<String, Value>) -> Option<Value> {
        let override_enabled = obj.get("override_enabled")?.as_bool()?;
        let require_linked = obj.get("require_linked_worktree")?.as_bool()?;
        let is_main = obj.get("is_main_checkout")?.as_bool()?;
        let branch = obj.get("branch")?.as_str()?;
        let protected = Self::str_vec(obj.get("protected_branches")?)?;
        if override_enabled
            || !((require_linked && is_main) || protected.iter().any(|b| b.as_str() == branch))
        {
            return Some(json!({"denied": false, "reason": Value::Null}));
        }
        let reason = Self::format_deny_reason(
            obj.get("root")?.as_str()?,
            branch,
            is_main,
            require_linked,
            obj.get("cause")?.as_str()?,
            obj.get("named")?.as_str()?,
            obj.get("remedy")?.as_str()?,
            obj.get("is_codex_runtime")?.as_bool()?,
        );
        Some(json!({"denied": true, "reason": reason}))
    }

    #[allow(clippy::too_many_arguments)]
    fn format_deny_reason(
        root: &str,
        branch: &str,
        is_main: bool,
        require_linked: bool,
        cause: &str,
        named: &str,
        remedy: &str,
        is_codex: bool,
    ) -> String {
        let main_location = require_linked && is_main;
        let location = if main_location {
            "main checkout".to_owned()
        } else {
            format!("protected branch `{branch}`")
        };
        let explanation = match cause {
            "named_target" if !named.is_empty() => {
                format!("Cause: protected path named: `{named}`. ")
            }
            "named_target" => "Cause: the command names a protected-checkout path. ".to_owned(),
            "unread_step" => format!(
                "Cause: use one literal command; chains, pipes, and multiline input are \
                 not accepted. Readers may pipe; `{named}` is not one. "
            ),
            "unreadable_syntax" => {
                "Cause: use one literal command; chains, pipes, and multiline input are \
                 not accepted. "
                    .to_owned()
            }
            "computed_text" => {
                "Cause: expand substitutions, backquotes, and variables before running \
                 the command. "
                    .to_owned()
            }
            "authoring_git" => {
                "Cause: this Git command writes to the protected checkout. ".to_owned()
            }
            "workflow_start_target" => {
                "Cause: this start would bind its run to the protected checkout, which \
                 is what `--project` names. "
                    .to_owned()
            }
            _ => String::new(),
        };
        let unresolved = matches!(cause, "unreadable_syntax" | "computed_text" | "unread_step");
        let outcome = if unresolved {
            "effect unresolved"
        } else {
            "write blocked"
        };
        let approved = if main_location && !unresolved {
            format!(
                " If the user explicitly approved this, prefix the Bash command \
                 with `{MAIN_CHECKOUT_OVERRIDE_ENV}=1`."
            )
        } else {
            String::new()
        };
        let effective_remedy = if !remedy.is_empty() {
            remedy
        } else if require_linked && cause != "unread_step" && is_codex {
            "Next: target the existing task worktree explicitly with \
             `git -C \"<worktree>\" <args>` or `cd \"<worktree>\" && <command>`. \
             Codex may omit exec workdir from the hook payload, leaving the session cwd. \
             Reuse the bound task; create/start one only if none exists. \
             Explicit targeting does not grant sandbox permission or allow writes to main."
        } else if unresolved && require_linked {
            "Next: run that step alone and keep going; a write uses the task \
             worktree (`git worktree add <path> -b <branch> <base>`)."
        } else if require_linked {
            "Next: use the task worktree and restart the workflow. If needed, run \
             alone: `git worktree add <path> -b <branch> <base>`."
        } else {
            "Next: use a task branch outside this project's protected branches."
        };
        format!(
            "Moru worktree gate: {outcome} in {location}: {root}. {explanation}{effective_remedy}{approved}"
        )
    }

    fn ticket_product_path(obj: &Map<String, Value>) -> Option<Value> {
        let rel = obj.get("relative_path")?.as_str()?;
        let name = obj.get("file_name")?.as_str()?;
        let prefixes = Self::str_vec(obj.get("prefixes")?)?;
        let file_names = Self::str_vec(obj.get("file_names")?)?;
        let suffixes = Self::str_vec(obj.get("suffixes")?)?;
        let branch = obj.get("branch")?.as_str()?;
        let matches_ticket = obj.get("branch_matches_ticket")?.as_bool()?;
        let is_product = prefixes.iter().any(|p| {
            let trimmed = p.trim_end_matches('/');
            rel == trimmed || rel.starts_with(&format!("{trimmed}/"))
        }) || file_names.iter().any(|n| n.as_str() == name)
            || suffixes.iter().any(|s| rel.ends_with(s.as_str()));
        if !is_product || matches_ticket {
            return Some(json!({"is_product": is_product, "denied": false, "reason": Value::Null}));
        }
        let shown = if branch.is_empty() {
            "<detached>"
        } else {
            branch
        };
        let reason = format!(
            "Moru Core ticket gate: product code cannot be edited on the \
             ticketless branch `{shown}` ({rel}). Create or reuse \
             the task ticket, then use its key in the dedicated worktree branch. \
             Documentation, agent rules, and local runtime files remain exempt."
        );
        Some(json!({"is_product": true, "denied": true, "reason": reason}))
    }

    fn str_vec(v: &Value) -> Option<Vec<String>> {
        let arr = v.as_array()?;
        if arr.len() > MAX_LIST {
            return None;
        }
        arr.iter()
            .map(|item| item.as_str().map(str::to_owned))
            .collect()
    }
}

#[cfg(test)]
#[path = "pretool_worktree_policy_tests.rs"]
mod tests;
