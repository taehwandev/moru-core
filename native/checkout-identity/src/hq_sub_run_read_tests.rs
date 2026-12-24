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
fn direct_status_observes_each_link_and_only_projects_summary_fields() {
    let project = TempProject::new("observed");
    let first = json!({"runId":"a","continuedBy":"b"});
    let last = json!({"runId":"b","state":"paused","usagePause":true,"usage":{"tokens":12},
        "checkoutRetirement":{"state":"kept"},"prompt":"not part of the summary"});
    project.write_hq("runs/a/status.json", &first);
    project.write_hq("runs/b/status.json", &last);
    let mut request = json!({"project":project.path(),"kind":"run","key":"a"});
    let legacy = read("hq-sub-run-status", &request).unwrap();
    assert!(legacy["value"].get("checkoutRetirement").is_none());
    request["statusSchema"] = json!(1);
    let result = read("hq-sub-run-status", &request).unwrap();
    let snapshot = &result["value"];
    assert_eq!(snapshot["project"], request["project"]);
    assert_eq!(snapshot["statusSchema"], 1);
    let mut expected = legacy["value"].clone();
    expected["checkoutRetirement"] = last["checkoutRetirement"].clone();
    assert_eq!(snapshot["summary"], expected);
    assert!(snapshot["summary"].get("prompt").is_none());
    for (i, run) in ["a", "b"].iter().enumerate() {
        let path = project
            .path()
            .join(format!(".moru/hq/runs/{run}/status.json"));
        let stamp = super::receipt_stamp(&fs::metadata(path).unwrap()).unwrap();
        assert_eq!(snapshot["observed"][i], json!([run, stamp]));
    }
    for invalid in [
        json!({"runId":"b","continuedBy":"a"}),
        json!({"runId":"b","continuedBy":"missing"}),
        json!({"runId":"elsewhere"}),
        json!({"runId":"b","usage":1.5}),
        json!({"runId":"b","state":"paused","usagePause":0.0}),
        json!({"runId":"b","checkoutRetirement":{"stamp":0.25}}),
        json!({"runId":"b","summary":[{"duration":0.25}]}),
        json!({"runId":"b","continuedBy":0.0}),
    ] {
        project.write_hq("runs/b/status.json", &invalid);
        assert!(read("hq-sub-run-status", &request).is_none());
    }
}

#[test]
fn only_snapshot_reads_ignore_unprojected_fractional_heartbeat_fields() {
    let project = TempProject::new("fractional-heartbeat");
    project.write_hq(
        "runs/a/status.json",
        &json!({"runId":"a","continuedBy":"b","heartbeat":1.25}),
    );
    project.write_hq(
        "runs/b/status.json",
        &json!({"runId":"b","state":"running","details":{"heartbeat":2.25},"usage":{"calls":1}}),
    );
    let mut query = json!({"project":project.path(),"kind":"run","key":"a"});
    assert!(read("hq-sub-run-status", &query).is_none());
    query["statusSchema"] = json!(1);
    let result = read("hq-sub-run-status", &query).unwrap();
    let summary = &result["value"]["summary"];
    assert_eq!(summary["runId"], "b");
    assert_eq!(summary["usage"]["calls"], 1);
    assert!(summary.get("details").is_none());
    assert_eq!(result["value"]["observed"].as_array().unwrap().len(), 2);
}

