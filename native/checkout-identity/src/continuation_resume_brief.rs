//! owner: Claude continuation resume-brief text assembly for resumed unfinished runs and reuse evidence.
//! allowed imports: serde_json only.
//! forbidden imports: filesystem, process execution, environment reads, clocks, locks, and writes.
//! callers/tests: continuation_hook_policy, claude_continuation_hook, and continuation hook parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Map, Value};

const MAX_ITEMS: usize = 512;

pub(super) struct ContinuationResumeBrief;

impl ContinuationResumeBrief {
    pub(super) fn render(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 3 {
            return None;
        }
        let cp = Self::opt_str(obj.get("checkpoint")?)?
            .filter(|s| !s.is_empty())
            .unwrap_or("unknown");
        let work = Self::opt_obj(obj.get("work")?)?;
        let reuse = Self::opt_obj(obj.get("reuse")?)?;
        let objective = match work.and_then(|w| w.get("objective")) {
            None => String::new(),
            Some(v) => Self::py_scalar(v)?,
        };
        let mut lines = vec![
            "Moru continuation resumed this unfinished project-local run.".to_owned(),
            format!("Objective: {objective}"),
            format!("First unfinished checkpoint: {cp}"),
        ];
        for item in Self::opt_arr(work.and_then(|w| w.get("decisions")))? {
            let m = item.as_object()?;
            lines.push(format!(
                "Decision [{}]: {}",
                Self::py_opt(m.get("status"))?,
                Self::py_opt(m.get("text"))?
            ));
        }
        for item in Self::opt_arr(work.and_then(|w| w.get("remaining_work")))? {
            let m = item.as_object()?;
            lines.push(format!(
                "Remaining [{}]: {}",
                Self::py_opt(m.get("checkpoint"))?,
                Self::py_opt(m.get("action"))?
            ));
        }
        for item in Self::opt_arr(work.and_then(|w| w.get("blockers")))? {
            lines.push(format!("Blocker: {}", Self::py_scalar(item)?));
        }
        if reuse
            .and_then(|r| r.get("decision"))
            .and_then(Value::as_str)
            == Some("reuse_unchanged_evidence")
        {
            Self::append_reuse(&mut lines, work, reuse?)?;
        }
        Some(json!({"text": lines.join("\n")}))
    }

    fn append_reuse(
        lines: &mut Vec<String>,
        work: Option<&Map<String, Value>>,
        r: &Map<String, Value>,
    ) -> Option<()> {
        let accepted = Self::opt_arr(r.get("accepted_decisions"))?;
        let verified = Self::opt_arr(r.get("successful_verification"))?;
        let inspected = Self::opt_arr(work.and_then(|w| w.get("inspected_scope")))?;
        let req_docs = Self::py_opt(r.get("required_docs"))?;
        let insp_cnt = Self::py_opt(r.get("inspected_scope_count"))?;
        let rerun: Vec<String> = Self::opt_arr(r.get("rerun_when"))?
            .iter()
            .map(|v| v.as_str().map(|s| s.replace('_', " ")))
            .collect::<Option<_>>()?;
        lines.push(format!(
            "Reuse [reuse_unchanged_evidence]: required_docs={req_docs}; inspected_scope_count={insp_cnt}; accepted_decisions={}; successful_checks={}.",
            accepted.len(),
            verified.len()
        ));
        lines.push(
            "Recorded analysis, accepted decisions, and successful checks are reusable; do not rerun identical checks merely to rebuild context."
                .to_owned(),
        );
        lines.push(format!("Rerun evidence only when: {}", rerun.join(", ")));
        if req_docs == "reuse" {
            lines.push("Unchanged required docs are reusable.".to_owned());
        } else if req_docs == "not_recorded" {
            lines.push(
                "Required-doc reading is not recorded reusable; complete that gate before continuing."
                    .to_owned(),
            );
        }
        for item in inspected.iter().take(8) {
            let m = item.as_object()?;
            let loc = Self::first_truthy(m, &["path", "to", "from"])?;
            lines.push(format!(
                "Inspected [{}]: {loc}",
                Self::py_opt(m.get("role"))?
            ));
        }
        for item in accepted.iter().take(8) {
            let m = item.as_object()?;
            lines.push(format!(
                "Accepted [{}]: {}",
                Self::py_opt(m.get("status"))?,
                Self::py_opt(m.get("id"))?
            ));
        }
        for item in verified.iter().take(8) {
            let m = item.as_object()?;
            lines.push(format!(
                "Verified [{}]: {}",
                Self::py_opt(m.get("kind"))?,
                Self::py_opt(m.get("id"))?
            ));
        }
        if inspected.len() > 8 {
            lines.push(format!(
                "Inspected: {} additional bounded records omitted.",
                inspected.len() - 8
            ));
        }
        if accepted.len() > 8 {
            lines.push(format!(
                "Accepted: {} additional accepted records omitted.",
                accepted.len() - 8
            ));
        }
        if verified.len() > 8 {
            lines.push(format!(
                "Verified: {} additional successful records omitted.",
                verified.len() - 8
            ));
        }
        Some(())
    }

    fn opt_str(v: &Value) -> Option<Option<&str>> {
        if v.is_null() {
            Some(None)
        } else {
            Some(Some(v.as_str()?))
        }
    }

    fn opt_obj(v: &Value) -> Option<Option<&Map<String, Value>>> {
        if v.is_null() {
            Some(None)
        } else {
            Some(Some(v.as_object()?))
        }
    }

    fn opt_arr(v: Option<&Value>) -> Option<&[Value]> {
        match v {
            None | Some(Value::Null) => Some(&[]),
            Some(Value::Array(a)) if a.len() <= MAX_ITEMS => Some(a.as_slice()),
            _ => None,
        }
    }

    fn py_opt(v: Option<&Value>) -> Option<String> {
        match v {
            None | Some(Value::Null) => Some("None".to_owned()),
            Some(val) => Self::py_scalar(val),
        }
    }

    fn py_scalar(v: &Value) -> Option<String> {
        match v {
            Value::Null => Some("None".to_owned()),
            Value::String(s) => Some(s.clone()),
            Value::Bool(b) => Some(if *b { "True" } else { "False" }.to_owned()),
            Value::Number(n) => n.as_i64().map(|i| i.to_string()),
            _ => None,
        }
    }

    fn first_truthy(m: &Map<String, Value>, keys: &[&str]) -> Option<String> {
        for key in keys {
            if let Some(val) = m.get(*key) {
                let s = Self::py_scalar(val)?;
                if !val.is_null() && !s.is_empty() {
                    return Some(s);
                }
            }
        }
        Some("None".to_owned())
    }
}
