use super::*;

#[test]
fn empty_segments_do_not_emit_separators() {
    for (payload, expected) in [
        (r#"{"model":{"display_name":"  한글  "}}"#, "한글"),
        (r#"{"model":{"id":"  "},"cwd":"here"}"#, "here"),
        (r#"{"model":" M ","cwd":"here"}"#, "M · here"),
        (r#"{"model":false,"workspace":{}}"#, ""),
    ] {
        assert_eq!(
            Renderer::render(payload, "", false).as_deref(),
            Some(expected)
        );
    }
    assert!(Renderer::render(
        r#"{"model":"M","rate_limits":{"primary":{"percent":NaN}}}"#,
        "",
        false
    )
    .is_none());
}
#[test]
fn quota_separator_is_outside_both_colors() {
    let payload = r#"{"rate_limits":{"primary":{"percent":85},"secondary":{"percent":60}}}"#;
    let painted = Renderer::render(payload, "", true).unwrap();
    assert!(painted.contains(" 15%\x1b[0m · \x1b[33m7d "));
    assert!(painted.ends_with(" 40%\x1b[0m"));
    let plain = Renderer::render(payload, "", false).unwrap();
    assert!(!plain.contains('\x1b'));
    assert_eq!(plain.matches(" · ").count(), 1);
}

#[test]
fn model_and_location_coerce_nested_values() {
    assert_eq!(
        Renderer::render(
            r#"{"model":{"display_name":true},"cwd":{"x":null}}"#,
            "",
            false
        ),
        Some("True · {'x': None}".into())
    );
    assert_eq!(
        Renderer::render(
            r#"{"model":{"display_name":[],"id":[true,null]},"workspace":{"project_dir":false,"current_dir":[1,"x"]}}"#,
            "",
            false
        ),
        Some("[True, None] · [1, 'x']".into())
    );
    assert_eq!(
        Renderer::render(
            r#"{"model":{"id":{"z":0,"a":1,"z":2}},"cwd":NaN}"#,
            "",
            false
        ),
        Some("{'z': 2, 'a': 1} · nan".into())
    );
    assert_eq!(
        Renderer::render(r#"{"model":42,"cwd":false}"#, "", false),
        Some(String::new())
    );
}
#[test]
fn big_integer_model_is_exact_and_quota_overflow_declines() {
    let integer = "9".repeat(400);
    assert_eq!(
        Renderer::render(&format!("{{\"model\":{{\"id\":{integer}}}}}"), "", false),
        Some(integer.clone())
    );
    assert!(Renderer::render(
        &format!("{{\"rate_limits\":{{\"unknown\":{{\"percent\":{integer}}}}}}}"),
        "",
        false
    )
    .is_none());
    assert!(Renderer::render(
        &format!(
            "{{\"rate_limits\":{{\"primary\":{{\"percent\":1,\"window_minutes\":{integer}}}}}}}"
        ),
        "",
        false
    )
    .is_none());
}
#[test]
fn quota_kind_collections_and_nonfinite_json_values() {
    let result=Renderer::render(r#"{"rate_limits":[{"kind":["weekly"],"percent":20},{"kind":true,"window_minutes":300,"percent":1}]}"#,"",false).unwrap();
    assert!(result.starts_with("5h "));
    assert!(result.contains("7d "));
    assert!(result.contains("80%"));
    assert_eq!(
        Renderer::render(
            r#"{"rate_limits":{"unknown":{"percent":NaN}},"model":{"id":Infinity}}"#,
            "",
            false
        ),
        Some("inf".into())
    );
    assert!(
        Renderer::render(r#"{"rate_limits":{"primary":{"percent":NaN}}}"#, "", false).is_none()
    );
}
#[test]
fn syntax_errors_are_empty_but_unsupported_values_still_defer() {
    assert_eq!(Renderer::render("{", "", false), Some(String::new()));
    assert_eq!(
        Renderer::render(r#"{"model":"\q"}"#, "", false),
        Some(String::new())
    );
    assert!(Renderer::render(r#"{"model":{"id":"\ud800"}}"#, "", false).is_none());
}