#[test]
fn processed_request_snapshot_binds_dispatch_and_continuation() {
    let project = TempProject::new("request-snapshot");
    let relative = "sub-requests/r.processed.json";
    let receipt = project.path().join(".moru/hq").join(relative);
    let mut query =
        json!({"project":project.path(), "kind":"request", "key":"r","acceptedSchema":1});
    let probe = |q: &Value| read("hq-sub-run-status", q);
    project.write_hq(relative, &json!({"runId":"first"}));
    project.write_hq(
        "runs/first/status.json",
        &json!({"runId":"first","continuedBy":"tail"}),
    );
    project.write_hq(
        "runs/tail/status.json",
        &json!({"runId":"tail", "state":"running", "checkoutRetirement":{"state":"kept"},
            "usage":{"calls":3}, "prompt":"private"}),
    );
    project.write_hq("sub-requests/r.failed.json", &json!({"error":"ignored"}));
    assert_eq!(probe(&query).unwrap()["value"]["runId"], "tail");
    query["requestSchema"] = json!(true);
    assert!(probe(&query).is_none());
    query["requestSchema"] = json!(1);
    let direct =
        probe(&json!({"project":project.path(),"kind":"run","key":"first","statusSchema":1}))
            .unwrap();
    for done in [
        json!({"runId":"first"}),
        json!({"runId":"first","reqId":"r","schema":1,"prompt":"private"}),
    ] {
        project.write_hq(relative, &done);
        let stamp = super::receipt_stamp(&fs::metadata(&receipt).unwrap()).unwrap();
        let reply = probe(&query).unwrap();
        assert_eq!(
            reply["value"],
            json!({"requestSchema":1,"receipt":{"reqId":"r","runId":"first","stamp":stamp},
                   "snapshot":direct["value"]})
        );
        assert!(!reply.to_string().contains("private"));
    }
    for invalid in [
        json!({"runId":"first","reqId":"elsewhere"}),
        json!({"runId":"first","schema":false}),
        json!({"runId":" first "}),
        json!({"runId":"../first"}),
    ] {
        project.write_hq(relative, &invalid);
        assert!(probe(&query).is_none());
    }
    project.write_hq(relative, &json!({"runId":"first"}));
    project.write_hq("runs/tail/status.json", &json!({"runId":"foreign"}));
    assert!(probe(&query).is_none());
    fs::remove_file(&receipt).unwrap();
    std::os::unix::fs::symlink("missing", &receipt).unwrap();
    assert!(probe(&query).is_none());
}

