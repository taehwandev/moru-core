//! owner: Codex patch targets; allowed imports: serde_json, std;
//! forbidden imports: subprocesses, checkpoint mutations and permission overrides;
//! callers/tests: pretool_edit and test_native_pretool_patch;
//! verification: full launcher parity, failing python3 and raw replay of unproven targets.
use serde_json::Value;

pub(super) enum Targets<'a> {
    Updates(Vec<&'a str>),
    Add(&'a str),
}

impl<'a> Targets<'a> {
    pub(super) fn parse(payload: &'a Value) -> Option<Self> {
        if payload.get("hook_event_name")? != "PreToolUse" {
            return None;
        }
        let body = match payload.get("tool_input")? {
            Value::String(text) => text.as_str(),
            Value::Object(input) if input.len() == 1 => {
                let (key, value) = input.iter().next()?;
                matches!(key.as_str(), "input" | "patch" | "command").then_some(())?;
                value.as_str()?
            }
            _ => return None,
        };
        // Python uses splitlines for policy but also finds file headers anywhere
        // in the input for document delivery. Prove both see exactly these paths.
        if body.len() > 512 * 1024
            || body.contains([
                '\0', '\r', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}',
                '\u{2029}',
            ])
        {
            return None;
        }
        let body = body.strip_suffix('\n').unwrap_or(body);
        let body = body
            .strip_prefix("*** Begin Patch\n")?
            .strip_suffix("\n*** End Patch")?;
        if let Some(add) = body.strip_prefix("*** Add File: ") {
            let (name, lines) = add.split_once('\n')?;
            if name.starts_with('/') || lines.contains("*** ") {
                return None;
            }
            return lines
                .split('\n')
                .all(|line| line.starts_with('+'))
                .then_some(Self::Add(name));
        }
        let sections = body.strip_prefix("*** Update File: ")?;
        let mut names: Vec<&str> = Vec::new();
        for section in sections.split("\n*** Update File: ") {
            let name = update_name(section)?;
            if names.len() == 8 || names.iter().any(|other| name.eq_ignore_ascii_case(other)) {
                return None;
            }
            names.push(name);
        }
        Some(Self::Updates(names))
    }
}

fn update_name(update: &str) -> Option<&str> {
    let (name, hunks) = update.split_once('\n')?;
    if name.starts_with('/') || hunks.contains("*** ") {
        return None;
    }
    let mut changed = false;
    for (index, line) in hunks.split('\n').enumerate() {
        if line == "@@" || line.starts_with("@@ ") {
            if index != 0 && !changed {
                return None;
            }
            changed = false;
        } else if index == 0 {
            return None;
        } else if line.starts_with(['+', '-']) {
            changed = true;
        } else if !line.starts_with(' ') {
            return None;
        }
    }
    changed.then_some(name)
}
