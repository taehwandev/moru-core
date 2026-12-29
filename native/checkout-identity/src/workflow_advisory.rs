//! owner: read-only triage and analysis advisory route admission and output;
//! allowed imports: std, serde_json, source guard, project walk and advisory renderer;
//! forbidden imports: lifecycle, authorization, cache writes and prompt classification;
//! callers/tests: launcher_main and test_workflow_native_entry;
//! verification: workflow_advisory tests, isolated launcher parity and fallback.

use crate::{pretool_guard::CallbackGuard, route_advisory_markdown};
use serde_json::{json, Value};
use std::{
    env,
    ffi::OsString,
    fs,
    io::{self, Write},
    os::unix::fs::MetadataExt,
    path::Path,
};

const OPERATING: &str = "common/skills/agent-operating-skill/SKILL.md";
const RETRO: &str = "workflows/skills/retrospective-learning/SKILL.md";
const TRIAGE: [&str; 4] = [
    "workflows/skills/request-triage/SKILL.md",
    "workflows/skills/request-triage/references/current-guidance.md",
    "common/skills/task-intake-effort-routing/SKILL.md",
    "common/skills/task-intake-effort-routing/references/current-guidance.md",
];
const ALIGNMENT: [&str; 2] = [
    "common/skills/product-spec-to-implementation/SKILL.md",
    "common/skills/product-spec-to-implementation/references/current-guidance.md",
];
const AMBIGUITY: &str = "workflows/skills/ambiguity-gate/SKILL.md";
const SOURCE: &str = "common/skills/source-driven-development/SKILL.md";

pub(crate) struct Advisory;

impl Advisory {
    // The unified hook can suppress only the same warm route, including its
    // reference count and profile. A cold pointer cache needs Python's write.
    pub(crate) fn prompt_route(root: &Path) -> Option<(String, String)> {
        use sha2::{Digest, Sha256};
        let core = core_profile()?;
        let text = render("triage", core, references(root, "triage", core)?)?;
        Some((format!("{:x}", Sha256::digest(text.as_bytes())), text))
    }

    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> Option<i32> {
        let command = advisory_command(args)?;
        let root = CallbackGuard::root(launcher, "workflow")?;
        let core = core_profile()?;
        let count = references(&root, command, core)?;
        let output = render(command, core, count)?;
        let mut stdout = io::stdout().lock();
        let written = stdout
            .write_all(output.as_bytes())
            .and_then(|_| stdout.flush());
        Some(i32::from(written.is_err()))
    }
}

// No stdin is consumed. A decline falls through to the original exec, including
// session hooks (delivery receipts, prompt recording, leader and follow-up hints).
fn advisory_command(args: &[OsString]) -> Option<&str> {
    let [alias, action, command, flag, rest @ ..] = args else {
        return None;
    };
    let cmd = command.to_str()?;
    let markdown = rest.is_empty()
        || matches!(rest, [arg] if arg == "--format=markdown")
        || matches!(rest, [arg, fmt] if arg == "--format" && fmt == "markdown");
    (alias == "workflow"
        && action == "route"
        && flag == "--advisory"
        && matches!(cmd, "triage" | "analysis")
        && markdown)
        .then_some(cmd)
}

fn core_profile() -> Option<bool> {
    if let Some(value) = env::var_os("MORU_WORKFLOW_PROFILE") {
        return match value.to_str()? {
            "core" => Some(true),
            "standard" | "advanced" => Some(false),
            _ => None,
        };
    }
    // Defer managed markers to the Python profile parser.
    for dir in env::current_dir().ok()?.ancestors().take(6) {
        let path = dir.join("AGENTS.md");
        if path.try_exists().ok()?
            && read(&path)?.contains("<!-- BEGIN MANAGED MORU CORE ROUTING -->")
        {
            return None;
        }
        if dir.join(".git").try_exists().ok()? {
            break;
        }
    }
    Some(false)
}

