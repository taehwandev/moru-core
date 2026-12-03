//! owner: unit tests for native skill backlog summary.
//! allowed imports: parent SkillBacklog, OverheadStamp, std temp fs, JSON.
//! forbidden imports: production state paths, network, subprocesses.
//! callers/tests: skill_backlog.rs cfg(test) module.
//! verification: empty/missing roots, oldest tie-breaks, naive/future/unsafe IDs.
use super::*;
use std::sync::atomic::{AtomicUsize, Ordering};

static COUNTER: AtomicUsize = AtomicUsize::new(0);

fn temp_root() -> PathBuf {
    let id = COUNTER.fetch_add(1, Ordering::Relaxed);
    let root = std::env::temp_dir().join(format!(
        "moru-skill-backlog-test-{}-{id}",
        std::process::id()
    ));
    let _ = fs::remove_dir_all(&root);
    for stage in ["observations", "review-queue", "staged"] {
        fs::create_dir_all(root.join("skill-learning").join(stage)).unwrap();
    }
    root
}

fn write_record(root: &Path, stage: &str, name: &str, body: &str) {
    fs::write(
        root.join("skill-learning")
            .join(stage)
            .join(format!("{name}.json")),
        body,
    )
    .unwrap();
}

#[test]
fn empty_and_missing_roots_report_zero_waiting() {
    let root = temp_root();
    let now = OverheadStamp::parse("2026-12-03T12:00:00+00:00")
        .unwrap()
        .unwrap()
        .ticks();
    let summary = SkillBacklog::summary_at(&root, now).unwrap();
    assert_eq!(summary["waiting"], 0);
    assert!(summary["oldest_age_days"].is_null());
    assert_eq!(summary["oldest_candidate"], "");

    let missing = root.join("nothing-here");
    let missing_summary = SkillBacklog::summary_at(&missing, now).unwrap();
    assert_eq!(missing_summary["observed"], 0);
    assert_eq!(missing_summary["waiting"], 0);
    let _ = fs::remove_dir_all(&root);
}

#[test]
fn oldest_wins_across_stages_and_review_queue_wins_ties() {
    let root = temp_root();
    let now = OverheadStamp::parse("2026-12-03T12:00:00+00:00")
        .unwrap()
        .unwrap()
        .ticks();
    let old = "a".repeat(16);
    let newer = "b".repeat(16);
    write_record(
        &root,
        "review-queue",
        &newer,
        &json!({"candidate_id": newer, "queued_at": "2026-11-30T12:00:00+00:00"}).to_string(),
    );
    write_record(
        &root,
        "staged",
        &old,
        &json!({
            "candidate_id": old,
            "queued_at": "2026-11-08T12:00:00+00:00",
            "reviewed_at": "2026-12-02T12:00:00+00:00"
        })
        .to_string(),
    );
    let summary = SkillBacklog::summary_at(&root, now).unwrap();
    assert_eq!(summary["queued"], 1);
    assert_eq!(summary["staged"], 1);
    assert_eq!(summary["waiting"], 2);
    assert_eq!(summary["oldest_age_days"], 25);
    assert_eq!(summary["oldest_candidate"], old);
    let _ = fs::remove_dir_all(&root);
}

#[test]
fn unusable_naive_unsafe_and_future_records_match_reference() {
    let root = temp_root();
    let now = OverheadStamp::parse("2026-12-03T12:00:00+00:00")
        .unwrap()
        .unwrap()
        .ticks();
    write_record(&root, "observations", "broken", "{not json");
    write_record(&root, "review-queue", "broken", "{not json");
    write_record(
        &root,
        "review-queue",
        "wrong",
        &json!({"queued_at": 12345}).to_string(),
    );
    write_record(
        &root,
        "review-queue",
        "bad-date",
        &json!({"queued_at": "the day before"}).to_string(),
    );
    write_record(
        &root,
        "review-queue",
        "naive",
        &json!({"candidate_id": "../../etc/passwd", "queued_at": "2026-11-29T12:00:00"})
            .to_string(),
    );
    write_record(
        &root,
        "staged",
        "future",
        &json!({"candidate_id": "0".repeat(16), "queued_at": "2026-12-08T12:00:00+00:00"})
            .to_string(),
    );
    let summary = SkillBacklog::summary_at(&root, now).unwrap();
    assert_eq!(summary["observed"], 1);
    assert_eq!(summary["queued"], 4);
    assert_eq!(summary["staged"], 1);
    assert_eq!(summary["waiting"], 5);
    assert_eq!(summary["oldest_age_days"], 4);
    assert_eq!(summary["oldest_candidate"], "");
    let _ = fs::remove_dir_all(&root);
}
