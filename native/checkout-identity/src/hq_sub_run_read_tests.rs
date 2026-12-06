//! owner: unit fixtures for HQ handoff and sub-run discovery reads; allowed imports: hq_sub_run_read, JSON, std;
//! forbidden imports: process control, network, live repo writes;
//! callers/tests: hq_sub_run_read unit tests; verification: focused Rust fixtures.
use super::read;
use serde_json::{json, Value};
use std::{
    fs,
    path::{Path, PathBuf},
    sync::atomic::{AtomicU64, Ordering},
};

struct TempProject(PathBuf);

impl TempProject {
    fn new(label: &str) -> Self {
        static COUNTER: AtomicU64 = AtomicU64::new(0);
        let id = COUNTER.fetch_add(1, Ordering::Relaxed);
        let path = std::env::temp_dir().join(format!(
            "moru-hq-sub-run-read-{label}-{}-{id}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&path);
        fs::create_dir_all(&path).unwrap();
        Self(path)
    }

    fn write_hq(&self, relative: &str, value: &Value) {
        let path = self.0.join(".moru/hq").join(relative);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, serde_json::to_vec(value).unwrap()).unwrap();
    }

    fn path(&self) -> &Path {
        &self.0
    }
}

impl Drop for TempProject {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn handoffs_returns_sorted_sessions_and_reports_only_non_empty_reports() {
    let project = TempProject::new("handoffs");
    project.write_hq(
        "lead-inbox/.leadreq-h.hand-WIN-2.json",
        &json!({"sessionId": "WIN-2", "handedAt": "2026-12-03T01:00:00Z"}),
    );
    project.write_hq(
        "lead-inbox/.leadreq-h.report-WIN-2.json",
        &json!({"sessionId": "WIN-2", "summary": "done", "reportedAt": "2026-12-03T01:05:00Z"}),
    );
    project.write_hq(
        "lead-inbox/.leadreq-h.hand-WIN-1.json",
        &json!({"sessionId": "WIN-1", "handedAt": "2026-12-03T00:50:00Z"}),
    );
    project.write_hq("lead-inbox/.leadreq-h.report-WIN-1.json", &json!({}));
    project.write_hq(
        "lead-inbox/.leadreq-h.hand-BAD.json",
        &json!({"sessionId": "../bad"}),
    );

    let result = read(
        "hq-sub-run-handoffs",
        &json!({"project": project.path().to_str().unwrap(), "itemId": "leadreq-h"}),
    );
    assert_eq!(
        result,
        Some(json!({
            "value": [
                {"sessionId": "WIN-1", "handedAt": "2026-12-03T00:50:00Z"},
                {
                    "sessionId": "WIN-2",
                    "handedAt": "2026-12-03T01:00:00Z",
                    "report": "done",
                    "reportedAt": "2026-12-03T01:05:00Z"
                }
            ]
        }))
    );
}

#[test]
fn handoffs_declines_invalid_item_id_and_returns_empty_when_missing() {
    let project = TempProject::new("handoffs-edge");
    assert_eq!(
        read(
            "hq-sub-run-handoffs",
            &json!({"project": project.path().to_str().unwrap(), "itemId": "leadreq-empty"}),
        ),
        Some(json!({"value": []}))
    );
    assert_eq!(
        read(
            "hq-sub-run-handoffs",
            &json!({"project": project.path().to_str().unwrap(), "itemId": "../bad"}),
        ),
        None
    );
}

#[test]
fn sub_runs_for_discovers_named_and_session_runs_and_skips_failed() {
    let project = TempProject::new("runs-for");
    project.write_hq(
        "lead-inbox/leadreq-a.json",
        &json!({"id": "leadreq-a", "createdAt": "2026-11-30T02:00:00.000Z"}),
    );
    project.write_hq(
        "lead-inbox/.leadreq-a.hq.json",
        &json!({"sessionId": "REP-1"}),
    );
    project.write_hq(
        "sub-requests/subreq-1.processed.json",
        &json!({"inboxId": "leadreq-a", "requestedAt": "2026-11-29T00:00:00Z", "runId": "hqrun-1"}),
    );
    project.write_hq(
        "sub-requests/subreq-2.json",
        &json!({"parentSessionId": "REP-1", "requestedAt": "2026-11-30T02:30:00Z"}),
    );
    project.write_hq(
        "sub-requests/subreq-3.json",
        &json!({"parentSessionId": "REP-1", "requestedAt": "2026-11-30T02:40:00Z"}),
    );
    project.write_hq(
        "sub-requests/subreq-3.failed.json",
        &json!({"error": "cap"}),
    );
    project.write_hq(
        "sub-requests/subreq-4.json",
        &json!({"parentSessionId": "REP-1", "requestedAt": "2026-11-30T01:59:59Z"}),
    );
    // An accepted follow-up goes on in hqrun-1 (its `continuedBy`); one not yet taken is still waited for.
    project.write_hq(
        "sub-requests/subreq-5.processed.json",
        &json!({"inboxId": "leadreq-a", "previousRunId": "hqrun-1", "runId": "hqrun-5"}),
    );
    project.write_hq(
        "sub-requests/subreq-6.json",
        &json!({"inboxId": "leadreq-a", "previousRunId": "hqrun-5"}),
    );

    let result = read(
        "hq-sub-run-runs-for",
        &json!({"project": project.path().to_str().unwrap(), "itemId": "leadreq-a"}),
    );
    assert_eq!(result, Some(json!({"value": ["hqrun-1", "subreq-2", "subreq-6"]})));
}

#[test]
fn sub_runs_for_falls_back_to_lead_session_and_declines_invalid_item_id() {
    let project = TempProject::new("runs-for-lead");
    project.write_hq(
        "lead-inbox/leadreq-b.json",
        &json!({"id": "leadreq-b", "createdAt": "2026-11-30T02:00:00Z"}),
    );
    project.write_hq("lead.json", &json!({"sessionId": "LEAD-9"}));
    project.write_hq(
        "sub-requests/subreq-9.json",
        &json!({"parentSessionId": "LEAD-9", "requestedAt": "2026-11-30T02:00:00Z"}),
    );

    assert_eq!(
        read(
            "hq-sub-run-runs-for",
            &json!({"project": project.path().to_str().unwrap(), "itemId": "leadreq-b"}),
        ),
        Some(json!({"value": ["subreq-9"]}))
    );
    assert_eq!(
        read(
            "hq-sub-run-runs-for",
            &json!({"project": project.path().to_str().unwrap(), "itemId": " leadreq-b "}),
        ),
        None
    );
}
