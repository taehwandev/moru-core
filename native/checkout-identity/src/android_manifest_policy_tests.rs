use super::AndroidManifestPolicy;
use serde_json::json;

#[test]
fn delegation_policy_guards_native_admission_reentry_and_missing_manifest() {
    let allow = AndroidManifestPolicy::probe(
        "android-manifest-delegation-policy",
        &json!({
            "mode": "try_native",
            "backend": "auto",
            "pointer_resolved": "/repo/moru",
            "script_root": "/repo/moru",
            "native_exists": true,
            "is_package": false,
        }),
    )
    .expect("allow");
    assert_eq!(allow["delegate"], true);

    let force_py = AndroidManifestPolicy::probe(
        "android-manifest-delegation-policy",
        &json!({
            "mode": "try_native",
            "backend": "python",
            "pointer_resolved": "/repo/moru",
            "script_root": "/repo/moru",
            "native_exists": true,
            "is_package": false,
        }),
    )
    .expect("force py");
    assert_eq!(force_py["delegate"], false);

    let other_checkout = AndroidManifestPolicy::probe(
        "android-manifest-delegation-policy",
        &json!({
            "mode": "try_native",
            "backend": null,
            "pointer_resolved": "/repo/main",
            "script_root": "/repo/worktree",
            "native_exists": true,
            "is_package": false,
        }),
    )
    .expect("other checkout");
    assert_eq!(other_checkout["delegate"], false);

    let defer_rc = AndroidManifestPolicy::probe(
        "android-manifest-delegation-policy",
        &json!({"mode": "child_status", "returncode": 125}),
    )
    .expect("defer rc");
    assert_eq!(defer_rc["accepted"], false);
    assert_eq!(defer_rc["exit_code"], json!(null));

    let reentry = AndroidManifestPolicy::probe(
        "android-manifest-delegation-policy",
        &json!({
            "mode": "entry_guard",
            "native_attempt": "1",
            "manifest_exists": true,
            "manifest_path": "/repo/manifest.md",
        }),
    )
    .expect("reentry");
    assert_eq!(reentry["action"], "defer_fallback");
    assert_eq!(reentry["exit_code"], 125);

    let missing = AndroidManifestPolicy::probe(
        "android-manifest-delegation-policy",
        &json!({
            "mode": "entry_guard",
            "native_attempt": null,
            "manifest_exists": false,
            "manifest_path": "/repo/manifest.md",
        }),
    )
    .expect("missing");
    assert_eq!(missing["action"], "missing_manifest");
    assert_eq!(missing["exit_code"], 1);
    assert_eq!(missing["stderr"], "missing manifest: /repo/manifest.md\n");
}

#[test]
fn filter_policy_matches_relevance_and_backtick_candidate_rules() {
    let filtered = AndroidManifestPolicy::probe(
        "android-manifest-filter-policy",
        &json!({
            "mode": "filter_relevant",
            "paths": [
                "SKILL.md", "a/README.md", "a/references/code.kt", "docs/guide.png",
                "x/skills.schema.json", "references/root.kt", "readme.md", "x/docs/a.md", "code.kt"
            ]
        }),
    )
    .expect("filtered");
    assert_eq!(
        filtered["relevant"],
        json!([
            "SKILL.md",
            "a/README.md",
            "a/references/code.kt",
            "docs/guide.png",
            "x/skills.schema.json"
        ])
    );
    assert_eq!(filtered["excluded_count"], 4);

    let extracted = AndroidManifestPolicy::probe(
        "android-manifest-filter-policy",
        &json!({
            "mode": "extract_doc_candidates",
            "text": "``foo.md` `a.md``b.json` `/abs.md` `bad\0.md` `code.kt` `unclosed.md"
        }),
    )
    .expect("extracted");
    assert_eq!(extracted["candidates"], json!(["a.md", "b.json", "foo.md"]));
}

#[test]
fn drift_report_projects_missing_snapshots_drift_and_clean_pass() {
    let report = AndroidManifestPolicy::probe(
        "android-manifest-drift-report",
        &json!({
            "sources": [
                {
                    "name": "android",
                    "source_root": "/tmp/missing-snap",
                    "exists": false,
                    "commit": "unknown",
                    "actual": [],
                    "listed": [],
                },
                {
                    "name": "compose",
                    "source_root": "/tmp/compose",
                    "exists": true,
                    "commit": "abc123",
                    "actual": ["README.md", "docs/a.md", "docs/z.png"],
                    "listed": ["README.md", "notes.md"],
                },
            ]
        }),
    )
    .expect("report");
    assert_eq!(report["failed"], true);
    assert_eq!(report["exit_code"], 1);
    assert_eq!(
        report["stderr_lines"],
        json!(["[android] missing source snapshot: /tmp/missing-snap"])
    );
    assert_eq!(
        report["stdout_lines"],
        json!([
            "[compose] commit=abc123 actual=3 listed=2 missing=2 stale=1",
            "missing:",
            "- docs/a.md",
            "- docs/z.png",
            "stale:",
            "- notes.md",
        ])
    );

    let clean = AndroidManifestPolicy::probe(
        "android-manifest-drift-report",
        &json!({
            "sources": [{
                "name": "chrisbanes",
                "source_root": "/tmp/chrisbanes",
                "exists": true,
                "commit": "def456",
                "actual": ["SKILL.md"],
                "listed": ["SKILL.md"],
            }]
        }),
    )
    .expect("clean");
    assert_eq!(clean["failed"], false);
    assert_eq!(clean["exit_code"], 0);
    assert_eq!(
        clean["stdout_lines"],
        json!(["[chrisbanes] commit=def456 actual=1 listed=1 missing=0 stale=0"])
    );
}
