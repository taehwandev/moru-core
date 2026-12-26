use super::*;
use serde_json::json;

#[test]
fn plans_remediation_findings_and_overall_severity() {
    let attention = DoctorRemediationPolicy::probe(&json!({
        "mode": "plan_remediation",
        "routing_template": "/rules/templates/repo-agents-routing.md",
        "report": {
            "project": "/ws/app",
            "instructions": {"agents_md_present": true, "managed_routing_block": false},
            "launchers": {"moru_launcher": "/bin/moru-hook", "launcher_issue": "stale launcher"},
            "state": {"project_memory": {"active_records": 3, "expired_or_due": 2, "unreadable": 1}},
        },
    }))
    .unwrap();
    assert_eq!(attention["overall_severity"], json!("attention"));
    assert_eq!(attention["healthy"], json!(false));
    assert_eq!(attention["needs_routing_block"], json!(true));
    assert_eq!(attention["attention_count"], json!(2));
    assert_eq!(attention["advisory_count"], json!(2));
    assert_eq!(attention["finding_count"], json!(4));

    let healthy = DoctorRemediationPolicy::probe(&json!({
        "mode": "plan_remediation",
        "routing_template": "/rules/templates/repo-agents-routing.md",
        "report": {
            "project": "/ws/app",
            "instructions": {"agents_md_present": true, "managed_routing_block": true},
            "launchers": {"moru_launcher": "/bin/moru-hook", "launcher_issue": ""},
            "state": {"project_memory": {"active_records": 3, "expired_or_due": 0, "unreadable": 0}},
        },
    }))
    .unwrap();
    assert_eq!(healthy["overall_severity"], json!("healthy"));
    assert_eq!(healthy["healthy"], json!(true));
    assert_eq!(healthy["finding_count"], json!(0));
}

#[test]
fn filters_node_monorepo_and_python_source_dirs() {
    let entries = json!([
        {"name": "apps", "is_dir": true},
        {"name": "node_modules", "is_dir": true},
        {"name": ".hidden", "is_dir": true},
        {"name": "README.md", "is_dir": false},
    ]);
    let node = DoctorRemediationPolicy::probe(&json!({
        "mode": "filter_scan_dirs",
        "submode": "node_monorepo",
        "entries": entries,
    }))
    .unwrap();
    assert_eq!(node["eligible_dirs"], json!(["apps", ".hidden"]));

    let py = DoctorRemediationPolicy::probe(&json!({
        "mode": "filter_scan_dirs",
        "submode": "python_sources",
        "entries": entries,
    }))
    .unwrap();
    assert_eq!(py["eligible_dirs"], json!(["apps", "node_modules"]));
}
