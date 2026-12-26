//! owner: runtime session selection; allowed imports: env, native process metadata, Python text;
//! forbidden imports: registry, mutation, process spawning; callers/tests: inferred loop status and next.
use crate::python_text::PythonText;
use std::env;

pub(crate) struct RuntimeIdentity;
impl RuntimeIdentity {
    /// A launcher declaration with its own session, never an inherited fallback.
    pub(crate) fn explicit_bound() -> Option<(&'static str, String)> {
        let tool = Self::value("MORU_AI_TOOL")?.to_lowercase();
        let (runtime, key) = match tool.as_str() {
            "claude" => ("claude", "CLAUDE_CODE_SESSION_ID"),
            "codex" => ("codex", "CODEX_THREAD_ID"),
            "antigravity" | "agy" => ("antigravity", "ANTIGRAVITY_CONVERSATION_ID"),
            "grok" => ("grok", "GROK_SESSION_ID"),
            _ => return None,
        };
        if !Self::value("MUSE_SESSION_ID")?.is_empty() {
            return None;
        }
        Self::nonempty(runtime, Self::value(key)?)
    }

    pub(crate) fn current() -> Option<Option<(&'static str, String)>> {
        Self::select(Self::explicit_bound(), Self::ancestor)
    }

    fn select(
        bound: Option<(&'static str, String)>,
        ancestor: impl FnOnce() -> Option<(&'static str, String)>,
    ) -> Option<Option<(&'static str, String)>> {
        // A bound child wins even when it inherits a parent runtime's ID.
        if bound.is_some() {
            return Some(bound);
        }
        let claude = Self::value("CLAUDE_CODE_SESSION_ID")?;
        let codex = Self::value("CODEX_THREAD_ID")?;
        let agy = Self::value("ANTIGRAVITY_CONVERSATION_ID")?;
        let grok = Self::value("GROK_SESSION_ID")?;
        let explicit = Self::value("MORU_AI_TOOL")?.to_lowercase();
        // Muse's native thread/session identity belongs to the Python resolver.
        // A probe that cannot preserve it must defer, rather than inherit Codex or Claude.
        if explicit == "muse" || !Self::value("MUSE_SESSION_ID")?.is_empty() {
            return None;
        }
        // A launcher hint without its own ID does not override ancestry.
        if let Some((runtime, pid_identity)) = ancestor() {
            if runtime == "grok" && grok.is_empty() {
                let recorded = Self::grok_process_session(&pid_identity);
                let id = if recorded.is_empty() {
                    pid_identity
                } else {
                    recorded
                };
                return Some(Some((runtime, id)));
            }
            let id = match runtime {
                "claude" => &claude,
                "codex" => &codex,
                "grok" => &grok,
                _ => &agy,
            };
            if !id.is_empty() {
                return Some(Some((runtime, id.clone())));
            }
            if runtime == "antigravity" {
                // Only Python checks the AGY adapter's active conversation
                // records before falling back to the process identity.
                return None;
            }
        }
        match explicit.as_str() {
            "claude" => return Some(Self::nonempty("claude", claude)),
            "codex" => return Some(Self::nonempty("codex", codex)),
            "antigravity" | "agy" => return Some(Self::nonempty("antigravity", agy)),
            "grok" => return Some(Self::nonempty("grok", grok)),
            "gemini" | "openai" => return Some(None),
            _ => {}
        }
        if !agy.is_empty() {
            return Some(Some(("antigravity", agy)));
        }
        if !grok.is_empty() {
            return Some(Some(("grok", grok)));
        }
        if !codex.is_empty() {
            return Some(Some(("codex", codex)));
        }
        let agy_marker = Self::any_marker(&[
            "ANTIGRAVITY_AGENT",
            "ANTIGRAVITY_CLI_ALIAS",
            "ANTIGRAVITY_TRAJECTORY_ID",
        ])?;
        let codex_marker = Self::any_marker(&["CODEX_SANDBOX", "CODEX_CI"])?;
        if agy_marker && !codex_marker {
            return Some(None);
        }
        Some(Self::nonempty("claude", claude))
    }

    fn nonempty(runtime: &'static str, id: String) -> Option<(&'static str, String)> {
        (!id.is_empty()).then_some((runtime, id))
    }

    fn any_marker(keys: &[&str]) -> Option<bool> {
        for key in keys {
            if !Self::value(key)?.is_empty() {
                return Some(true);
            }
        }
        Some(false)
    }

    fn value(key: &str) -> Option<String> {
        match env::var(key) {
            Ok(raw) => Some(raw.trim_matches(PythonText::whitespace).into()),
            Err(env::VarError::NotPresent) => Some(String::new()),
            Err(_) => None,
        }
    }

    fn ancestor() -> Option<(&'static str, String)> {
        Self::find_ancestor(false).flatten()
    }

    // Hook records use agent_run_owner.runtime_ancestor, including Muse. Never
    // confuse an unreadable process tree with proof that no record is needed.
    pub(crate) fn hook_process(expected: &str) -> Option<Option<String>> {
        Some(
            Self::find_ancestor(true)?
                .and_then(|(runtime, id)| (runtime == expected).then_some(id)),
        )
    }

    fn find_ancestor(hook: bool) -> Option<Option<(&'static str, String)>> {
        let mut pid = unsafe { libc::getppid() };
        for _ in 0..32 {
            if pid <= 1 {
                break;
            }
            let (parent, name, birth) = Self::process(pid)?;
            let runtime = match name.as_str() {
                "agy" | "agy-real" => "antigravity",
                "claude" => "claude",
                "codex" => "codex",
                name if hook && (name == "muse" || name.starts_with("muse-bin-")) => "muse",
                // Grok installs a platform binary (grok-macos-aarch64) behind its `grok` link.
                name if name == "grok"
                    || name.starts_with("grok-macos")
                    || name.starts_with("grok-linux") =>
                {
                    "grok"
                }
                _ => {
                    pid = parent;
                    continue;
                }
            };
            return Some(Some((runtime, format!("pid-{pid}-{birth}"))));
        }
        Some(None)
    }

    /// The session the Grok hook adapter recorded for this Grok process, or empty.
    fn grok_process_session(process_id: &str) -> String {
        let safe: String = process_id
            .chars()
            .filter(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.'))
            .collect();
        let Some(home) = env::var_os("HOME") else {
            return String::new();
        };
        if safe.is_empty() {
            return String::new();
        }
        let path = std::path::Path::new(&home)
            .join(".moru/grok-hook/process")
            .join(safe);
        match std::fs::read_to_string(path) {
            Ok(text) if text.len() <= 256 => text.trim_matches(PythonText::whitespace).into(),
            _ => String::new(),
        }
    }

    #[cfg(target_os = "macos")]
    fn process(pid: i32) -> Option<(i32, String, String)> {
        crate::darwin_process::DarwinParent::runtime_info(pid)
    }

    #[cfg(not(target_os = "macos"))]
    fn process(pid: i32) -> Option<(i32, String, String)> {
        let raw = std::fs::read(format!("/proc/{pid}/stat")).ok()?;
        let text = String::from_utf8_lossy(&raw);
        let (name, tail) = text.split_once('(')?.1.rsplit_once(')')?;
        let mut fields = tail.split_whitespace();
        let parent = fields.nth(1)?.parse().ok()?;
        let birth = fields.nth(17)?.to_owned();
        Some((parent, name.into(), birth))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bound_child_never_consults_parent_identity() {
        for runtime in ["claude", "codex", "grok", "antigravity"] {
            let bound = Some((runtime, "child".to_string()));
            let selected = RuntimeIdentity::select(bound.clone(), || panic!("queried parent"));
            assert_eq!(selected, Some(bound));
        }
    }
}
