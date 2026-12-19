use super::collect;
use serde_json::{json, Value};

#[test]
fn flow_tree_discovers_nested_transitions_in_preorder_with_normalization() {
    let document = json!({
        "id": "1-1",
        "name": "홈 화면",
        "type": "FRAME",
        "transitionNodeID": "1:1",
        "reactions": [
            {
                "actions": [
                    {"destinationId": "2-1"},
                    {"destinationId": "2:1"},
                    {"customDestinationNodeId": "I3-4;5-6"},
                    {"destinationId": "not-a-node"}
                ]
            },
            {
                "action": {
                    "nested": {"destinationNodeID": "2:2"}
                }
            }
        ],
        "children": [
            {
                "id": "",
                "name": "Unnamed Wrapper",
                "transitionNodeID": "9:9",
                "children": [
                    {
                        "id": "1:2",
                        "name": "CTA",
                        "reactions": [
                            {"action": {"destinationId": "4-1"}}
                        ]
                    }
                ]
            },
            "ignored-non-object",
            {
                "id": "1:3",
                "reactions": [
                    {"action": {"destinationId": {"destinationId": "4:2"}}}
                ]
            }
        ]
    });

    let result = collect(&document.to_string()).unwrap();
    let edges: Value = serde_json::from_str(result["edges_json"].as_str().unwrap()).unwrap();
    assert_eq!(
        edges,
        json!([
            {"fromNodeId": "1:1", "fromName": "홈 화면", "toNodeId": "2:1"},
            {"fromNodeId": "1:1", "fromName": "홈 화면", "toNodeId": "I3:4;5:6"},
            {"fromNodeId": "1:1", "fromName": "홈 화면", "toNodeId": "2:2"},
            {"fromNodeId": "1:2", "fromName": "CTA", "toNodeId": "4:1"},
            {"fromNodeId": "1:3", "fromName": "", "toNodeId": "4:2"}
        ])
    );
}

#[test]
fn flow_tree_handles_unicode_ids_and_defers_malformed_containers() {
    let non_ascii_id = json!({
        "id": "1:1",
        "reactions": [{"action": {"destinationId": "١-٢"}}]
    });
    let receipt = collect(&non_ascii_id.to_string()).unwrap();
    let edges: Value = serde_json::from_str(receipt["edges_json"].as_str().unwrap()).unwrap();
    assert_eq!(edges[0]["toNodeId"], "١:٢");
    assert!(!super::looks_like_node_id("²-3"));
    assert!(!super::looks_like_node_id("١-٢;"));

    let bad_children = json!({
        "id": "1:1",
        "children": true
    });
    assert!(collect(&bad_children.to_string()).is_none());

    assert!(collect("[]").is_none());
}

#[test]
fn iterable_non_nodes_preserve_parent_edges_only() {
    let mut root = json!({"id":"1:1","transitionNodeID":"2:2"});
    let expected = collect(&root.to_string()).unwrap();
    let child = json!({"id":"3:3","transitionNodeID":"4:4"});
    for children in [json!("abc"), json!({"entry":child}), json!(0)] {
        root["children"] = children;
        assert_eq!(collect(&root.to_string()), Some(expected.clone()));
    }
    root["children"] = json!([child]);
    assert_ne!(collect(&root.to_string()).unwrap(), expected);
}

#[test]
fn localized_metadata_keeps_nested_and_mixed_case_destinations() {
    let root = json!({
        "id":"1:1",
        "목적지":"2:1",
        "메타데이터":[{"Destination화면ID":"3-1"},{"destinationId":"3:1"}],
        "화면TransitionNodeID":"4:1",
        "destinationId추가":"5:1"
    });
    let result = collect(&root.to_string()).unwrap();
    let edges: Vec<Value> = serde_json::from_str(result["edges_json"].as_str().unwrap()).unwrap();
    assert_eq!(edges.len(), 2);
    assert_eq!(edges[0]["toNodeId"], "3:1");
    assert_eq!(edges[1]["toNodeId"], "5:1");
}
