//! owner: bounded trend row normalization; allowed imports: scalar and UTC helpers, JSON, SHA and Python text; forbidden imports: IO and network; callers/tests: metadata projection and trend pipeline fixtures; verification: offline trend tests and rustfmt
use super::super::{status_trend_route::route_token, status_trend_stamp::utc};
use super::{generation, present, scalar};
use crate::{discovery_fs::DiscoveryFs, text::Text};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

// Callers discard the entire report on decline, including any preceding rows.
pub(in super::super) fn append_runs(
    sources: &Value,
    runs: &mut Vec<Value>,
    limit: usize,
) -> Option<()> {
    for source in sources.get("runs")?.as_array()? {
        let [name, reg, preflight, docs, gates] = source.as_array()?.as_slice() else {
            return None;
        };
        let started = present(&reg["started_at"]).or_else(|| present(&preflight["timestamp"]));
        let started = utc(&scalar(started, "")?)?;
        if started.is_empty() {
            continue;
        }
        if runs.len() >= limit {
            return None;
        }
        let name = name.as_str()?;
        let session = &preflight["runtime_session"];
        let mut runtime =
            DiscoveryFs::lower(Text::py_strip(&scalar(present(&session["runtime"]), "")?))?;
        if runtime == "agy" {
            runtime = "antigravity".into();
        }
        let sid_raw = scalar(present(&session["session_id"]), "")?;
        let sid = Text::py_strip(&sid_raw);
        let spill = match runtime.as_str() {
            "" => String::new(),
            "codex" | "antigravity" if !sid.is_empty() => {
                let digest = format!("{:x}", Sha256::digest(sid.as_bytes()));
                format!("run_{}", &digest[..24])
            }
            _ => sid.to_owned(),
        };
        let work = &preflight["work"];
        let resume = generation(
            present(&reg["resume_generation"]).or_else(|| present(&session["resume_generation"])),
        )?;
        let previous = scalar(present(&work["previous_action"]), "")?;
        let continuation = resume > 0 || !Text::py_strip(&previous).is_empty();
        let route = &preflight["route"];
        let argv = &preflight["route_command"]["command"];
        let mut candidates = vec![
            &reg["command"],
            &route["command"],
            &route["workflow_command"],
        ];
        if argv.get(2).and_then(Value::as_str) == Some("route") {
            if let Some(word) = argv.get(3) {
                candidates.push(word);
            }
        }
        let route = candidates
            .into_iter()
            .filter_map(Value::as_str)
            .find_map(route_token)
            .unwrap_or("unknown");
        let state = scalar(present(&reg["state"]), "unknown")?;
        let settled = if matches!(state.as_str(), "completed" | "cancelled") {
            utc(&scalar(present(&reg["updated_at"]), "")?)?
        } else {
            String::new()
        };
        let model = scalar(present(&session["model"]), "")?;
        let effort = scalar(present(&session["reasoning_effort"]), "")?;
        runs.push(json!({
            "run_id": name, "work_id": scalar(present(&work["id"]), name)?,
            "runtime": runtime, "session_id": sid, "spill_run_id": spill,
            "stamped_model": Text::py_strip(&model), "stamped_effort": DiscoveryFs::lower(Text::py_strip(&effort))?,
            "route": route, "state": state, "same_work_mode": if continuation {"continuation"} else {"fresh"},
            "resume_generation": resume, "required_docs_count": docs.as_u64()?, "reused_gate_count": gates.as_u64()?,
            "started_at": started, "settled_at": settled,
        }));
    }
    Some(())
}