fn read(path: &Path) -> Option<String> {
    let meta = path.symlink_metadata().ok()?;
    if !meta.is_file() || meta.len() > 512 * 1024 {
        return None;
    }
    fs::read_to_string(path).ok()
}

// Use the existing in-process walk: Python's cache signature follows os.walk
// order, includes only skill bundles and records nanosecond timestamps.
fn skill_signature(root: &Path) -> Option<Vec<Value>> {
    let tree = super::project_walk::probe(
        "project-walk-paths",
        &json!({
            "root": root.to_str()?, "name": "SKILL.md",
            "pruned": [".git",".moru",".build",".next",".venv",".worktrees","__pycache__","node_modules","target"]
        }),
    )?;
    let mut rows = Vec::new();
    for path in tree["paths"].as_array()? {
        let path = Path::new(path.as_str()?);
        let area = path.ancestors().nth(2).and_then(Path::file_name);
        if area.is_some_and(|p| p == "skills") {
            let stat = root.join(path).symlink_metadata().ok()?;
            if !stat.is_file() {
                return None;
            }
            let stamp = stat
                .mtime()
                .checked_mul(1_000_000_000)?
                .checked_add(stat.mtime_nsec())?;
            rows.push(json!([path, stat.len(), stamp]));
        }
    }
    Some(rows)
}

// A cache miss is a write in Python. Reproduce its signature before trusting
// any pointer classification, even on an apparently unchanged checkout.
fn references(root: &Path, command: &str, core: bool) -> Option<usize> {
    let rules = read(&root.join("workflow-doc-surfaces.json"))?;
    if !plain_surfaces(&serde_json::from_str(&rules).ok()?, command) {
        return None;
    }
    let cache: Value =
        serde_json::from_str(&read(&root.join(".moru/cache/pointer-entrypoints.json"))?).ok()?;
    let digests = cache["digests"].as_object()?;
    let winner = cache["winner"].as_str()?;
    if winner.is_empty()
        || !digests.values().all(Value::is_string)
        || cache["signature"].as_array()? != &skill_signature(root)?
    {
        return None;
    }
    let mut docs = Vec::new();
    if command == "triage" {
        docs.extend(TRIAGE);
        docs.push(AMBIGUITY);
        if !core {
            docs.extend(ALIGNMENT);
            docs.push(SOURCE);
        }
    }
    if !core {
        docs.push(RETRO);
    }
    let mut used = 0;
    for &doc in docs.iter().chain([&OPERATING]) {
        let text = read(&root.join(doc))?;
        if doc.ends_with("/SKILL.md") && (digests.get(doc)?.as_str()? == winner) != (doc == SOURCE)
        {
            return None;
        }
        // Unexpected core contracts or graph edges can change both tiers.
        let header = text.strip_prefix("---\n")?.split_once("\n---")?.0;
        if [
            "required_contract:",
            "requires:",
            "requires_docs:",
            "required_docs:",
            "refines:",
        ]
        .iter()
        .any(|key| header.contains(key))
        {
            return None;
        }
        if TRIAGE.contains(&doc) || ALIGNMENT.contains(&doc) {
            used += text.len();
        }
    }
    // Beyond this bound Python's tier walk may stop before the last pair.
    (used < 30_000).then_some(docs.len())
}

fn plain_surfaces(rules: &Value, command: &str) -> bool {
    let nonempty = |v: &Value| {
        v.as_str()
            .is_some_and(|s| s.chars().any(|c| !c.is_control() && !c.is_whitespace()))
    };
    let patterns = |v: &Value| v.as_array().is_some_and(|a| a.iter().any(nonempty));
    let excluded = |r: &Value| {
        r["commands"]
            .as_array()
            .is_some_and(|a| a.iter().any(nonempty) && !a.iter().any(|v| v == command))
    };
    // Even with no project, applicable signals can run a request_not regex.
    rules["schema_version"] == 1
        && rules["project_signals"]
            .as_array()
            .is_some_and(|a| a.iter().all(excluded))
        && rules["request_intents"].as_array().is_some_and(|rules| {
            rules.iter().all(|r| {
                patterns(&r["request_any"])
                    || excluded(r)
                    || r["request_all"]
                        .as_array()
                        .is_some_and(|a| a.iter().any(|v| nonempty(v) || patterns(v)))
            })
        })
}

