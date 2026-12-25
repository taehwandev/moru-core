use super::SkillBundlePolicy;
use serde_json::json;

#[test]
fn cli_parse_covers_flags_abbreviations_help_and_errors() {
    let ok = SkillBundlePolicy::probe(
        "skill-bundle-cli-parse",
        &json!({"argv": ["--keep", "--dry"]}),
    )
    .expect("ok");
    assert_eq!(ok["status"], "ok");
    assert_eq!(ok["keep_stubs"], true);
    assert_eq!(ok["dry_run"], true);
    assert_eq!(ok["mode"], "dry_run");

    let default =
        SkillBundlePolicy::probe("skill-bundle-cli-parse", &json!({"argv": []})).expect("default");
    assert_eq!(default["mode"], "remove_sources");

    let bad = SkillBundlePolicy::probe("skill-bundle-cli-parse", &json!({"argv": ["--dry-run=1"]}))
        .expect("ignored arg");
    assert_eq!(bad["error_kind"], "ignored_argument");
    assert_eq!(bad["error_detail"], "--dry-run");

    let extra = SkillBundlePolicy::probe(
        "skill-bundle-cli-parse",
        &json!({"argv": ["--", "--dry-run"]}),
    )
    .expect("unrecognized");
    assert_eq!(extra["error_kind"], "unrecognized_arguments");
}

#[test]
fn validate_plan_enforces_source_paths_body_preservation_and_frontmatter() {
    let sources = SkillBundlePolicy::probe(
        "skill-bundle-validate-plan",
        &json!({
            "mode": "source_paths",
            "sources": [
                "common/testing.md",
                "platforms/android/ui.md",
                "workflows/README.md",
                "common/../escape.md",
                "common/skills/foo/SKILL.md",
                "docs/nested/too-deep.md"
            ]
        }),
    )
    .expect("source_paths");
    assert_eq!(sources["valid"], false);
    assert_eq!(
        sources["rejected"],
        json!([
            "workflows/README.md",
            "common/../escape.md",
            "common/skills/foo/SKILL.md",
            "docs/nested/too-deep.md"
        ])
    );

    let identity = json!({
        "source": "common/card.md",
        "skill": "common/skills/card/SKILL.md",
        "reference": "common/skills/card/references/current-guidance.md"
    });
    let current = "# Card\n[asset](../asset.txt#one)\n";
    let rewritten = "# Card\n[asset](../../../../asset.txt#one)\n";
    let valid_plan = json!({
        "source": "common/card.md",
        "skill": "common/skills/card/SKILL.md",
        "reference": "common/skills/card/references/current-guidance.md",
        "skill_text": "---\nkeyflow_id: sys_common_skills_card_skill_md_skill\n---\n\n# Card\n",
        "stub_text": null,
        "reference_text": rewritten
    });
    let ok = SkillBundlePolicy::probe(
        "skill-bundle-validate-plan",
        &json!({"mode": "plan", "identity": identity, "current": current, "preserved": null, "keep_stub": false, "plan": valid_plan}),
    )
    .expect("valid plan");
    assert_eq!(ok["valid"], true);

    let bad_link = SkillBundlePolicy::probe(
        "skill-bundle-validate-plan",
        &json!({
            "mode": "plan",
            "identity": identity,
            "current": current,
            "preserved": null,
            "keep_stub": false,
            "plan": {
                "source": "common/card.md",
                "skill": "common/skills/card/SKILL.md",
                "reference": "common/skills/card/references/current-guidance.md",
                "skill_text": "# Card\n",
                "stub_text": null,
                "reference_text": "# Card\n[asset](https://evil.example/a#one)\n"
            }
        }),
    )
    .expect("bad link");
    assert_eq!(bad_link["valid"], false);
    assert_eq!(bad_link["reason"], "body_not_preserved");

    let fm = SkillBundlePolicy::probe(
        "skill-bundle-validate-plan",
        &json!({
            "mode": "frontmatter_check",
            "relative_path": "common/testing.md",
            "is_stub": true,
            "text": "---\nkeyflow_id: sys_common_testing_md_compat\nmoru_skill_bundle_stub: true\n---\n# Testing\n"
        }),
    )
    .expect("fm");
    assert_eq!(fm["valid"], true);
}

#[test]
fn report_policy_orders_writes_and_formats_summary() {
    let order = SkillBundlePolicy::probe(
        "skill-bundle-report-policy",
        &json!({
            "mode": "write_order",
            "source": "common/a.md",
            "skill": "common/skills/a/SKILL.md",
            "reference": "common/skills/a/references/current-guidance.md",
            "has_reference_text": true,
            "keep_stub": false
        }),
    )
    .expect("order");
    assert_eq!(order["operations"][0]["action"], "write");
    assert_eq!(order["operations"][2]["action"], "unlink");

    let summary = SkillBundlePolicy::probe(
        "skill-bundle-report-policy",
        &json!({"mode": "summary", "migrated": 3, "keep_stubs": true}),
    )
    .expect("summary");
    assert_eq!(
        summary["summary_line"],
        "migrated 3 flat guidance docs into skill bundles; kept temporary stubs"
    );
}
