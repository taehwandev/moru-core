//! owner: Codex patch targets; allowed imports: serde_json, std;
//! forbidden imports: subprocesses, checkpoint mutations and permission overrides;
//! callers/tests: pretool_edit and test_native_pretool_patch;
//! verification: full launcher parity, failing python3 and raw replay of unproven targets.
use serde_json::Value;

pub(super) struct Targets<'a> {
    pub(super) names: Vec<&'a str>,
    pub(super) added: Vec<usize>,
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
        let sections = body
            .strip_prefix("*** Begin Patch\n*** ")?
            .strip_suffix("\n*** End Patch")?;
        let mut names: Vec<&str> = Vec::new();
        let mut added = Vec::new();
        for section in sections.split("\n*** ") {
            let name = if let Some(add) = section.strip_prefix("Add File: ") {
                let (name, lines) = add.split_once('\n')?;
                if name.starts_with('/')
                    || lines.contains("*** ")
                    || !lines.split('\n').all(|line| line.starts_with('+'))
                {
                    return None;
                }
                added.push(names.len());
                name
            } else {
                update_name(section.strip_prefix("Update File: ")?)?
            };
            if names.len() == 8 || names.iter().any(|other| name.eq_ignore_ascii_case(other)) {
                return None;
            }
            names.push(name);
        }
        // Keep absolute updates single-target so a relative sibling cannot
        // refer to the same file. Both names in a new asset pair must be absent.
        if names.len() > 1 && names.iter().any(|name| name.starts_with('/')) {
            return None;
        }
        if added.len() > 1 {
            if names.len() != 2
                || !names[0].ends_with(".shader")
                || names[1].strip_suffix(".meta") != Some(names[0])
            {
                return None;
            }
        } else if !added.is_empty() && names.len() == 2 {
            return None;
        }
        Some(Self { names, added })
    }
}

fn update_name(update: &str) -> Option<&str> {
    let (name, hunks) = update.split_once('\n')?;
    if hunks.contains("*** ") {
        return None;
    }
    let mut changed = false;
    let mut context = false;
    for (index, line) in hunks.split('\n').enumerate() {
        if line == "@@" || line.starts_with("@@ ") {
            // A context locator can precede a more specific hunk header.
            // A trailing locator alone never establishes an update.
            if index != 0 && !changed && !context {
                return None;
            }
            context = line
                .strip_prefix("@@ ")
                .is_some_and(|s| !s.trim().is_empty());
            changed = false;
        } else if index == 0 {
            return None;
        } else if line.starts_with(['+', '-']) {
            changed = true;
        } else if let Some(text) = line.strip_prefix(' ') {
            context |= !text.trim().is_empty();
        } else {
            return None;
        }
    }
    changed.then_some(name)
}
