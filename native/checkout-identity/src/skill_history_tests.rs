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
    let (groups, below) = grouped(&rows, None).unwrap();
    assert!(below.is_empty());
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

const CURRENT: &str = "skill-history-current";
const OTHER: &str = "f15795ad39a0fd00";

fn fixture(test: impl FnOnce(&Path, Value)) {
    let root = std::env::temp_dir().canonicalize().unwrap().join(format!(
        "moru-current-{}-{:?}",
        std::process::id(),
        std::thread::current().id()
    ));
    fs::create_dir(&root).unwrap();
    let dir = root.join("skill-learning/observations");
    fs::create_dir_all(&dir).unwrap();
    for (id, key) in [
        (OBSERVATION, "0123456789abcdef"),
        (OTHER, "1123456789abcdef"),
    ] {
        let row = json!({
            "schema_version":1, "privacy":"safe_slugs_and_opaque_ids_only", "status":"observed",
            "observation_id":id, "candidate_id":CANDIDATE, "skill_id":"verification_policy",
            "signal":"missing_rule", "occurrence_key":key, "candidate_order":1, "created_at":""
        });
        fs::write(dir.join(format!("{id}.json")), row.to_string()).unwrap();
    }
    test(
        &dir,
        json!({"directory":dir,"ids":[OTHER,OBSERVATION],
        "signals":["missing_rule"],"query":"0123456789abcdef"}),
    );
    fs::remove_dir_all(root).unwrap();
}

#[test]
fn current_returns_source_ordinal_and_distinct_candidate_count_only() {
    fixture(|_, input| {
        let result = read(CURRENT, &input).unwrap();
        assert_eq!(result["value"]["current"], json!([[1, 2]]));
        assert_eq!(result["value"]["snapshot"].as_str().unwrap().len(), 64);
        assert!(!result.to_string().contains("missing_rule"));
        assert_eq!(
            read("skill-history-first", &input),
            Some(json!({"value":[1]}))
        );
    });
}

#[test]
fn unrelated_history_has_no_current_counts() {
    fixture(|_, mut input| {
        input["query"] = json!("ffffffffffffffff");
        assert_eq!(read(CURRENT, &input), Some(json!({"value":[]})));
    });
}

#[test]
fn reordered_inventory_changes_snapshot_and_ordinal() {
    fixture(|_, mut input| {
        let before = read(CURRENT, &input).unwrap();
        input["ids"] = json!([OBSERVATION, OTHER]);
        let after = read(CURRENT, &input).unwrap();
        assert_eq!(after["value"]["current"], json!([[0, 2]]));
        assert_ne!(before["value"]["snapshot"], after["value"]["snapshot"]);
    });
}

#[test]
fn snapshot_tracks_an_in_place_change_outside_current_selection() {
    fixture(|dir, input| {
        let before = read(CURRENT, &input).unwrap();
        let path = dir.join(format!("{OTHER}.json"));
        let text = fs::read_to_string(&path).unwrap();
        fs::write(path, text + "\n").unwrap();
        let after = read(CURRENT, &input).unwrap();
        assert_ne!(before["value"]["snapshot"], after["value"]["snapshot"]);
    });
}

#[test]
fn malformed_history_declines_even_if_matching_row_is_valid() {
    fixture(|dir, input| {
        fs::write(dir.join(format!("{OTHER}.json")), "{}").unwrap();
        assert!(read(CURRENT, &input).is_none());
    });
}

#[test]
fn replacement_link_never_supplies_a_count() {
    fixture(|dir, input| {
        let path = dir.join(format!("{OTHER}.json"));
        fs::rename(&path, dir.join("alias")).unwrap();
        std::os::unix::fs::symlink("alias", path).unwrap();
        assert!(read(CURRENT, &input).is_none());
    });
}

#[test]
fn repeated_input_ids_cannot_inflate_counts() {
    fixture(|_, mut input| {
        input["ids"] = json!([OBSERVATION, OBSERVATION]);
        assert!(read(CURRENT, &input).is_none());
    });
}

#[test]
fn non_opaque_queries_decline_instead_of_selecting_nothing() {
    fixture(|_, mut input| {
        input["query"] = json!("raw run");
        assert!(read(CURRENT, &input).is_none());
    });
}

