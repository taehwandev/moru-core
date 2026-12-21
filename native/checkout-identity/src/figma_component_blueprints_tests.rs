use super::summarize;
use serde_json::{json, Value};

#[test]
fn repeated_blueprint_fields_preserve_included_sizes_and_nested_asset_bindings() {
    let card = json!({"type":"INSTANCE","componentId":"4-2","absoluteBoundingBox":{"width":80,"height":56}});
    let label = json!({"type":"TEXT","characters":" Label "});
    let nested = json!({"type":"INSTANCE","componentId":"8-1"});
    let mut packet = json!({"components":[{"componentId":"4:2","componentSetName":"Cards"}],
        "asset_dedup_by_id":[["2:2","icon"]],"max_nodes":80,
        "forest":{"roots":2,"blueprintTemplates":[card,label,nested],
        "preorder":[[1,0,"1-1"],[0,1,"2:1"],[2,0,"1:2"],[1,2,"2-2"],[0,1,"3:1"],[0,1,"2:3"]]}});
    let mut full = packet.clone();
    full["forest"] =
        json!({"roots":2,"preorder":[[1,card],[0,label],[2,card],[1,nested],[0,label],[0,label]]});
    for record in 0..6 {
        full["forest"]["preorder"][record][1]["id"] =
            packet["forest"]["preorder"][record][2].clone();
    }
    for ids in [json!(null), json!(["1:1", "1:2", "2:1", "2:3"]), json!([])] {
        full["included"] = ids.clone();
        packet["included"] = ids;
        assert_eq!(
            summarize(&packet.to_string()).unwrap(),
            summarize(&full.to_string()).unwrap()
        );
    }
}

#[test]
fn distinct_content_follows_the_selected_instance_and_preserves_text_limits() {
    let text = format!("  첫\n{}  ", "글".repeat(50));
    let mut packet = json!({"components":[],"max_nodes":1,"included":["1:1","1:2","2:2"],
        "asset_dedup_by_id":[["2:2","asset"]],"forest":{"roots":2,"contentTemplates":[
            {"type":"INSTANCE","componentId":"3-4"},{"type":"TEXT"}],
        "preorder":[[1,0,"1-1","first",""],[0,1,"2-1","hidden","skip"],
                    [1,0,"1-2","second",""],[0,1,"2-2","title",text]]}});
    let result = summarize(&packet.to_string()).unwrap();
    let rows: Value = serde_json::from_str(result["rows_json"].as_str().unwrap()).unwrap();
    assert_eq!(rows[0]["representativeInstanceId"], "1:2");
    assert_eq!(rows[0]["name"], "second");
    assert_eq!(rows[0]["structure"][0]["name"], "title");
    assert_eq!(rows[0]["structure"][0]["assetDedupKey"], "asset");
    assert_eq!(
        rows[0]["structure"][0]["text"],
        format!("첫 {}", "글".repeat(38))
    );
    for bad in [
        json!([0, 1, "2:1"]),
        json!([0, 1, "2:1", true, ""]),
        json!([0, 1, "2:1", "label", 0]),
    ] {
        let mut invalid = packet.clone();
        invalid["forest"]["preorder"][1] = bad;
        assert!(summarize(&invalid.to_string()).is_none());
    }
    packet["forest"]["contentTemplates"][0]["characters"] = json!("conflict");
    assert!(summarize(&packet.to_string()).is_none());
}

#[test]
fn malformed_and_overexpanded_blueprint_templates_decline() {
    let mut packet = json!({"max_nodes":80,"components":[],"forest":{"roots":2,
        "blueprintTemplates":[{}],"preorder":[[0,0,"a"],[0,0,"b"]]}});
    for bad in [
        json!([0, 1, "b"]),
        json!([0, true, "b"]),
        json!([0, 0]),
        json!([1, 0, "b"]),
    ] {
        let mut invalid = packet.clone();
        invalid["forest"]["preorder"][1] = bad;
        assert!(summarize(&invalid.to_string()).is_none());
    }
    for template in [
        json!({"id":"x"}),
        json!({"children":[]}),
        json!({"name":"x".repeat(524288)}),
    ] {
        packet["forest"]["blueprintTemplates"] = json!([template]);
        assert!(summarize(&packet.to_string()).is_none());
    }
}

#[test]
fn forest_counts_duplicates_in_size_but_keeps_first_instance_on_ties() {
    let first = json!({"id":"1-1","type":"INSTANCE","componentId":"5-1"});
    let second = json!({"id":"1:2","type":"INSTANCE","componentId":"5:1"});
    let nested = json!({"id":"1:1","type":"INSTANCE","componentId":"5:1"});
    let text = json!({"id":"2:2","type":"TEXT","characters":"Hello"});
    let mut input = json!({"max_nodes":80,"components":[],"forest":{"roots":2,"preorder":[
        [1, first],[1, nested],[0,text],[2, second],[0,text],[0,{"id":"2:3"}]
    ]}});
    let check = |data: &Value| {
        let reply = summarize(&data.to_string()).unwrap();
        serde_json::from_str::<Value>(reply["rows_json"].as_str().unwrap()).unwrap()
    };
    let rows = check(&input);
    assert_eq!(rows[0]["usageCount"], 2);
    assert_eq!(rows[0]["representativeInstanceId"], "1:1");
    assert_eq!(rows[0]["structure"].as_array().unwrap().len(), 1);
    input["included"] = json!(["1:1", "1:2", "2:3"]);
    assert_eq!(check(&input)[0]["representativeInstanceId"], "1:1");
    input["forest"]["preorder"][1][1]["id"] = json!("excluded");
    assert_eq!(check(&input)[0]["representativeInstanceId"], "1:2");
    input["documents"] = json!({});
    assert!(summarize(&input.to_string()).is_none());
    input.as_object_mut().unwrap().remove("documents");
    input["forest"]["roots"] = json!(1);
    assert!(summarize(&input.to_string()).is_none());
}

