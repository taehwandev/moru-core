//! Owner: ordinary Grok statusline rendering for payload and local session snapshots.
//! Allowed imports: JSON, offline window decisions and pure segment formatters.
//! Forbidden imports: filesystem, subprocesses, cache refresh and state writes.
//! Callers/tests: statusline process and offline Grok launcher parity.
use super::{Location, ModelName};
use crate::python_json::{Object as Map, ParseOutcome, PythonJson, Value};

pub(crate) struct GrokStatusline;

impl GrokStatusline {
    pub(crate) fn overlay(raw: &str) -> Option<serde_json::Value> {
        match serde_json::from_str(raw) {
            Ok(value) => Some(value),
            Err(_) if matches!(PythonJson::parse_outcome(raw), ParseOutcome::Invalid) => {
                Some(serde_json::Value::Null)
            }
            Err(_) => None,
        }
    }

    pub(crate) fn plan(raw: &str, now: f64, color: bool) -> Option<String> {
        let record = Self::overlay(raw)?;
        if record.get("data").is_none_or(serde_json::Value::is_null) {
            return Some(String::new());
        }
        use serde_json::Value as Json;
        let fetched = match record.get("fetched_at") {
            None | Some(Json::Null) => 0.0,
            Some(Json::Bool(flag)) => f64::from(u8::from(*flag)),
            Some(Json::Number(number)) => number.as_f64()?,
            Some(Json::String(text)) if text.is_empty() => 0.0,
            Some(Json::String(text)) => {
                // _cache_snapshot ignores invalid timestamps without discarding the local line.
                let Some(value) = crate::python_float::PythonFloat::parse(text) else {
                    return Some(String::new());
                };
                value
            }
            Some(Json::Array(items)) if items.is_empty() => 0.0,
            Some(Json::Object(items)) if items.is_empty() => 0.0,
            _ => return Some(String::new()),
        };
        if !fetched.is_finite() || !now.is_finite() {
            return None;
        }
        if now - fetched > 3600.0 {
            return Some(String::new());
        }
        let mut segments = String::new();
        for (label, used) in crate::grok_offline_decisions::windows::plan_windows(&record["data"])?
        {
            // Window selection truncates free-form names. Python displays generated
            // minute/hour/day labels in full, including their unit suffix.
            super::Quota::append(&mut segments, &label, used, color)?;
        }
        Some(segments)
    }

    pub(crate) fn render(
        text: &str,
        home: &str,
        color: bool,
        usage: impl FnOnce(&str) -> Option<String>,
        refresh_unavailable: impl FnOnce() -> bool,
    ) -> Option<String> {
        if text.len() > 128 * 1024 {
            return None;
        }
        let root = match PythonJson::parse_outcome(text) {
            ParseOutcome::Value(Value::Object(root)) => root,
            ParseOutcome::Unsupported => return None,
            _ => return Some(String::new()),
        };
        if matches!(root.get("trigger"), Some(Value::String(value)) if value == "refresh_interval")
            && !refresh_unavailable()
        {
            return None;
        }
        Some(super::Renderer::compose([
            ModelName::resolve(&root)?,
            Location::resolve(&root, home, color)?,
            Self::context(&root, color)?,
            Self::session(&root, usage)?,
        ]))
    }

    fn context(root: &Map, color: bool) -> Option<String> {
        let window = root.get("context_window");
        let Some(used) = Self::number(window, "used_percentage")? else {
            return Some(String::new());
        };
        let threshold = Self::number(window, "auto_compact_threshold_percent")?
            .filter(|value| *value != 0.0)
            .unwrap_or(80.0);
        let text = format!("ctx {}%", Self::rounded(used)?);
        Some(if color && used >= threshold {
            format!("\x1b[33m{text}\x1b[0m")
        } else {
            text
        })
    }