#[test]
fn candidates_count_distinct_occurrences_independently() {
    let mut rows = vec![record(), record(), record(), record()];
    rows[1].candidate_id = "0000000000000000".into();
    rows[2].occurrence_key = "1111111111111111".into();
    assert_eq!(
        current_counts(&rows, &[json!(0), json!(1)]),
        Some(vec![(0, 2), (1, 1)])
    );
}

#[test]
fn invalid_source_ordinals_decline() {
    for index in [json!(1), json!(true), json!(-1)] {
        assert!(current_counts(&[record()], &[index]).is_none());
    }
}

#[test]
fn current_selection_retains_every_skill_for_the_checked_occurrence() {
    fixture(|dir, mut input| {
        // A second skill from the same occurrence, with Python-derived IDs.
        let extra = "f9b7dd42cb5c1285";
        let text = fs::read_to_string(dir.join(format!("{OBSERVATION}.json"))).unwrap();
        let mut row: Value = serde_json::from_str(&text).unwrap();
        row["skill_id"] = json!("testing");
        row["candidate_id"] = json!("4b707bff840707f4");
        row["observation_id"] = json!(extra);
        fs::write(dir.join(format!("{extra}.json")), row.to_string()).unwrap();
        input["ids"] = json!([extra, OTHER, OBSERVATION]);
        let reply = read(CURRENT, &input).unwrap();
        assert_eq!(reply["value"]["current"], json!([[0, 1], [2, 2]]));
        assert_eq!(reply["value"].as_object().unwrap().len(), 2);
        assert!(!reply.to_string().contains("testing"));
    });
}

#[test]
fn current_selector_cannot_take_a_caller_supplied_skill_verdict() {
    fixture(|_, mut input| {
        input["skills_checked"] = json!(["verification_policy"]);
        assert!(read(CURRENT, &input).is_none());
    });
}

fn assert_current_declines_change(field: &str, value: Value) {
    fixture(|dir, input| {
        let path = dir.join(format!("{OBSERVATION}.json"));
        let mut row: Value = serde_json::from_str(&fs::read_to_string(&path).unwrap()).unwrap();
        row[field] = value;
        fs::write(path, row.to_string()).unwrap();
        assert!(read(CURRENT, &input).is_none(), "{field}");
    });
}

#[test]
fn current_record_requires_observed_status() {
    assert_current_declines_change("status", json!("review_ready"));
}

#[test]
fn current_record_requires_the_content_free_privacy_marker() {
    assert_current_declines_change("privacy", json!("unknown"));
}

#[test]
fn boolean_schema_version_cannot_confirm_a_current_record() {
    assert_current_declines_change("schema_version", json!(true));
}

#[test]
fn an_observation_cannot_be_rebound_to_another_occurrence() {
    assert_current_declines_change("occurrence_key", json!("1123456789abcdef"));
}

#[test]
fn a_candidate_id_cannot_replace_the_observation_identity() {
    assert_current_declines_change("observation_id", json!(CANDIDATE));
}

#[test]
fn an_unrelated_skill_cannot_reuse_another_candidate() {
    assert_current_declines_change("skill_id", json!("testing"));
}

#[test]
fn legacy_signal_aliases_cannot_confirm_current_evidence() {
    assert_current_declines_change("signal", json!("stale_cache_path_ids"));
}

#[test]
fn malformed_gap_types_defer_the_whole_followup_selection() {
    assert_current_declines_change("gap_type", json!("../escape"));
}

const CURATE: &str = "skill-history-curate";

fn curation_fixture(test: impl FnOnce(&Path, Value)) {
    fixture(|dir, mut input| {
        for (index, id) in [OTHER, OBSERVATION].iter().enumerate() {
            let path = dir.join(format!("{id}.json"));
            let mut row: Value = serde_json::from_str(&fs::read_to_string(&path).unwrap()).unwrap();
            row["created_at"] = json!(record().created_at);
            row["candidate_order"] = json!(index + 1);
            row["gap_type"] = json!(if index == 0 { "aa" } else { "zz" });
            fs::write(path, row.to_string()).unwrap();
        }
        input["query"] = json!(2);
        test(dir, input);
    });
}

