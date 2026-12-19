//! owner: prepared Figma API and render decisions; allowed imports: serde_json;
//! forbidden imports: network, clock and filesystem I/O;
//! callers/tests: figma_api.py, figma_render.py and inline fixtures;
//! verification: offline DTO and Python fallback fixtures.
use serde_json::{json, Value};

pub(super) fn evaluate(operation: &str, input: &Value) -> Option<Value> {
    match operation {
        "figma-asset-signature" => asset_signature(input),
        "figma-retry-delay" => retry_delay(input),
        "figma-render-node-id" => render_node_id(input),
        _ => None,
    }
}

fn asset_signature(input: &Value) -> Option<Value> {
    let [prefix, format] = input.as_array()?.as_slice() else {
        return None;
    };
    let prefix = prefix.as_array()?;
    if prefix.len() > 512 {
        return None;
    }
    let bytes = prefix
        .iter()
        .map(|byte| u8::try_from(byte.as_u64()?).ok())
        .collect::<Option<Vec<_>>>()?;
    let matches = match format.as_str()? {
        "png" => bytes.starts_with(b"\x89PNG\r\n\x1a\n"),
        "jpg" => bytes.starts_with(b"\xff\xd8\xff"),
        "pdf" => bytes.starts_with(b"%PDF-"),
        _ => {
            let trim = b"\xef\xbb\xbf\x00\t\r\n ";
            let start = bytes.iter().take_while(|byte| trim.contains(byte)).count();
            let text = bytes[start..].to_ascii_lowercase();
            text.starts_with(b"<svg")
                || (text.starts_with(b"<?xml") && text.windows(4).any(|part| part == b"<svg"))
        }
    };
    Some(json!([matches]))
}

fn retry_delay(input: &Value) -> Option<Value> {
    let [seconds, attempt, cap] = input.as_array()?.as_slice() else {
        return None;
    };
    let attempt = attempt.as_i64()?;
    let cap = cap.as_f64()?;
    if !cap.is_finite() || cap < 0.0 {
        return None;
    }
    let fallback = (1.5 * (i128::from(attempt) + 1) as f64).min(cap);
    let delay = if seconds.is_null() {
        fallback
    } else {
        seconds.as_f64()?.max(fallback)
    };
    Some(json!([delay.min(cap).max(0.0)]))
}

fn render_node_id(input: &Value) -> Option<Value> {
    let ids = input.as_array()?;
    if ids.is_empty() {
        return None;
    }
    let mut results = Vec::with_capacity(ids.len());
    for node_id in ids {
        let node_id = node_id.as_str()?;
        if !node_id.is_ascii() {
            return None;
        }
        let digits =
            |part: &str| !part.is_empty() && part.bytes().all(|byte| byte.is_ascii_digit());
        let valid = node_id.split(';').all(|segment| {
            let segment = segment.strip_prefix('I').unwrap_or(segment);
            segment
                .split_once(':')
                .is_some_and(|(left, right)| digits(left) && digits(right))
        });
        results.push(valid);
    }
    Some(json!(results))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn asset_signatures_preserve_byte_matching() {
        for (prefix, format, valid) in [
            (&b"\x89PNG\r\n\x1a\n"[..], "png", true),
            (&b"\xff\xd8\xff"[..], "jpg", true),
            (&b"%PDF-"[..], "pdf", true),
            (&b"\xbf\x00 <?XML x?><SvG"[..], "svg", true),
            (&b"\x0b<svg"[..], "svg", false),
            (&b"\x89PNG"[..], "png", false),
        ] {
            assert_eq!(
                asset_signature(&json!([prefix, format])),
                Some(json!([valid]))
            );
        }
        assert_eq!(asset_signature(&json!([vec![0; 513], "png"])), None);
        assert_eq!(asset_signature(&json!([[256], "png"])), None);
    }

    #[test]
    fn retry_delay_uses_fallback_and_caps_both_sources() {
        for (seconds, attempt, expected) in [
            (json!(null), 1, 3.0),
            (json!(-4), 0, 1.5),
            (json!(4.25), 0, 4.25),
            (json!(90), 0, 8.0),
            (json!(null), i64::MAX, 8.0),
            (json!(null), i64::MIN, 0.0),
        ] {
            assert_eq!(
                retry_delay(&json!([seconds, attempt, 8.0])),
                Some(json!([expected]))
            );
        }
    }

    #[test]
    fn render_ids_match_ascii_grammar_and_defer_unicode() {
        for (id, valid) in [
            ("I01:2;3:4;I5:6", true),
            ("", false),
            ("1:2;", false),
            ("1:2\n", false),
            ("II1:2", false),
            ("1:2:3", false),
        ] {
            assert_eq!(render_node_id(&json!([id])), Some(json!([valid])));
        }
        assert_eq!(
            render_node_id(&json!(["1:2", "bad", "I3:4"])),
            Some(json!([true, false, true]))
        );
        assert_eq!(render_node_id(&json!(["1:2", "١:٢"])), None);
    }
}
