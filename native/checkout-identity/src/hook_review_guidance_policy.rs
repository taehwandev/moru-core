//! owner: Pure review argument shape, start brief condensation, and compact action brief projection for Unit #5.
//! allowed imports: serde_json.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: completion_process, agent_start_guidance, and hook review parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Map, Value};

const REVIEW_SCOPE_CHOICES: [&str; 6] = [
    "working-tree",
    "pathspec",
    "no-change",
    "repo-hygiene",
    "local-config",
    "commit-range",
];
const REVIEW_SCOPES_NEEDING_PATH: [&str; 2] = ["pathspec", "local-config"];
const REVIEW_RANGE_SCOPE: &str = "commit-range";
const STRUCTURE_FLAG: &str = "--structure-review-evidence";
const MAX_ITEMS: usize = 4096;

const DROP_PREFIXES: [&str; 8] = [
    "Global lessons:",
    "Recurring block:",
    "Why these hooks:",
    "Doc takeaway: add review",
    "Performance: batch ready gates",
    "    capture: ",
    "    work fields, limits",
    "  work fields, limits",
];

const REPEATED_DROP_PREFIXES: [&str; 7] = [
    "Work continuity:",
    "Closeout reuse:",
    "continuation work state:",
    "copyable checkpoint command:",
    "Observed counts only",
    "    wording --",
    "Checkpoint input:",
];

const SHORT_REPLACEMENTS: [(&str, &str); 8] = [
    (
        "    structured counts (optional",
        "    Counts include skips. Require passed>0, failed=0, exit_code=0.",
    ),
    (
        "Work continuity:",
        "Work continuity: retain unchanged context and checks. Completed runs require --continue-from, paused goals explicit resume. Work grants no authority or remote evidence.",
    ),
    (
        "Closeout reuse:",
        "Closeout reuse: retain checks only for unchanged HEAD, bytes, target and freshness. One evidenced repair, then affected checks and incremental review. Reuse review audit.",
    ),
    (
        "Reading boundary:",
        "Reading boundary: read required docs fully. Reuse unchanged available reads. References only for unresolved in-scope questions.",
    ),
    (
        "continuation work state:",
        "continuation work state: checkpoint on interruption, scope change or handoff.",
    ),
    (
        "copyable checkpoint command:",
        "checkpoint --work-template for JSON, --work-shape for fields and limits.",
    ),
    (
        "    causal_v1 requires",
        "    causal_v1 requires alignment_evidence, causal_assessment and learning_decision with observed checks.",
    ),
    (
        "    decision_v1 requires",
        "    decision_v1 requires memory_decision=stored|not_needed and memory_reason. Stored requires verified memory_record=<id>:<digest> and write authority.",
    ),
];

pub(super) struct HookReviewGuidancePolicy;

impl HookReviewGuidancePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "hook-review-guidance-policy" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "review_shape_line" if obj.len() == 2 => Self::review_shape_line(obj),
            "start_brief" if obj.len() == 3 => Self::start_brief(obj),
            "compact_action_brief" if obj.len() == 2 => Self::compact_action_brief(obj),
            _ => None,
        }
    }

    fn review_shape_line(obj: &Map<String, Value>) -> Option<Value> {
        let arr = obj.get("required_flags")?.as_array()?;
        if arr.len() > MAX_ITEMS {
            return None;
        }
        let flags: Vec<&str> = arr.iter().map(Value::as_str).collect::<Option<_>>()?;
        let scopes: Vec<String> = REVIEW_SCOPE_CHOICES
            .iter()
            .map(|scope| {
                if REVIEW_SCOPES_NEEDING_PATH.contains(scope) {
                    format!("{scope} (+--review-path)")
                } else if *scope == REVIEW_RANGE_SCOPE {
                    format!("{scope} (+--review-base/--review-head)")
                } else {
                    (*scope).to_string()
                }
            })
            .collect();
        let required = flags
            .iter()
            .map(|flag| format!("{flag} \"<text>\""))
            .collect::<Vec<_>>()
            .join(" ");
        let structure = if flags.contains(&STRUCTURE_FLAG) {
            ""
        } else {
            " [--structure-review-evidence \"owner: ...; allowed imports: ...; forbidden imports: ...; callers/tests: ...; verification: ...\" if changed dev files exceed size limits or a multi-role package changes]"
        };
        let line = format!(
            "Review shape: review --review-outcome pass|findings {required}{structure} [--allow-vibeguard-review \"<reason>\" when VibeGuard overall is Needs review (also pass to finish)] (evidence text, not a file path); --review-scope {} (default working-tree).",
            scopes.join("|")
        );
        Some(json!({"line": line}))
    }

    fn start_brief(obj: &Map<String, Value>) -> Option<Value> {
        let arr = obj.get("lines")?.as_array()?;
        if arr.len() > MAX_ITEMS {
            return None;
        }
        let lines: Vec<&str> = arr.iter().map(Value::as_str).collect::<Option<_>>()?;
        let repeated = obj.get("repeated")?.as_bool()?;
        let header = if repeated {
            "Same run refreshed. Use existing run id and evidence. Fields: gate-batch --template."
        } else {
            "Optional start flag: --verbose for full guidance and references. Fields: gate-batch --template."
        };
        let mut result = vec![header.to_string()];
        for raw_line in lines {
            if DROP_PREFIXES.iter().any(|p| raw_line.starts_with(p)) {
                continue;
            }
            let owned;
            let line = if raw_line.starts_with("Gates requiring named fields") {
                if let Some((_, tail)) = raw_line.split_once(" Local evidence:") {
                    owned = format!(
                        "Gate fields: --field name=value or gate-batch --gate-record JSON. Use observed results only. Local evidence:{tail}"
                    );
                } else {
                    owned = "Gate fields: --field name=value or gate-batch --gate-record JSON. Use observed results only.".to_string();
                }
                owned.as_str()
            } else {
                raw_line
            };
            if repeated && REPEATED_DROP_PREFIXES.iter().any(|p| line.starts_with(p)) {
                continue;
            }
            if let Some((_, short)) = SHORT_REPLACEMENTS
                .iter()
                .find(|(prefix, _)| line.starts_with(prefix))
            {
                result.push((*short).to_string());
            } else {
                result.push(line.to_string());
            }
        }
        Some(json!({"lines": result}))
    }

    fn compact_action_brief(obj: &Map<String, Value>) -> Option<Value> {
        let command = obj.get("command")?.as_str()?;
        let lines: Vec<&str> = match command {
            "writing" | "editorial" => vec![
                "Writing fast-track brief: Draft-First human-voice prose (audience/voice + 1-sentence thesis -> concrete scene & active actors -> holistic paragraph flow & read-aloud check); no code tests or review hook required; record `retrospective check` via `gate-batch` and run `finish`.",
            ],
            "small-change" => vec![
                "Small-change fast-track brief: max 4 changed files (including tests/docs) and 1 owner; no manual alignment, cycle, or split-decision gate; run `next` anytime to print suggested test selectors and the exact next gate-batch/review/finish command.",
            ],
            _ => Vec::new(),
        };
        Some(json!({"lines": lines}))
    }
}

#[cfg(test)]
#[path = "hook_review_guidance_policy_tests.rs"]
mod tests;
