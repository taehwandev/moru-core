use super::build;
use serde_json::{json, Value};

#[test]
fn projected_samples_keep_the_first_usable_reference_per_style() {
    let styles = json!({"1:1":{"styleType":"FILL","name":"Ink"},
        "2:1":{"styleType":"TEXT","name":"Header"},"3:1":{"styleType":"EFFECT","name":"Soft"}});
    let empty = json!({"styles":{"fill":"1-1","text":"2-1"},"fills":[],"style":{}});
    let ink = json!({"styles":{"stroke":"1:1","fill":"1:1","text":"2:1"},
        "strokes":[{"type":"SOLID","color":{"r":0,"g":0,"b":1}}],
        "fills":[{"type":"SOLID","color":{"r":0,"g":1,"b":0}}],"style":{"fontFamily":"Inter"}});
    let next = json!({"styles":{"text":"2:1","effect":"3:1"},"style":{"fontFamily":"Other"},
        "effects":[{"type":"LAYER_BLUR","radius":2}]});
    let docs = json!({"file_styles":styles,"documents":{"Z":{"children":[empty,empty,ink]},"A":{"children":[next,ink]}}});
    let expected = build(&docs.to_string()).unwrap();
    for rows in [
        json!([empty, empty, ink, next, ink]),
        json!(["paint-templates", [empty, ink, next], [0, 0, 1, 2, 1]]),
    ] {
        let packet = json!({"file_styles":styles,"styleSources":rows});
        assert_eq!(build(&packet.to_string()).unwrap(), expected);
    }
}

#[test]
fn shared_style_values_bind_fields_in_reference_order() {
    let styles = json!({"1:1":{"styleType":"FILL","name":"Ink"},
        "1:2":{"styleType":"FILL","name":"Edge"},"2:1":{"styleType":"TEXT"},
        "3:1":{"styleType":"EFFECT"},"1:3":{"styleType":"FILL","name":"Copy"}});
    let template = json!({"fills":[{"type":"SOLID","color":{"r":0,"g":0,"b":1}}],
        "strokes":[{"type":"SOLID","color":{"r":1,"g":0,"b":0}}],
        "style":{"fontFamily":"Inter"},"effects":[{"type":"LAYER_BLUR","radius":5}]});
    let fields = [
        json!({"fill":"1-1"}),
        json!({"stroke":"1:2","text":"2:1"}),
        json!({"effect":"3:1","fill":"1:3"}),
        json!({"stroke":"1:1"}),
    ];
    let mut sources = vec![json!({"styles":{"fill":"1:1"},"fills":[]})];
    let mut uses = vec![json!([0,{"fill":"1:1"}])];
    for row in fields {
        let mut source = template.clone();
        source["styles"] = row.clone();
        sources.push(source);
        uses.push(json!([1, row]));
    }
    let expanded = json!({"file_styles":styles,"styleSources":sources});
    let input = json!({"file_styles":styles,"styleSlots":[[{"fills":[]},template],uses]});
    assert_eq!(
        build(&input.to_string()).unwrap(),
        build(&expanded.to_string()).unwrap()
    );
    let mut extra = input.clone();
    extra["documents"] = json!({});
    assert!(build(&extra.to_string()).is_none());
    for bad in [
        json!([[{}], [[0, {}], [true, {}]]]),
        json!([[{}, {}], [[1, {}], [0, {}], [1, {}]]]),
        json!([[{}, {}], [[0, {}], [0, {}], [0, {}]]]),
        json!([[{"children":[]}],[[0,{}],[0,{}]]]),
        json!([[{"style":{"fontFamily":"x".repeat(400_000)}}],[[0,{}],[0,{}],[0,{}]]]),
    ] {
        let mut invalid = input.clone();
        invalid["styleSlots"] = bad;
        assert!(build(&invalid.to_string()).is_none());
    }
}

