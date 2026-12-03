//! owner: existing RegistryRead ordinary retention-report argument contract;
//! allowed imports: generated policy JSON, Python text, std and serde_json;
//! forbidden imports: target filesystem reads, writes, deletion and policy execution;
//! callers/tests: retention report ingress and sibling parsing tests;
//! verification: offline native argument/default/unsupported-profile tests.
use super::RegistryRead;
use crate::{python_text::PythonText, text::Text};
use serde_json::{json, Value};
use std::{ffi::OsString, path::Path};

impl RegistryRead {
    pub(super) fn retention_policy() -> Option<Value> {
        let value: Value = serde_json::from_str(include_str!(concat!(
            env!("OUT_DIR"),
            "/retention_policy.json"
        )))
        .ok()?;
        Self::retention_policy_supported(&value).then_some(value)
    }

    pub(super) fn retention_policy_supported(policy: &Value) -> bool {
        let Some(row) = policy.as_object() else {
            return false;
        };
        if row.len() != 12
            || policy["schema_version"].as_u64() != Some(1)
            || policy["run_id_length"].as_u64() != Some(32)
            || policy["registry_schema_version"].as_u64() != Some(1)
        {
            return false;
        }
        for name in ["state_dir", "runs_dir"] {
            let Some(text) = policy[name].as_str() else {
                return false;
            };
            if text.is_empty() || text.contains(['/', '\0']) || [".", ".."].contains(&text) {
                return false;
            }
        }
        for name in ["keep", "abandoned_after_seconds", "orphan_after_seconds"] {
            if policy[name].as_i64().is_none() {
                return false;
            }
        }
        for name in [
            "run_states",
            "holding_states",
            "settled_states",
            "finished_phases",
        ] {
            let Some(values) = policy[name].as_array() else {
                return false;
            };
            if !values.iter().all(Value::is_string) {
                return false;
            }
        }
        true
    }

    pub(super) fn retention_report_args(args: &[OsString], policy: &Value) -> Option<Value> {
        let cwd = std::env::current_dir().ok()?;
        let cwd = cwd.to_str()?;
        let mut options = json!({"project":cwd,
            "keep":policy["keep"].as_i64()?.max(0),
            "abandoned_after_seconds":policy["abandoned_after_seconds"].as_i64()?.max(0),
            "orphan_after_seconds":policy["orphan_after_seconds"].as_i64()?.max(0)});
        if args.len() > 64 {
            return None;
        }
        let mut words = args.iter();
        while let Some(word) = words.next() {
            let word = word.to_str()?;
            let (flag, attached) = word
                .split_once('=')
                .map_or((word, None), |(flag, value)| (flag, Some(value)));
            let flag = Self::retention_preview_option(flag)?;
            let value = match attached {
                Some(value) => value,
                None => {
                    let value = words.next()?.to_str()?;
                    // Detached option-like values need argparse's interpreter-specific rules.
                    if let Some(digits) = value.strip_prefix('-') {
                        if digits.is_empty() || !digits.bytes().all(|byte| byte.is_ascii_digit()) {
                            return None;
                        }
                    }
                    value
                }
            };
            if value.len() > 4096 {
                return None;
            }
            match flag {
                "--project" => {
                    if value.starts_with('-') || value.contains('\0') {
                        return None;
                    }
                    if Path::new(value).is_absolute() {
                        options["project"] = json!(value);
                        options.as_object_mut()?.remove("display_project");
                    } else {
                        let display = Text::norm_path(value);
                        options["project"] = json!(Text::join_path(cwd, &display));
                        options["display_project"] = json!(display);
                    }
                }
                "--keep" | "--abandoned-after-seconds" | "--orphan-after-seconds" => {
                    let number = Self::retention_preview_number(value, flag == "--keep")?.max(0);
                    options[&flag[2..].replace('-', "_")] = json!(number);
                }
                _ => return None,
            }
        }
        Some(options)
    }

    fn retention_preview_option(flag: &str) -> Option<&'static str> {
        const OPTIONS: [&str; 6] = [
            "--project",
            "--keep",
            "--abandoned-after-seconds",
            "--orphan-after-seconds",
            "--apply",
            "--help",
        ];
        if !flag.starts_with("--") || flag.len() == 2 {
            return None;
        }
        let mut matches = OPTIONS
            .into_iter()
            .filter(|option| option.starts_with(flag));
        let option = matches.next()?;
        if matches.next().is_some() || matches!(option, "--apply" | "--help") {
            return None;
        }
        Some(option)
    }

    fn retention_preview_number(value: &str, slice_count: bool) -> Option<i64> {
        let value = value.trim_matches(|character: char| {
            if character.is_ascii() {
                matches!(character, ' ' | '\t' | '\n' | '\r' | '\x0b' | '\x0c')
            } else {
                PythonText::whitespace(character)
            }
        });
        let (sign, digits) = match value.strip_prefix('-') {
            Some(digits) => ("-", digits),
            None => ("", value.strip_prefix('+').unwrap_or(value)),
        };
        let mut ascii = sign.to_owned();
        for group in digits.split('_') {
            if group.is_empty() {
                return None;
            }
            for character in group.chars() {
                ascii.push(char::from(b'0' + PythonText::decimal_value(character)?));
            }
        }
        // 640 is the lowest supported nonzero Python digit limit.
        if ascii.len() - sign.len() > 640 {
            return None;
        }
        match ascii.parse() {
            Ok(number) => Some(number),
            // All digits were validated. Python clamps negative keep values
            // to zero and oversized positive slice indices to the list length.
            Err(_) if slice_count => Some(if sign.is_empty() { i64::MAX } else { 0 }),
            Err(_) => None,
        }
    }
}

#[cfg(test)]
#[path = "registry_retention_args_tests.rs"]
mod tests;