#[test]
fn component_blueprints_pick_richest_representative_stop_at_nested_and_order() {
    let small = json!({
        "id": "2-1", "name": "Card", "type": "INSTANCE", "componentId": "10-1",
        "absoluteBoundingBox": {"width": 100.0, "height": 40.0},
        "children": [{"id": "2:2", "name": "Title", "type": "TEXT", "characters": "Hi"}]
    });
    let rich = json!({
        "id": "3-1", "name": "Card Rich", "type": "INSTANCE", "componentId": "10:1",
        "absoluteBoundingBox": {"width": 120.0002, "height": 44.675},
        "children": [
            {"id": "3:2", "name": "Icon", "type": "INSTANCE", "componentId": "20-1",
             "children": [{"id": "3:3", "name": "Inner", "type": "VECTOR"}]},
            {"id": "3:4", "name": "Body", "type": "TEXT",
             "characters": "  Line 1\nLine 2 with extra text beyond forty characters!  "}
        ]
    });
    let input = json!({
        "documents": {"s1": {"id": "1:1", "children": [small, rich.clone(), rich]}},
        "components": [{"componentId": "10:1", "name": "CardItem", "componentSetName": "Cards",
                        "variantProperties": {"Size": "M"}}],
        "asset_dedup_by_id": {"3:2": "asset:icon"},
        "max_nodes": 80,
        "included": null
    });
    let result = summarize(&input.to_string()).unwrap();
    let mut projected = input.clone();
    projected["asset_dedup_by_id"] = json!([
        ["3:2", "old"],
        [null, "unused"],
        ["3:2", "asset:icon"],
        ["3:2", ""]
    ]);
    assert_eq!(summarize(&projected.to_string()), Some(result.clone()));
    for invalid in [json!([["3:2"]]), json!([[true, "id"]]), json!([["3:2", 7]])] {
        projected["asset_dedup_by_id"] = invalid;
        assert!(summarize(&projected.to_string()).is_none());
    }
    let rows: Value = serde_json::from_str(result["rows_json"].as_str().unwrap()).unwrap();
    assert_eq!(rows.as_array().unwrap().len(), 2);
    assert_eq!(rows[0]["componentId"], "10:1");
    assert_eq!(rows[0]["name"], "Cards");
    assert_eq!(rows[0]["usageCount"], 2);
    assert_eq!(rows[0]["representativeInstanceId"], "3:1");
    assert_eq!(rows[0]["size"], json!({"w": 120, "h": 44.67}));
    assert_eq!(rows[0]["structure"].as_array().unwrap().len(), 2);
    assert_eq!(rows[0]["structure"][0]["componentId"], "20:1");
    assert_eq!(rows[0]["structure"][0]["assetDedupKey"], "asset:icon");
    assert_eq!(
        rows[0]["structure"][1]["text"],
        "Line 1 Line 2 with extra text beyond for"
    );
    assert_eq!(rows[1]["componentId"], "20:1");
}

#[test]
fn component_blueprints_respect_included_filter_max_nodes_and_unicode_ids() {
    let doc = json!({
        "id": "1:1",
        "children": [{
            "id": "2:1", "name": "Btn", "type": "INSTANCE", "componentId": "9:1",
            "children": [
                {"id": "2:2", "name": "Visible", "type": "TEXT", "characters": "Go"},
                {"id": "2:3", "name": "Hidden", "type": "TEXT", "characters": "No"}
            ]
        }]
    });
    let input = json!({
        "documents": {"s1": doc},
        "components": [],
        "asset_dedup_by_id": null,
        "max_nodes": 1,
        "included": ["1:1", "2:1", "2:2"]
    });
    let result = summarize(&input.to_string()).unwrap();
    let rows: Value = serde_json::from_str(result["rows_json"].as_str().unwrap()).unwrap();
    assert_eq!(rows[0]["structure"].as_array().unwrap().len(), 1);
    assert_eq!(rows[0]["structure"][0]["name"], "Visible");

    let non_ascii = json!({
        "documents": {"s1": {"id": "١-٢", "type": "INSTANCE", "componentId": "9:1", "children":[{"id":"3:4","type":"TEXT"}]}},
        "components": [],
        "asset_dedup_by_id": null,
        "max_nodes": 80,
        "included": null
    });
    let result = summarize(&non_ascii.to_string()).unwrap();
    let rows: Value = serde_json::from_str(result["rows_json"].as_str().unwrap()).unwrap();
    assert_eq!(rows[0]["representativeInstanceId"], "١:٢");
}

#[test]
fn blueprint_children_ignore_mapping_keys_and_characters_only() {
    let mut input = json!({
        "documents": {"a": {"id":"1:1","type":"INSTANCE","componentId":"2:1",
            "children":[{"id":"1:2","type":"FRAME","children":[]}] }},
        "components": [], "max_nodes": 80, "included": null, "asset_dedup_by_id": null
    });
    let expected = summarize(&input.to_string()).unwrap();
    assert_ne!(expected["rows_json"], "[]");
    for children in [json!("abc"), json!({"nested":{"type":"TEXT"}})] {
        input["documents"]["a"]["children"][0]["children"] = children;
        assert_eq!(summarize(&input.to_string()).unwrap(), expected);
    }
    input["documents"]["a"]["children"][0]["children"] = json!(1);
    assert!(summarize(&input.to_string()).is_none());
}
