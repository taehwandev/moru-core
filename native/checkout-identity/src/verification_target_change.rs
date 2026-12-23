//! owner: verification target change detection via git status, SHA-256 baseline, and non-git mtime checks.
//! allowed imports: serde_json, sha2, and read-only std filesystem/time helpers.
//! forbidden imports: process execution, lifecycle writes, git mutations, and approval bypasses.
//! callers/tests: agent_verification_command, test_agent_verification_command, test_agent_repair_verification.
//! verification: SHA-256 required_docs mismatch and ISO-8601 preflight timestamp comparison.

use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    path::{Path, PathBuf},
    time::UNIX_EPOCH,
};

pub(super) fn target_changed(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let root = Path::new(obj.get("root")?.as_str()?);
    let target = Path::new(obj.get("target")?.as_str()?);
    if target.strip_prefix(root).is_err() {
        return Some(json!({"changed": false}));
    }
    let git_rc = obj.get("git_status_returncode")?.as_i64()?;
    let git_stdout = obj.get("git_status_stdout")?.as_str()?;
    if git_rc == 0 && !git_stdout.trim().is_empty() {
        return Some(json!({"changed": true}));
    }
    let target_relative = obj.get("target_relative")?.as_str()?;
    let Some(preflight) = obj.get("preflight").and_then(Value::as_object) else {
        return Some(json!({"changed": false}));
    };
    if target_relative.is_empty() {
        return Some(json!({"changed": false}));
    }
    if let Some(baseline_sha) = required_doc_sha256(preflight, target_relative) {
        let bytes = fs::read(target).ok()?;
        let digest = format!("{:x}", Sha256::digest(&bytes));
        if obj.get("include_digest") == Some(&Value::Bool(true)) {
            return Some(json!({"changed": digest != baseline_sha, "current_sha256": digest}));
        }
        return Some(json!({"changed": digest != baseline_sha}));
    }
    if git_rc == 0 {
        return Some(json!({"changed": false}));
    }
    let project_str = preflight
        .get("project")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim();
    if project_str.is_empty() {
        return Some(json!({"changed": false}));
    }
    let project_root = fs::canonicalize(expand_tilde(project_str)?).ok()?;
    let canon_root = fs::canonicalize(root).ok()?;
    if canon_root == project_root
        && preflight
            .get("git_status")
            .and_then(|g| g.get("review_only"))
            != Some(&Value::Bool(true))
    {
        return Some(json!({"changed": false}));
    }
    let timestamp = preflight
        .get("timestamp")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim();
    if timestamp.is_empty() {
        return Some(json!({"changed": false}));
    }
    let started_ns = parse_iso8601_utc_nanos(timestamp)?;
    let Ok(mtime) = fs::metadata(target).and_then(|m| m.modified()) else {
        return Some(json!({"changed": false}));
    };
    let dur = mtime.duration_since(UNIX_EPOCH).ok()?;
    let modified_ns = (dur.as_secs() as i128) * 1_000_000_000 + (dur.subsec_nanos() as i128);
    // Python rounds a float timestamp to microseconds. Defer near ties and
    // distant epochs where float precision is coarser to the reference reader.
    if dur.as_secs() >= (1u64 << 33) || (modified_ns - started_ns).abs() <= 2_000 {
        return None;
    }
    if obj.get("include_digest") == Some(&Value::Bool(true)) {
        return Some(
            json!({"changed": modified_ns > started_ns, "timestamp":timestamp,
            "modified_ns":u64::try_from(modified_ns).ok()?}),
        );
    }
    Some(json!({"changed": modified_ns > started_ns}))
}

fn required_doc_sha256<'a>(
    preflight: &'a serde_json::Map<String, Value>,
    target_relative: &str,
) -> Option<&'a str> {
    preflight
        .get("execution_snapshot")?
        .get("required_docs")?
        .as_array()?
        .iter()
        .find(|item| item.get("path").and_then(Value::as_str) == Some(target_relative))?
        .get("sha256")?
        .as_str()
        .filter(|s| !s.is_empty())
}

fn expand_tilde(raw: &str) -> Option<PathBuf> {
    if raw == "~" {
        return Some(PathBuf::from(env::var_os("HOME")?));
    }
    if let Some(rest) = raw.strip_prefix("~/") {
        return Some(PathBuf::from(env::var_os("HOME")?).join(rest));
    }
    Some(PathBuf::from(raw))
}

