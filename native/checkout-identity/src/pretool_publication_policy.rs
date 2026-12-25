//! owner: Claude/shared PreToolUse publication-hold unwrapping and post-finish publication classification/denial policy.
//! allowed imports: serde_json.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: completion_process, claude_pretool_publication, claude_pretool_finished_admission, and PreToolUse parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Map, Value};

const MAX_LIST: usize = 256;

pub(super) struct PretoolPublicationPolicy;

impl PretoolPublicationPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "pretool-publication-policy" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "shell_run_unwrap" if obj.len() == 2 => Self::shell_run_unwrap(obj),
            "apple_upload" if obj.len() == 2 => Self::apple_upload(obj),
            "publication_before_finish_reason" if obj.len() == 3 => {
                Self::publication_before_finish_reason(obj)
            }
            "finished_publication_effect" if obj.len() == 7 => {
                Self::finished_publication_effect(obj)
            }
            "finished_publication_denial" if obj.len() == 4 => {
                Self::finished_publication_denial(obj)
            }
            _ => None,
        }
    }

    fn shell_run_unwrap(obj: &Map<String, Value>) -> Option<Value> {
        let command = Self::str_vec(obj.get("command")?)?;
        if command.is_empty() {
            return None;
        }
        let Some(args) = Self::shell_run_args(&command) else {
            return Some(json!({
                "is_shell_run": false,
                "wrapped": Value::Null,
                "readable": true,
            }));
        };
        let (wrapped, readable) = Self::shell_run_wrapped_command(args);
        Some(json!({
            "is_shell_run": true,
            "wrapped": wrapped,
            "readable": readable,
        }))
    }

    fn shell_run_args(command: &[String]) -> Option<&[String]> {
        let head = Self::posix_basename(&command[0]);
        if head == "agent_shell_run.py" {
            return Some(&command[1..]);
        }
        if head.starts_with("python") {
            let mut index = 1;
            while index < command.len() && matches!(command[index].as_str(), "-B" | "-u") {
                index += 1;
            }
            if index < command.len()
                && Self::posix_basename(&command[index]) == "agent_shell_run.py"
            {
                return Some(&command[index + 1..]);
            }
        }
        None
    }

    fn shell_run_wrapped_command(arguments: &[String]) -> (Option<Vec<String>>, bool) {
        if arguments.is_empty() {
            return (None, true);
        }
        if matches!(arguments[0].as_str(), "-h" | "--help") {
            return (None, arguments.len() == 1);
        }
        if matches!(arguments[0].as_str(), "step" | "stop" | "wait") {
            return (None, true);
        }
        if !matches!(arguments[0].as_str(), "start" | "run") {
            return (None, false);
        }
        let rest = &arguments[1..];
        if rest.len() == 1 && matches!(rest[0].as_str(), "-h" | "--help") {
            return (None, true);
        }
        let mut index = 0;
        while index < rest.len() {
            let token = &rest[index];
            if token == "--" {
                let wrapped = &rest[index + 1..];
                return if wrapped.is_empty() {
                    (None, false)
                } else {
                    (Some(wrapped.to_vec()), true)
                };
            }
            if matches!(token.as_str(), "--heavy" | "--passthrough") {
                index += 1;
                continue;
            }
            if token.starts_with('-') {
                let (name, value_opt) = match token.split_once('=') {
                    Some((n, v)) => (n, Some(v)),
                    None => (token.as_str(), None),
                };
                if !matches!(
                    name,
                    "--project" | "--name" | "--timeout" | "--quota-exit-code"
                ) {
                    return (None, false);
                }
                if let Some(value) = value_opt {
                    if value.is_empty() {
                        return (None, false);
                    }
                    index += 1;
                } else {
                    if index + 1 >= rest.len() || rest[index + 1].starts_with('-') {
                        return (None, false);
                    }
                    index += 2;
                }
                continue;
            }
            return (Some(rest[index..].to_vec()), true);
        }
        (None, false)
    }

    fn apple_upload(obj: &Map<String, Value>) -> Option<Value> {
        let argv = Self::str_vec(obj.get("argv")?)?;
        if argv.is_empty() {
            return None;
        }
        let mut tool = Self::posix_basename(&argv[0]);
        if tool.starts_with("python") {
            tool = argv[1..]
                .iter()
                .find(|a| !a.starts_with('-'))
                .map(|a| Self::posix_basename(a))
                .unwrap_or("");
        }
        let is_upload = if tool == "package-release.py" {
            argv[1..]
                .iter()
                .any(|a| a.starts_with("--n") || a.starts_with("--upload"))
        } else if matches!(tool, "xcrun" | "notarytool" | "altool") {
            let notary_submit = (tool == "notarytool"
                || argv[1..].iter().any(|a| a.as_str() == "notarytool"))
                && argv.iter().any(|a| a.as_str() == "submit");
            notary_submit || argv[1..].iter().any(|a| a.starts_with("--upload-"))
        } else {
            false
        };
        Some(json!({"is_apple_upload": is_upload}))
    }

    fn publication_before_finish_reason(obj: &Map<String, Value>) -> Option<Value> {
        let root = obj.get("root")?.as_str()?;
        let unreadable = obj.get("unreadable")?.as_bool()?;
        let reason = if unreadable {
            format!(
                "Moru lifecycle: this session's run in {root} is still open, and \
                 this command hides the program it runs behind a wrapper, so \
                 whether it publishes cannot be read. Next: spell the command \
                 plainly, or record the route's remaining gates, run the review \
                 hook and run finish."
            )
        } else {
            format!(
                "Moru lifecycle: this session's run in {root} is still open, so no gate \
                 ledger is closed and no review attestation covers what this would \
                 publish. Next: record the route's remaining gates, run the review \
                 hook, then run finish. Publication still requires matching action \
                 authority and unchanged finished inputs."
            )
        };
        Some(json!({"reason": reason}))
    }

    fn finished_publication_effect(obj: &Map<String, Value>) -> Option<Value> {
        let program = obj.get("program")?.as_str()?;
        let git_sub = obj.get("git_subcommand")?.as_str()?;
        let is_gh = obj.get("is_github_publication")?.as_bool()?;
        let is_vercel = obj.get("is_vercel_deployment")?.as_bool()?;
        let is_apple = obj.get("is_apple_notarization")?.as_bool()?;
        let project_kind = obj.get("project_publication_kind")?.as_str()?;
        let effect = if program == "git" {
            match git_sub {
                "push" => "external_write",
                "add" | "commit" | "tag" => "git_write",
                _ => "",
            }
        } else if is_gh || is_vercel || is_apple || project_kind == "publishes" {
            "external_write"
        } else if project_kind == "not_publication" {
            "git_write"
        } else {
            ""
        };
        Some(json!({"effect": effect}))
    }

    fn finished_publication_denial(obj: &Map<String, Value>) -> Option<Value> {
        let refusal = obj.get("refusal")?.as_str()?;
        let unadmitted_pr_merge = obj.get("unadmitted_pr_merge")?.as_bool()?;
        let gh_pr_merge_reason = obj.get("gh_pr_merge_reason")?.as_str()?;
        let cause = if unadmitted_pr_merge {
            gh_pr_merge_reason.to_owned()
        } else if let Some(rest) = refusal.strip_prefix("effect:") {
            let (granted, needed) = rest.split_once('<')?;
            if needed.contains('<') {
                return None;
            }
            format!(
                "the run was admitted for {granted} and this publication needs {needed}. \
                 When the user's request authorizes push, pull-request creation or merge, start \
                 that run with --approved-effect external_write so its finish admits them"
            )
        } else if !refusal.is_empty() {
            let mapped = match refusal {
                "missing_receipt" => "finish recorded no publication receipt for this run",
                "unreadable_receipt" => "this run's publication receipt is unreadable",
                "unverifiable_receipt" => {
                    "the receipt could not be checked against this run's current evidence and inputs"
                }
                "foreign_receipt" => {
                    "the receipt belongs to other evidence; the run changed after finish"
                }
                "project_changed" => "project files changed after finish",
                "rules_changed" => "Moru rules changed after finish",
                other => other,
            };
            if matches!(refusal, "project_changed" | "rules_changed") {
                return Some(json!({
                    "reason": format!(
                        "Moru lifecycle: this publication is blocked because {mapped}. \
                         The completed run is immutable. Wait for concurrent changes to settle and reconcile the \
                         intended diff. Use a fresh start in this checkout with the same authorized scope. \
                         Revalidate affected checks, then run review and finish on the current inputs before retrying. \
                         Keep unrelated edits out of the publication."
                    )
                }));
            }
            mapped.to_owned()
        } else {
            "the command is not a lone admissible publication; run it without chained writes"
                .to_owned()
        };
        let reason = format!(
            "Moru lifecycle: a completed run exists for this session, but it cannot \
             admit this publication: {cause}. Do not open another run or repeat finish \
             merely to change command syntax; enter a new scoped workflow only for a new \
             authorized write."
        );
        Some(json!({"reason": reason}))
    }

    fn posix_basename(path: &str) -> &str {
        let trimmed = path.trim_end_matches('/');
        if trimmed.is_empty() {
            ""
        } else {
            trimmed.rsplit('/').next().unwrap_or("")
        }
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
#[path = "pretool_publication_policy_tests.rs"]
mod tests;