#[test]
fn malformed_or_ambiguous_sample_sources_decline() {
    let row = json!({"styles":{"fill":"1:1"}});
    for rows in [
        json!([null]),
        json!([{}]),
        json!([{"styles":{},"children":[]}]),
        json!(["paint-templates", [row], [0, 1]]),
        json!(["paint-templates", [row], [0, false]]),
    ] {
        assert!(build(&json!({"file_styles":{},"styleSources":rows}).to_string()).is_none());
    }
    assert!(build(r#"{"file_styles":{},"documents":{},"styleSources":[]}"#).is_none());
}

#[test]
fn only_array_children_supply_style_samples() {
    let mut input = json!({"file_styles":{"1:1":{"key":"k","name":"Title","styleType":"TEXT"}},
        "documents":{"s":{"children":[]}}});
    let baseline = build(&input.to_string()).unwrap();
    let sample = json!({"styles":{"text":"1:1"},"style":{"fontFamily":"Inter"}});
    for children in [json!("abc"), json!({"key":sample}), json!(false)] {
        input["documents"]["s"]["children"] = children;
        assert_eq!(build(&input.to_string()), Some(baseline.clone()));
    }
    input["documents"]["s"]["children"] = json!([sample]);
    assert_ne!(build(&input.to_string()).unwrap(), baseline);
    input["documents"]["s"]["children"] = json!(1);
    assert!(build(&input.to_string()).is_none());
}

#[test]
fn referenced_styles_sample_fill_text_effect_and_deduplicate_by_key_and_name() {
    let input = json!({
        "file_styles": {
            "1:1": {"key": "k-fill", "name": "Brand", "styleType": "FILL", "remote": false},
            "1:2": {"key": "k-fill-dup", "name": "Brand", "styleType": "FILL", "remote": true},
            "2:1": {"key": "k-text", "name": "Heading", "styleType": "TEXT"},
            "3:1": {"key": "k-fx", "name": "Elevation", "styleType": "EFFECT"}
        },
        "documents": {
            "s1": {
                "id": "10:1",
                "children": [
                    {
                        "id": "10:2",
                        "styles": {"fill": "1-1"},
                        "fills": [
                            {"type": "SOLID", "color": {"r": 1, "g": 0, "b": 0, "a": 0}},
                            {"type": "SOLID", "color": {"r": 0, "g": 0.5, "b": 1}}
                        ]
                    },
                    {
                        "id": "10:3",
                        "styles": {"text": "2:1"},
                        "style": {"fontFamily": "Inter", "fontSize": 16.0}
                    },
                    {
                        "id": "10:4",
                        "styles": {"effect": "3:1"},
                        "effects": [{"type": "LAYER_BLUR", "radius": 8.0}]
                    }
                ]
            }
        }
    });
    let result = build(&input.to_string()).unwrap();
    let catalogs: Value = serde_json::from_str(result["catalogs_json"].as_str().unwrap()).unwrap();
    assert_eq!(catalogs["colorStyles"].as_array().unwrap().len(), 1);
    assert_eq!(catalogs["colorStyles"][0]["nodeId"], "1:1");
    assert_eq!(catalogs["colorStyles"][0]["hex"], "#0080FF");
    assert_eq!(catalogs["textStyles"][0]["fontFamily"], "Inter");
    assert_eq!(catalogs["textStyles"][0]["fontSize"], 16);
    assert_eq!(
        catalogs["effectStyles"][0]["effects"][0]["type"],
        "LAYER_BLUR"
    );
    assert_eq!(catalogs["effectStyles"][0]["effects"][0]["radius"], 8);
}

#[test]
fn referenced_styles_prefers_sampled_duplicate_and_normalizes_unicode_ids() {
    let input = json!({
        "file_styles": {
            "1:1": {"key": "k1", "name": "Bg", "styleType": "FILL"},
            "1:2": {"key": "k2", "name": "Bg", "styleType": "FILL"}
        },
        "documents": {
            "s1": {
                "id": "10:1",
                "styles": {"backgroundColor": "1:2"},
                "backgroundColor": {"r": 1, "g": 1, "b": 1}
            }
        }
    });
    let result = build(&input.to_string()).unwrap();
    let catalogs: Value = serde_json::from_str(result["catalogs_json"].as_str().unwrap()).unwrap();
    assert_eq!(catalogs["colorStyles"].as_array().unwrap().len(), 1);
    assert_eq!(catalogs["colorStyles"][0]["nodeId"], "1:2");
    assert_eq!(catalogs["colorStyles"][0]["hex"], "#FFFFFF");

    let non_ascii = json!({
        "file_styles": {"١-٢": {"key": "k1", "name": "Bad", "styleType": "FILL"}},
        "documents": {}
    });
    let result = build(&non_ascii.to_string()).unwrap();
    let catalogs: Value = serde_json::from_str(result["catalogs_json"].as_str().unwrap()).unwrap();
    assert_eq!(catalogs["colorStyles"][0]["nodeId"], "١:٢");
}

#[test]
fn localized_stroke_and_iterable_effects() {
    let mut input = json!({"file_styles":{
        "1:1":{"key":"k","name":"Ink","styleType":"FILL"},
        "3:1":{"key":"e","name":"Blur","styleType":"EFFECT"}},
        "documents":{"s":{"styles":{"stroKe":"1:1","effect":"3:1"},
        "fills":[{"type":"SOLID","color":{"r":1,"g":0,"b":0}}],
        "strokes":[{"type":"SOLID","color":{"r":"０.５","g":null,"b":"bad"}}],
        "effects":{"ignored":{}}}}});
    let result = build(&input.to_string()).unwrap();
    let catalogs: Value = serde_json::from_str(result["catalogs_json"].as_str().unwrap()).unwrap();
    assert_eq!(catalogs["colorStyles"][0]["hex"], "#800000");
    input["documents"]["s"]["effects"] = json!(1);
    assert!(build(&input.to_string()).is_none());
}