    fn session(root: &Map, usage: impl FnOnce(&str) -> Option<String>) -> Option<String> {
        let window = root.get("context_window");
        let mut tokens = Self::number(window, "session_input_tokens")?.unwrap_or(0.0)
            + Self::number(window, "session_output_tokens")?.unwrap_or(0.0);
        let mut cost = Self::number(root.get("cost"), "total_cost_usd")?;
        if (cost.is_none() || tokens == 0.0)
            && root.get("transcript_path").is_some_and(PythonJson::truthy)
        {
            let raw = usage(root.get("transcript_path")?.as_str()?)?;
            let data = match PythonJson::parse_outcome(&raw) {
                ParseOutcome::Value(data) => data,
                ParseOutcome::Invalid => Value::Null,
                ParseOutcome::Unsupported => return None,
            };
            let session = data.get("session");
            if cost.is_none() {
                cost = Self::number(session, "costUsdTicks")?.map(|ticks| ticks / 1e10);
            }
            if tokens == 0.0 {
                tokens = Self::number(session, "totalTokens")?.unwrap_or_default();
            }
        }
        if !tokens.is_finite() {
            return None;
        }
        use std::fmt::Write;
        let mut text = String::new();
        if let Some(cost) = cost.filter(|value| *value >= 0.005) {
            write!(text, "${cost:.2}").ok()?;
        }
        if tokens != 0.0 {
            if !text.is_empty() {
                text.push(' ');
            }
            if tokens >= 1_000_000.0 {
                write!(text, "{:.1}M", tokens / 1_000_000.0).ok()?;
            } else if tokens >= 1_000.0 {
                text.push_str(&Self::rounded(tokens / 1_000.0)?);
                text.push('k');
            } else {
                text.push_str(&Self::rounded(tokens)?);
            }
            text.push_str(" tok");
        }
        Some(text)
    }

    fn number(container: Option<&Value>, key: &str) -> Option<Option<f64>> {
        let Some(Value::Object(container)) = container else {
            return Some(None);
        };
        match container.get(key) {
            Some(Value::Number(value)) => Some(Some(value.as_float().filter(|n| n.is_finite())?)),
            _ => Some(None),
        }
    }

    fn rounded(value: f64) -> Option<String> {
        if !value.is_finite() {
            return None;
        }
        // Python round(float) produces an integer, including zero for -0.5.
        // Beyond 2^52 all finite binary64 values are already integral.
        Some(if value.abs() <= (1_u64 << 52) as f64 {
            (value.round_ties_even() as i64).to_string()
        } else {
            format!("{value:.0}")
        })
    }
}

#[cfg(test)]
mod tests {
    use super::GrokStatusline;

    #[test]
    fn rounds_finite_values_beyond_machine_integers_without_saturation() {
        let input = r#"{"context_window":{"used_percentage":18446744073709551616,"session_input_tokens":-18446744073709551616}}"#;
        let line = GrokStatusline::render(input, "/home", false, |_| None, || false).unwrap();
        assert_eq!(
            line,
            "ctx 18446744073709551616% · -18446744073709551616 tok"
        );
        assert_eq!(GrokStatusline::rounded(-0.5).as_deref(), Some("0"));
        assert!(GrokStatusline::rounded(f64::INFINITY).is_none());
    }

    #[test]
    fn invalid_cache_timestamp_omits_only_the_overlay() {
        for stamp in ["bad", " ", "1__0", "1e"] {
            let raw = serde_json::json!({"fetched_at":stamp,"data":{"week":{"percent":90}}});
            assert_eq!(
                GrokStatusline::plan(&raw.to_string(), 10.0, false).as_deref(),
                Some("")
            );
        }
        let ambiguous = r#"{"fetched_at":"NaN","data":{"week":{"percent":90}}}"#;
        assert!(GrokStatusline::plan(ambiguous, 10.0, false).is_none());
    }

    #[test]
    fn plan_labels_use_character_limits_and_validate_the_whole_name() {
        let raw = r#"{"data":[{"name":"가나다라마바사아자","percent":10},{"name":"가나다라마바사아!","percent":20},{"name":"남은_WEEK","percent":90}]}"#;
        let line = GrokStatusline::plan(raw, 0.0, false).unwrap();
        assert!(line.starts_with("가나다라마바사아 "));
        assert!(line.contains(" · !7d "));
        assert_eq!(line.matches(" · ").count(), 1);
        let invalid = r#"{"data":{"가나다라마바사아!":{"percent":50},"___":{"percent":1}}}"#;
        assert_eq!(
            GrokStatusline::plan(invalid, 0.0, false).as_deref(),
            Some("")
        );
    }

