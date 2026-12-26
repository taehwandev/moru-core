use super::*;
use serde_json::json;

#[test]
fn product_name_matching_member_folder_stays_group_level_and_specific_role_promotes() {
    let groups = json!([{
        "group_aliases": ["moru", "모루"],
        "members": [
            {"path": "/ws/moru-core", "aliases": ["core", "moru-core", "코어"]},
            {"path": "/ws/Moru", "aliases": ["desktop", "Moru", "앱"]},
        ],
    }]);
    let group_only = AgentEntryScopePolicy::probe(&json!({
        "mode": "score_workspace_group_members",
        "request_lc": "moru fix something",
        "groups": groups,
    }))
    .unwrap();
    let adds = group_only["additions"].as_array().unwrap();
    assert_eq!(adds.len(), 2);
    assert_eq!(adds[0]["base_score"], json!(35));
    assert_eq!(adds[1]["base_score"], json!(35));

    let role_hit = AgentEntryScopePolicy::probe(&json!({
        "mode": "score_workspace_group_members",
        "request_lc": "moru desktop fix",
        "groups": groups,
    }))
    .unwrap();
    let role_adds = role_hit["additions"].as_array().unwrap();
    assert_eq!(role_adds[0]["base_score"], json!(35));
    assert_eq!(role_adds[1]["base_score"], json!(120));
    assert_eq!(
        role_adds[1]["reason"],
        json!("workspace group member alias matched request")
    );
}

#[test]
fn normalizes_active_workspace_groups_and_skips_disabled_entries() {
    let res = AgentEntryScopePolicy::probe(&json!({
        "mode": "normalize_workspace_groups",
        "raw_groups": [
            {"disabled": true, "name": "skip", "members": []},
            {
                "id": "suite",
                "aliases": ["suite", "모루"],
                "members": [
                    {"disabled": true, "root": "/ignored"},
                    {"role": "core", "root": "/ws/core", "aliases": ["코어"]},
                    {"path": "/ws/extra"},
                ],
            },
        ],
    }))
    .unwrap();
    let groups = res["groups"].as_array().unwrap();
    assert_eq!(groups.len(), 1);
    assert_eq!(groups[0]["name"], json!("suite"));
    assert_eq!(groups[0]["aliases"], json!(["suite", "모루"]));
    let members = groups[0]["members"].as_array().unwrap();
    assert_eq!(members.len(), 2);
    assert_eq!(members[0]["role"], json!("core"));
    assert_eq!(members[1]["role"], json!("member_2"));
    assert_eq!(members[1]["raw_root"], json!("/ws/extra"));
}