fn parse_iso8601_utc_nanos(input: &str) -> Option<i128> {
    if !input.is_ascii() {
        return None;
    }
    let (core, offset_secs) = input
        .strip_suffix('Z')
        .map(|base| (base, 0i64))
        .or_else(|| {
            if input.len() >= 19 {
                let tail = &input[19..];
                if let Some(pos) = tail.rfind(|c| c == '+' || c == '-') {
                    let sign = if tail.as_bytes()[pos] == b'-' { -1 } else { 1 };
                    let (hh, mm) = tail[pos + 1..].split_once(':')?;
                    if hh.len() != 2
                        || mm.len() != 2
                        || !hh.bytes().chain(mm.bytes()).all(|b| b.is_ascii_digit())
                    {
                        return None;
                    }
                    let (hours, minutes) = (hh.parse::<i64>().ok()?, mm.parse::<i64>().ok()?);
                    if hours > 23 || minutes > 59 {
                        return None;
                    }
                    let offset = sign * (hours * 3600 + minutes * 60);
                    return Some((&input[..19 + pos], offset));
                }
            }
            Some((input, 0))
        })?;
    let (dt, frac_ns) = match core.split_once('.') {
        // Older Python interpreters accept only milliseconds or microseconds.
        // Let the active interpreter decide other fractional widths.
        Some((base, frac)) if frac.bytes().all(|b| b.is_ascii_digit()) => {
            let scale = match frac.len() {
                3 => 1_000_000,
                6 => 1_000,
                _ => return None,
            };
            (base, frac.parse::<i128>().ok()? * scale)
        }
        Some(_) => return None,
        None => (core, 0i128),
    };
    if dt.len() != 19 || !matches!(dt.as_bytes()[10], b'T' | b' ') {
        return None;
    }
    if !dt.bytes().enumerate().all(|(i, b)| match i {
        4 | 7 => b == b'-',
        10 => true,
        13 | 16 => b == b':',
        _ => b.is_ascii_digit(),
    }) {
        return None;
    }
    let y: i64 = dt[0..4].parse().ok()?;
    let m: u32 = dt[5..7].parse().ok()?;
    let d: u32 = dt[8..10].parse().ok()?;
    let hh: i64 = dt[11..13].parse().ok()?;
    let mm: i64 = dt[14..16].parse().ok()?;
    let ss: i64 = dt[17..19].parse().ok()?;
    let leap = y % 4 == 0 && (y % 100 != 0 || y % 400 == 0);
    let last = match m {
        2 if leap => 29,
        2 => 28,
        4 | 6 | 9 | 11 => 30,
        1..=12 => 31,
        _ => return None,
    };
    if y == 0 || !(1..=last).contains(&d) || hh > 23 || mm > 59 || ss > 59 {
        return None;
    }
    let secs = days_from_civil(y, m, d) * 86_400 + hh * 3600 + mm * 60 + ss - offset_secs;
    // Zone conversion must stay inside Python datetime's UTC year range.
    if !(days_from_civil(1, 1, 1) * 86_400..days_from_civil(10000, 1, 1) * 86_400).contains(&secs) {
        return None;
    }
    Some((secs as i128) * 1_000_000_000 + frac_ns)
}

fn days_from_civil(y: i64, m: u32, d: u32) -> i64 {
    let y = y - i64::from(m <= 2);
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let m = i64::from(m);
    let doy = (153 * (m + if m > 2 { -3 } else { 9 }) + 2) / 5 + i64::from(d) - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + doe - 719_468
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn invalid_dates_and_offsets_defer_to_reference() {
        for stamp in [
            "2025-02-29T00:00:00Z",
            "2026-04-31T00:00:00Z",
            "0000-01-01T00:00:00Z",
            "2026/01/01T00:00:00Z",
            "2026-01-01T00:00:00+24:00",
            "0001-01-01T00:00:00+01:00",
            "1970-01-01T00:00:00.1Z",
            "1970-01-01T00:00:00.123456789Z",
            "9999-12-31T23:59:59-01:00",
            "2026-01-01T00:00:00+999999999999999999:30",
        ] {
            assert_eq!(parse_iso8601_utc_nanos(stamp), None);
        }
        assert!(parse_iso8601_utc_nanos("2024-02-29T00:00:00Z").is_some());
        assert_eq!(
            parse_iso8601_utc_nanos("1970-01-01T00:00:00.123Z"),
            Some(123_000_000)
        );
        assert_eq!(
            parse_iso8601_utc_nanos("1970-01-01T00:00:00.123456Z"),
            Some(123456000)
        );
    }

    #[test]
    fn first_matching_entry_controls_baseline_even_when_empty() {
        let input = json!({"execution_snapshot":{"required_docs":[
            {"path":"a"}, {"path":"a","sha256":"later"}
        ]}});
        assert_eq!(required_doc_sha256(input.as_object().unwrap(), "a"), None);
    }

    #[test]
    fn parses_iso8601_and_detects_sha256_change() {
        assert_eq!(parse_iso8601_utc_nanos("1970-01-01T00:00:00Z"), Some(0));
        assert_eq!(
            parse_iso8601_utc_nanos("1970-01-01T09:00:00+09:00"),
            Some(0)
        );
        let dir = std::env::temp_dir().join(format!("moru-vtchg-{}", std::process::id()));
        let _ = fs::create_dir_all(&dir);
        let file = dir.join("doc.md");
        fs::write(&file, "hello\n").unwrap();
        let sha = format!("{:x}", Sha256::digest(b"hello\n"));
        let unchanged = target_changed(&json!({
            "root": dir.to_string_lossy(),
            "target": file.to_string_lossy(),
            "git_status_returncode": 0,
            "git_status_stdout": "",
            "target_relative": "doc.md",
            "preflight": {"execution_snapshot": {"required_docs": [{"path": "doc.md", "sha256": sha}]}}
        }))
        .unwrap();
        assert_eq!(unchanged, json!({"changed": false}));
        let _ = fs::remove_dir_all(&dir);
    }
}