#[test]
fn curation_accepts_the_threshold_and_returns_latest_first() {
    curation_fixture(|_, input| {
        let reply = read(CURATE, &input).unwrap();
        let utc = record().created_at;
        assert_eq!(
            reply["value"],
            json!({
                "eligible":[[CANDIDATE,"verification_policy","missing_rule",2,utc,utc,["zz","aa"],1]],
                "below":[], "queued":0
            })
        );
    });
}

#[test]
fn curation_returns_only_counts_for_ineligible_groups() {
    curation_fixture(|_, mut input| {
        input["query"] = json!(3);
        assert_eq!(
            read(CURATE, &input),
            Some(json!({
                "value":{"eligible":[],"below":[2],"queued":0}
            }))
        );
    });
}

#[test]
fn old_curator_keeps_separate_sorted_gaps_and_latest_list() {
    curation_fixture(|_, mut input| {
        input["query"] = Value::Null;
        let reply = read(CURATE, &input).unwrap();
        let group = &reply["value"]["groups"][0];
        assert_eq!(group[6], json!(["aa", "zz"]));
        assert_eq!(group[7], json!(["zz"]));
        assert!(reply["value"].get("eligible").is_none());
    });
}

#[test]
fn curation_declines_non_integer_and_unbounded_thresholds() {
    curation_fixture(|_, mut input| {
        for query in [
            json!(0),
            json!(1025),
            json!(-1),
            json!(true),
            json!("2"),
            json!(2.5),
        ] {
            input["query"] = query;
            assert!(read(CURATE, &input).is_none());
        }
    });
}

#[test]
fn curation_counts_existing_queue_json_files_only() {
    curation_fixture(|dir, input| {
        let queue = dir.parent().unwrap().join("review-queue");
        fs::create_dir(&queue).unwrap();
        fs::write(queue.join("ready.json"), "{}").unwrap();
        fs::write(queue.join("ready.lock"), "").unwrap();
        assert_eq!(read(CURATE, &input).unwrap()["value"]["queued"], json!(1));
    });
}

#[test]
fn curation_declines_a_linked_queue_entry() {
    curation_fixture(|dir, input| {
        let queue = dir.parent().unwrap().join("review-queue");
        fs::create_dir(&queue).unwrap();
        std::os::unix::fs::symlink("missing", queue.join("link.json")).unwrap();
        assert!(read(CURATE, &input).is_none());
    });
}

#[test]
fn curation_still_checks_dates_of_ineligible_records() {
    fixture(|_, mut input| {
        input["query"] = json!(3);
        assert!(read(CURATE, &input).is_none());
    });
}

#[test]
fn curation_keeps_tied_latest_gaps_once_and_preserves_the_full_tail() {
    let rows: Vec<_> = [
        ("bb", 1),
        ("aa", 2),
        ("zz", 3),
        ("dd", 3),
        ("cc", 2),
        ("zz", 3),
    ]
    .into_iter()
    .map(|(gap, order)| Record {
        gap_type: gap.into(),
        candidate_order: order,
        ..record()
    })
    .collect();
    let (groups, _) = grouped(&rows, Some(2)).unwrap();
    assert_eq!(groups[0][6], json!(["dd", "zz", "aa", "bb", "cc"]));
    assert_eq!(groups[0][7], json!(2));
}

#[test]
fn curation_does_not_promote_an_old_gap_when_the_latest_is_blank() {
    let mut rows = [record(), record()];
    rows[1].candidate_order = 2;
    rows[1].gap_type.clear();
    let (groups, _) = grouped(&rows, Some(1)).unwrap();
    assert_eq!(groups[0][6], json!(["aa"]));
    assert_eq!(groups[0][7], json!(0));
}

#[test]
fn curation_keeps_first_encounter_order_across_filtered_timestamp_ties() {
    let mut rows = [record(), record(), record(), record(), record()];
    rows[0].candidate_id = "1111111111111111".into();
    rows[2].candidate_id = "0000000000000000".into();
    rows[3].candidate_id = "0000000000000000".into();
    let (groups, below) = grouped(&rows, Some(2)).unwrap();
    assert_eq!(below, vec![1]);
    assert_eq!(groups.len(), 2);
    assert_eq!(groups[0][0], CANDIDATE);
    assert_eq!(groups[1][0], "0000000000000000");
}
