use super::ReactRnManifestPolicy;
use serde_json::json;

#[test]
fn delegation_policy_guards_offline_exec_and_remote_head_parsing() {
    let allow = ReactRnManifestPolicy::probe(
        "react-rn-manifest-delegation-policy",
        &json!({
            "mode": "exec_native",
            "backend": "auto",
            "argv_is_none": true,
            "remote_check": false,
            "direct_entry": true,
            "bound_root_is_abs": true,
            "bound_root_resolved": "/repo/moru",
            "script_root": "/repo/moru",
            "native_executable": true,
        }),
    )
    .expect("allow");
    assert_eq!(allow["delegate"], true);

    let remote_blocked = ReactRnManifestPolicy::probe(
        "react-rn-manifest-delegation-policy",
        &json!({
            "mode": "exec_native",
            "backend": "auto",
            "argv_is_none": true,
            "remote_check": true,
            "direct_entry": true,
            "bound_root_is_abs": true,
            "bound_root_resolved": "/repo/moru",
            "script_root": "/repo/moru",
            "native_executable": true,
        }),
    )
    .expect("remote blocked");
    assert_eq!(remote_blocked["delegate"], false);

    let good_sha = "a".repeat(40);
    let parsed = ReactRnManifestPolicy::probe(
        "react-rn-manifest-delegation-policy",
        &json!({
            "mode": "parse_remote_head",
            "returncode": 0,
            "stdout": format!("{good_sha}\tHEAD\n"),
        }),
    )
    .expect("parsed");
    assert_eq!(parsed["head"], good_sha);

    let bad_sha = ReactRnManifestPolicy::probe(
        "react-rn-manifest-delegation-policy",
        &json!({
            "mode": "parse_remote_head",
            "returncode": 0,
            "stdout": format!("{}\tHEAD\n", "A".repeat(40)),
        }),
    )
    .expect("bad sha");
    assert_eq!(bad_sha["head"], json!(null));
}

#[test]
fn provenance_policy_validates_repositories_and_source_hash_diff() {
    let sha = "b".repeat(40);
    let ok_repos = ReactRnManifestPolicy::probe(
        "react-rn-manifest-provenance-policy",
        &json!({
            "mode": "repositories",
            "repositories": {
                "vercel": {
                    "url": "https://github.com/vercel-labs/agent-skills",
                    "commit": sha,
                    "provenance": "content_verified",
                    "verified_at": "2026-04-01",
                },
                "callstack": {
                    "url": "https://github.com/callstackincubator/agent-skills",
                    "commit": "unknown",
                    "provenance": "unpinned",
                    "verified_at": "2026-04-01",
                },
            }
        }),
    )
    .expect("ok repos");
    assert_eq!(ok_repos["valid"], true);
    assert_eq!(ok_repos["failures"], json!([]));

    let bad_repos = ReactRnManifestPolicy::probe(
        "react-rn-manifest-provenance-policy",
        &json!({
            "mode": "repositories",
            "repositories": {
                "bare": "https://example.test/repo",
                "bad": {
                    "url": "git@example.test:repo.git",
                    "commit": "short",
                    "provenance": "content_verified",
                    "verified_at": "   ",
                },
            }
        }),
    )
    .expect("bad repos");
    assert_eq!(bad_repos["valid"], false);
    assert_eq!(bad_repos["failures"].as_array().unwrap().len(), 4);

    let diff = ReactRnManifestPolicy::probe(
        "react-rn-manifest-provenance-policy",
        &json!({
            "mode": "source_diff",
            "expected": {"a/SKILL.md": "111", "b/SKILL.md": "222"},
            "actual": {"b/SKILL.md": "999", "c/SKILL.md": "333"},
        }),
    )
    .expect("diff");
    assert_eq!(diff["valid"], false);
    assert_eq!(
        diff["failures"],
        json!([
            "missing source skill: a/SKILL.md",
            "unexpected source skill: c/SKILL.md",
            "source skill hash changed: b/SKILL.md",
        ])
    );
}

#[test]
fn report_policy_projects_remote_outcomes_and_final_summary() {
    let pin = "c".repeat(40);
    let moved = "d".repeat(40);
    let remote = ReactRnManifestPolicy::probe(
        "react-rn-manifest-report-policy",
        &json!({
            "mode": "remote_outcome",
            "observations": [
                {"provider": "vercel", "is_object": true, "url": "https://v", "commit": pin, "remote_head": pin},
                {"provider": "expo", "is_object": true, "url": "https://e", "commit": pin, "remote_head": moved},
                {"provider": "callstack", "is_object": true, "url": "https://c", "commit": "unknown", "remote_head": null},
                {"provider": "a_bad", "is_object": true, "url": "https://a", "commit": pin, "remote_head": null},
            ]
        }),
    )
    .expect("remote");
    assert_eq!(remote["failures"].as_array().unwrap().len(), 2);
    assert_eq!(remote["stdout_lines"].as_array().unwrap().len(), 2);
    assert!(remote["stdout_lines"][0]
        .as_str()
        .unwrap()
        .starts_with("MOVED: expo"));
    assert!(remote["stdout_lines"][1]
        .as_str()
        .unwrap()
        .starts_with("CURRENT: vercel"));

    let ok_final = ReactRnManifestPolicy::probe(
        "react-rn-manifest-report-policy",
        &json!({
            "mode": "final_report",
            "failures": [],
            "total_skills": 41,
            "installable_skills": 32,
        }),
    )
    .expect("ok final");
    assert_eq!(ok_final["exit_code"], 0);
    assert_eq!(
        ok_final["stdout_lines"],
        json!(["OK: React/RN external skill manifest covers 41 SKILL.md files (32 installable, 9 nested)"])
    );

    let fail_final = ReactRnManifestPolicy::probe(
        "react-rn-manifest-report-policy",
        &json!({
            "mode": "final_report",
            "failures": ["bad"],
            "total_skills": 41,
            "installable_skills": 32,
        }),
    )
    .expect("fail final");
    assert_eq!(fail_final["exit_code"], 1);
    assert_eq!(fail_final["stdout_lines"], json!(["FAIL: bad"]));
}