fn render(command: &str, core: bool, count: usize) -> Option<String> {
    let (gates, note, reading) = match command {
        "triage" => (
            if core {
                json!(["classify request", "select effort", "grill-me if needed", "route recommendation"])
            } else {
                json!(["source docs", "classify request", "select effort", "alignment brief",
                    "grill-me if needed", "product route re-entry", "route recommendation", "retrospective check"])
            },
            "Use before loading broad context when request clarity or effort level is uncertain.",
            Value::Null,
        ),
        "analysis" => (
            if core { json!(["request intake", "investigate", "report"]) }
            else { json!(["request intake", "investigate", "retrospective check", "report"]) },
            "Use for a bounded, read-only investigation with no code, test, durable documentation, or review output.",
            json!(["lookup", LOOKUP]),
        ),
        _ => return None,
    };
    let mut notes = vec![note];
    if count > 0 {
        notes.push(READING);
    }
    notes.push(ADVISORY);
    let output = route_advisory_markdown::project(json!({
        "header": ["# Moru Core Workflow Route", "", format!("Command: `{command}`"), ""],
        "command": command, "docs": [OPERATING], "reference_count": count,
        "reading": reading, "gates": gates, "notes": notes, "scope": SCOPE
    }))?;
    Some(output["text"].as_str()?.to_owned())
}

const READING: &str = concat!(
    "Read `required_docs` before work. Apply the Need-Driven Reading Contract in ",
    "common/skills/agent-operating-skill/SKILL.md to optional reference reads: name an unresolved",
    " in-scope question and stop when the owner, constraints, and nearest verification are known.",
);

const ADVISORY: &str = concat!(
    "Advisory listing only: this route asserted no request intake and satisfies no downstream ",
    "gate. Read-only answers need no lifecycle unless project instructions explicitly require ",
    "one. For work requiring a tracked lifecycle, use an authorized start with the current ",
    "request before that work; complete its gates before reporting completion.",
);

const LOOKUP: &str = concat!(
    "Lookup reading: keep downstream document recommendations in lookup mode. Read the directly ",
    "answering definition or contract and only callers/mappers needed to resolve that question. ",
    "Inspecting UI or a module does not authorize implementation guidance or an additional UI ",
    "investigation. Module, technology and keyword matches remain reference candidates; preserve ",
    "explicit required instructions and dependencies. Stop discovery when the answer is ",
    "supported; do not repeat unchanged recommendations.",
);

const SCOPE: &str = concat!(
    "Distinguish settled facts (`request:`, `conversation:`, `repo:`) from agent-assumed choices ",
    "(`--open-choice` / `assumed:`). If bounded inspection leaves a user-visible design, UX flow,",
    " or prose/thesis choice assumed or requires unapproved sibling-surface expansion, do not ",
    "auto-fill: align pre-start (or via an active run's alignment/blocker checkpoint) with repo ",
    "findings, a 2-3 line sample or sketch, and focused Grill-Me questions. Expand reading, ",
    "samples or edits only for an unresolved in-scope decision or an applicable requirement; ",
    "incidental findings do not authorize extra work. A request for all, every or to-the-end work",
    " covers the same feature's sibling surfaces, entry points and remaining items; they are in ",
    "scope, not expansion. Stop only when the full requested outcome and required checks are ",
    "satisfied; a finished subset, commit-sized budget or passing gate is no stopping point. ",
    "Preserve mandatory instructions; add no planning or approval ritual once choices are ",
    "settled.",
);

#[cfg(test)]
#[path = "workflow_advisory_tests.rs"]
mod workflow_advisory_tests;
