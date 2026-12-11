use super::*;

const CANDIDATE: &str = "bc64e40107abbfa3";
const OBSERVATION: &str = "369f38216b9620cc";

fn record() -> Record {
    Record {
        schema_version: 1,
        privacy: "safe_slugs_and_opaque_ids_only".into(),
        status: "observed".into(),
        observation_id: OBSERVATION.into(),
        candidate_id: CANDIDATE.into(),
        skill_id: "verification_policy".into(),
        signal: "missing_rule".into(),
        occurrence_key: "0123456789abcdef".into(),
        candidate_order: 1,
        created_at: "2026-12-02T00:00:00+00:00".into(),
        gap_type: "aa".into(),
    }
}

#[test]
fn canonical_matches_python_ids_and_refuses_legacy() {
    let mut row = record();
    let signals = vec![row.signal.clone()];
    assert!(row.canonical(OBSERVATION, &signals));
    assert!(!row.canonical(CANDIDATE, &signals));
    row.skill_id = "other_skill".into();
    assert!(!row.canonical(OBSERVATION, &signals));
    row = record();
    row.signal = "custom_evidence_binding".into();
    assert!(!row.canonical(OBSERVATION, &signals));
}

#[test]
fn stable_groups_rank_by_timestamp_but_latest_gaps_by_order() {
    let mut rows = vec![record(), record(), record()];
    rows[1].candidate_id = "0000000000000000".into();
    rows[2].candidate_order = 3;
    rows[2].created_at = "2026-12-01T00:00:00+00:00".into();
    rows[2].gap_type = "zz".into();
    let groups = grouped(&rows).unwrap();
    assert_eq!(groups[0][0], CANDIDATE);
    assert_eq!(groups[0][4], rows[2].created_at);
    assert_eq!(groups[0][6], json!(["aa", "zz"]));
    assert_eq!(groups[0][7], json!(["zz"]));
}

#[test]
fn distinct_counts_are_not_file_counts_and_order_never_wraps() {
    let mut rows = vec![record(), record()];
    let mut batch = Batch {
        ids: Vec::new(),
        directory: PathBuf::new(),
        signals: Vec::new(),
        query: json!(CANDIDATE),
    };
    assert_eq!(
        project("skill-history-count", &rows, &batch),
        Some(json!(1))
    );
    assert_eq!(
        project("skill-history-order", &rows, &batch),
        Some(json!(2))
    );
    rows[1].candidate_order = u64::MAX;
    assert_eq!(project("skill-history-order", &rows, &batch), None);
    batch.query = json!(rows[0].occurrence_key);
    assert_eq!(
        project("skill-history-first", &rows, &batch),
        Some(json!([0]))
    );
    assert_eq!(
        project("skill-history-current", &rows, &batch),
        Some(json!([0, 1]))
    );
    batch.query = json!([CANDIDATE]);
    assert_eq!(
        project("skill-history-expired", &rows, &batch),
        Some(json!([0, 1]))
    );
    batch.query = Value::Null;
    assert_eq!(
        project("skill-history-retained", &rows, &batch),
        Some(json!({(CANDIDATE): 2}))
    );
}