#[test]
fn keep_exclusions_only_stamp_ordinary_files_without_possible_keys() {
    let project = TempProject::new("keep-filter");
    let folder = project.path().join(".moru/hq/lead-inbox");
    let names: Vec<String> = (0..64).map(|i| format!("r{i}.done.json")).collect();
    for name in &names[..62] {
        project.write_hq(&format!("lead-inbox/{name}"), &json!({"summary":"private"}));
    }
    project.write_hq(
        "lead-inbox/r0.done.json",
        &json!({
            "state":"done", "checkouts":[{"runId":"run", "keepReason":"private"}]
        }),
    );
    fs::write(folder.join(&names[1]), r#"{"keepReas\u006fn":"private"}"#).unwrap();
    fs::write(folder.join(&names[2]), [0xff]).unwrap();
    std::os::unix::fs::symlink(&names[3], folder.join(&names[62])).unwrap();
    let mut payload = json!({"project":project.path(),"names":names});
    let value = read("hq-sub-run-keep-exclusions", &payload).unwrap();
    let excluded = value["value"]["excluded"].as_object().unwrap();
    assert_eq!(excluded.len(), 59);
    for name in &names[3..62] {
        let meta = fs::symlink_metadata(folder.join(name)).unwrap();
        assert_eq!(excluded[name], super::receipt_stamp(&meta).unwrap());
    }
    assert!(!value.to_string().contains("private"));
    // A same-size file at the requested path is not evidence about the
    // originally observed receipt, even if its content is identical.
    let other = fs::symlink_metadata(folder.join(&names[4])).unwrap();
    assert!(super::stamped_text(&folder.join(&names[3]), &other).is_none());
    payload["names"][1] = json!("../outside.done.json");
    assert!(read("hq-sub-run-keep-exclusions", &payload).is_none());
    payload["names"] = json!(&names[..63]);
    assert!(read("hq-sub-run-keep-exclusions", &payload).is_none());
}

#[test]
fn queued_request_binds_usage_to_one_file_without_sending_the_brief() {
    let project = TempProject::new("queued");
    let folder = project.path().join(".moru/hq/sub-requests");
    let mut query = json!({"project":project.path(),"kind":"request","key":"r",
        "requestSchema":1, "waitSchema":1});
    let queue = json!({"reqId":"r","requestedAt":"2026-12-20T01:00:00Z",
        "usageBudget":{"totalTokens":100000,"modelCalls":5},
        "contextUsage":{"originalBytes":8,"injectedBytes":8}});
    let mut request = queue.clone();
    request["schema"] = json!(1);
    request["requestingProject"] = json!(project.path());
    request["prompt"] = json!("sensitive content");
    project.write_hq("sub-requests/r.json", &request);
    let probe = |query: &Value| read("hq-sub-run-status", query);
    assert_eq!(probe(&query).unwrap()["value"]["state"], "pending");
    query["queueSchema"] = json!(1);
    let mut missing = query.clone();
    missing["key"] = json!("missing");
    assert_eq!(
        probe(&missing).unwrap()["value"],
        json!({"reqId":"missing","state":"pending"})
    );
    let meta = fs::symlink_metadata(folder.join("r.json")).unwrap();
    let stamp = super::receipt_stamp(&meta).unwrap();
    assert_eq!(
        probe(&query).unwrap(),
        json!({"value":{"queueSchema":1,"project":project.path(),"stamp":stamp,"queue":queue}})
    );
    project.write_hq("sub-requests/.r.claim", &json!({}));
    assert!(probe(&query).is_none());
    fs::remove_file(folder.join(".r.claim")).unwrap();
    project.write_hq(
        "sub-requests/r.waiting.json",
        &json!({"reqId":"r","reason":"slots_full"}),
    );
    assert_eq!(
        probe(&query).unwrap()["value"]["wait"]["reason"],
        "slots_full"
    );
    fs::remove_file(folder.join("r.waiting.json")).unwrap();
    for (field, value) in [
        ("schema", json!(true)),
        ("reqId", json!("other")),
        ("requestingProject", json!("/elsewhere")),
        ("requestedAt", json!(null)),
        ("contextUsage", json!({"originalBytes":8})),
        ("usageBudget", json!({"totalTokens":9,"modelCalls":false})),
    ] {
        let mut invalid = request.clone();
        invalid[field] = value;
        project.write_hq("sub-requests/r.json", &invalid);
        assert!(probe(&query).is_none());
    }
    fs::remove_file(folder.join("r.json")).unwrap();
    project.write_hq("sub-requests/other.json", &request);
    std::os::unix::fs::symlink("other.json", folder.join("r.json")).unwrap();
    assert!(probe(&query).is_none());
}

#[test]
fn explicit_wait_requires_opt_in_and_matching_records() {
    let project = TempProject::new("explicit-wait");
    let mut query = json!({"project":project.path(), "kind":"request", "key":"a"});
    let pending = json!({"value":{"reqId":"a","state":"pending"}});
    let request = json!({"schema":1, "reqId":"a", "prompt":"private", "contextUsage":{},
                         "usageBudget":{"modelCalls":3}});
    let waiting = json!({"reqId":"a","reason":"madang_pending"});
    project.write_hq("sub-requests/a.json", &request);
    project.write_hq("sub-requests/a.waiting.json", &waiting);
    let probe = |query: &Value| read("hq-sub-run-status", query).unwrap();
    assert_eq!(probe(&query), pending);
    query["waitSchema"] = json!(1);
    for (reason, state) in [
        ("madang_pending", "stalled"),
        ("madang_receipt_write_failed", "stalled"),
        ("madang_pending ", "pending"),
        ("💬".repeat(121).as_str(), "pending"),
    ] {
        project.write_hq(
            "sub-requests/a.waiting.json",
            &json!({"reqId":"a","reason":reason,"detail":"한".repeat(501)}),
        );
        assert_eq!(
            probe(&query),
            json!({"value":{"waitSchema":1, "project":project.path(), "wait":{
                "reqId":"a", "state":state, "reason":reason.chars().take(120).collect::<String>(),
                "detail":"한".repeat(500), "contextUsage":{}, "usageBudget":{"modelCalls":3}
            }}})
        );
    }
    for bad in [
        json!({"reqId":"other","reason":"blocked"}),
        json!({"reqId":"a","reason":""}),
        json!({"reqId":"a","reason":false}),
        json!({"reqId":"a","reason":"blocked","schema":true}),
    ] {
        project.write_hq("sub-requests/a.waiting.json", &bad);
        assert_eq!(probe(&query), pending);
    }
    project.write_hq("sub-requests/a.waiting.json", &waiting);
    for bad in [
        json!({"reqId":"other"}),
        json!({"reqId":"a","usageBudget":5}),
        json!({"reqId":"a","schema":2}),
    ] {
        project.write_hq("sub-requests/a.json", &bad);
        assert_eq!(probe(&query), pending);
    }
    project.write_hq("sub-requests/a.json", &request);
    project.write_hq("sub-requests/.a.claim", &json!({}));
    assert_eq!(probe(&query), pending);
    project.write_hq("sub-requests/a.failed.json", &json!({"error":"cap"}));
    assert_eq!(probe(&query)["value"]["state"], "refused");
    project.write_hq("sub-requests/a.processed.json", &json!({"runId":"r"}));
    project.write_hq(
        "runs/r/status.json",
        &json!({"runId":"r","state":"running"}),
    );
    assert_eq!(probe(&query)["value"]["state"], "running");
}

#[test]
fn accepted_requires_a_bound_receipt_and_no_status_failure_or_archive() {
    let project = TempProject::new("accepted");
    let mut query = json!({"project":project.path(), "kind":"request", "key":"a"});
    let probe = |q: &Value| read("hq-sub-run-status", q);
    let relative = "sub-requests/a.processed.json";
    let path = project.path().join(".moru/hq").join(relative);
    project.write_hq(relative, &json!({"runId":"r"}));
    assert!(probe(&query).is_none());
    query["acceptedSchema"] = json!(1);
    for receipt in [
        json!({"runId":"r"}),
        json!({"runId":"r","schema":1,"reqId":"a","message":"private"}),
    ] {
        project.write_hq(relative, &receipt);
        let stamp = super::receipt_stamp(&fs::symlink_metadata(&path).unwrap()).unwrap();
        assert_eq!(
            probe(&query).unwrap()["value"],
            json!({"acceptedSchema":1, "project":project.path(), "receipt":{"runId":"r","stamp":stamp},
                   "accepted":{"reqId":"a","runId":"r","state":"accepted"}})
        );
    }
    for invalid in [
        json!({"runId":"r","reqId":"other"}),
        json!({"runId":"r","schema":true}),
        json!({"runId":"../r"}),
    ] {
        project.write_hq(relative, &invalid);
        assert!(probe(&query).is_none());
    }
    project.write_hq(relative, &json!({"runId":"r"}));
    let root = project.path().join(".moru/hq");
    let archive = root.join("archive/index.json");
    project.write_hq("archive/index.json", &json!({}));
    assert!(probe(&query).is_none());
    fs::remove_file(archive).unwrap();
    let status = root.join("runs/r/status.json");
    fs::create_dir_all(status.parent().unwrap()).unwrap();
    std::os::unix::fs::symlink("absent", &status).unwrap();
    assert!(probe(&query).is_none());
    fs::remove_file(status).unwrap();
    project.write_hq("sub-requests/a.failed.json", &json!({"error":"cap"}));
    assert!(probe(&query).is_none());
    project.write_hq(
        "runs/r/status.json",
        &json!({"runId":"r","state":"running"}),
    );
    assert_eq!(probe(&query).unwrap()["value"]["state"], "running");
}

#[test]
fn usage_pause_preserves_field_order_and_permission_precedence() {
    let project = TempProject::new("usage-pause");
    project.write_hq("runs/first/status.json", &json!({"continuedBy":"tail"}));
    project.write_hq("sub-requests/a.processed.json", &json!({"runId":"first"}));
    let query = json!({"project":project.path(), "kind":"request", "key":"a"});
    let automatic = "automatic continuation in the same session with a fresh usage budget";
    for (state, pause, waiting) in [
        ("paused", json!(true), Some(automatic)),
        ("paused", json!("leader"), Some(automatic)),
        ("paused", json!([]), None),
        ("stopped", json!(true), None),
        (
            "stopped",
            json!("leader"),
            Some("the leader to decide whether to continue this session"),
        ),
        (
            "permission_needed",
            json!("leader"),
            Some("the CEO's answer in the CEO Room; the run goes on by itself once answered"),
        ),
    ] {
        project.write_hq(
            "runs/tail/status.json",
            &json!({
                "runId":"tail", "state":state, "usagePause":pause, "budgetState":"exceeded",
                "usageBudget":{"calls":23}, "contextUsage":{}, "budget":null,
                "usageSummary":"요약", "usage":{"tokens":2},
            }),
        );
        let reply = read("hq-sub-run-status", &query).unwrap();
        let row = reply["value"].as_object().unwrap();
        assert_eq!(row.get("waitingFor").and_then(Value::as_str), waiting);
        assert_eq!(row.contains_key("waitingFor"), waiting.is_some());
        assert!(!row.contains_key("usagePause"));
        assert_eq!(row["usage"]["tokens"], 2);
        assert_eq!(row["firstRunId"], "first");
        assert_eq!(
            row.keys()
                .skip(9)
                .take(7)
                .map(String::as_str)
                .collect::<Vec<_>>(),
            [
                "usage",
                "usageSummary",
                "budget",
                "contextUsage",
                "usageBudget",
                "budgetState",
                "firstRunId"
            ]
        );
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
    assert_eq!(
        result,
        Some(json!({"value": ["hqrun-1", "subreq-2", "subreq-6"]}))
    );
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

#[test]
fn inbox_show_only_reads_one_open_request_for_its_session() {
    let project = TempProject::new("show");
    let op = "hq-sub-run-inbox-show";
    let query = json!({"project": project.path(), "itemId": "a", "session": "lead"});
    let body = "본문".repeat(200);
    project.write_hq(
        "lead-inbox/a.json",
        &json!({"id":"a", "source":"direct", "request":body}),
    );
    project.write_hq("lead-inbox/.a.hq.json", &json!({"sessionId":"lead"}));
    // Parsing even one unrelated, damaged file would decline the probe.
    fs::write(project.path().join(".moru/hq/lead-inbox/b.json"), "{").unwrap();
    let expected = json!({"value":{"id":"a","title":null,"request":body,"createdAt":null}});
    assert_eq!(read(op, &query), Some(expected.clone()));
    let mut other = query.clone();
    other["session"] = json!("other");
    assert_eq!(read(op, &other), None);
    other["session"] = Value::Null;
    assert_eq!(read(op, &other), Some(expected));
    for invalid in ["../a", " a ", "missing"] {
        other["itemId"] = json!(invalid);
        assert_eq!(read(op, &other), None);
    }
    project.write_hq("lead-inbox/a.json", &json!({"id":" a "}));
    assert_eq!(read(op, &query), None);
    project.write_hq("lead-inbox/a.json", &json!({"id":"a"}));
    project.write_hq("lead-inbox/a.done.json", &json!({"id":"a.done"}));
    assert_eq!(read(op, &query), None);
    other["itemId"] = json!("a.done");
    assert_eq!(read(op, &other), None);
}

#[test]
fn compact_inbox_filters_before_truncating_at_python_codepoints() {
    let project = TempProject::new("compact");
    let body = format!("{} \n🙂", "한".repeat(159));
    let request = format!("[티켓 서브런 시작됨] note\n\n{body}");
    project.write_hq("lead-inbox/a.json", &json!({"id":"a","request":request}));
    project.write_hq("lead-inbox/b.json", &json!({"id":"b","request":"hidden"}));
    project.write_hq("lead-inbox/.b.hq.json", &json!({"sessionId":"other"}));
    project.write_hq(
        "lead-inbox/c.json",
        &json!({"id":"c","request":"[티켓 서브런 시작됨]"}),
    );
    project.write_hq(
        "lead-inbox/d.json",
        &json!({"id":"d","request":"🙂".repeat(160)}),
    );
    let mut query = json!({"project":project.path(), "session":"leader","compact":true});
    let result = read("hq-sub-run-inbox", &query).unwrap();
    let items = result["value"].as_array().unwrap();
    assert_eq!(items.len(), 3);
    assert!(items.iter().all(|item| item.get("request").is_none()));
    assert_eq!(items[0]["preview"], format!("{}…", "한".repeat(159)));
    assert_eq!(items[0]["chars"], 162);
    assert_eq!(items[0]["ticketStarted"], true);
    assert_eq!(items[1]["chars"], 0);
    assert_eq!(items[2]["preview"], "🙂".repeat(160));
    query["compact"] = json!(false);
    assert_eq!(
        read("hq-sub-run-inbox", &query).unwrap()["value"][0]["request"],
        request
    );
}