    #[test]
    fn generated_duration_labels_keep_units_and_distinct_windows() {
        let raw = r#"{"data":[{"window_minutes":10000001,"percent":10},{"window_minutes":10000002,"percent":90},{"name":"abcdefghij","percent":30}]}"#;
        let line = GrokStatusline::plan(raw, 0.0, false).unwrap();
        assert!(line.starts_with("10000001m "));
        assert!(line.contains(" · !10000002m "));
        assert!(line.contains(" · abcdefgh "));
        assert_eq!(
            GrokStatusline::plan(raw, 3601.0, false).as_deref(),
            Some("")
        );
        let unsupported = r#"{"data":{"window_minutes":9007199254740992,"percent":10}}"#;
        assert!(GrokStatusline::plan(unsupported, 0.0, false).is_none());
    }

    #[test]
    fn sparse_segments_have_no_empty_separator_or_session_padding() {
        let line = |text| GrokStatusline::render(text, "", false, |_| None, || false).unwrap();
        assert_eq!(line("{}"), "");
        assert_eq!(
            line(r#"{"cwd":"here","cost":{"total_cost_usd":0.005}}"#),
            "here · $0.01"
        );
        assert_eq!(
            line(r#"{"context_window":{"session_output_tokens":1500000}}"#),
            "1.5M tok"
        );
        assert_eq!(
            line(
                r#"{"model":"m","cost":{"total_cost_usd":0.004},"context_window":{"session_input_tokens":1500}}"#
            ),
            "m · 2k tok"
        );
    }

    #[test]
    fn cached_windows_keep_first_label_and_ignore_stale_unsupported_data() {
        let raw = r#"{"fetched_at":10,"data":{"week":{"percent":90},"five_hour":{"percent":10},"seven_day":{"percent":0}}}"#;
        let line = GrokStatusline::plan(raw, 3610.0, false).unwrap();
        assert!(line.starts_with("!7d "));
        assert_eq!(line.matches("7d ").count(), 1);
        assert!(line.contains(" · 5h "));
        let bad = r#"{"fetched_at":10,"data":{"week":{"percent":"bad"}}}"#;
        assert_eq!(
            GrokStatusline::plan(bad, 3610.0, false).as_deref(),
            Some("")
        );
        let ambiguous = bad.replace("bad", "NaN");
        assert!(GrokStatusline::plan(&ambiguous, 3610.0, false).is_none());
        assert_eq!(
            GrokStatusline::plan(&ambiguous, 3611.0, false).as_deref(),
            Some("")
        );
    }

    #[test]
    fn local_cache_timestamp_coercion_obeys_exact_expiry() {
        for (stamp, time) in [
            (r#"" 1_0.5 ""#, 3610.5),
            ("true", 3601.0),
            ("[]", 3600.0),
            ("null", 3600.0),
        ] {
            let raw = format!(r#"{{"fetched_at":{stamp},"data":{{"week":{{"percent":90}}}}}}"#);
            assert!(GrokStatusline::plan(&raw, time, false)
                .unwrap()
                .starts_with("!7d "));
            assert_eq!(
                GrokStatusline::plan(&raw, time + 0.1, false).as_deref(),
                Some("")
            );
        }
        assert!(GrokStatusline::plan(r#"{"fetched_at":"nan","data":{}}"#, 0.0, false).is_none());
    }

    #[test]
    fn invalid_plan_drops_only_the_plan_and_unsupported_numbers_decline() {
        for raw in ["{", "null", "[]", "{}", r#"{"data":null}"#] {
            assert_eq!(GrokStatusline::plan(raw, 100.0, false).as_deref(), Some(""));
        }
        assert!(GrokStatusline::overlay(r#"{"data":NaN}"#).is_none());
    }

    #[test]
    fn malformed_usage_keeps_known_cost_but_declined_read_falls_back() {
        let input = r#"{"transcript_path":"/session/log","cost":{"total_cost_usd":1.25}}"#;
        let line = GrokStatusline::render(input, "/home", false, |_| Some("{".into()), || false);
        assert_eq!(line.as_deref(), Some("$1.25"));
        assert!(GrokStatusline::render(input, "/home", false, |_| None, || false).is_none());
    }
}
