//! owner: HqArchiveRetentionPolicy; allowed imports: serde_json;
//! forbidden imports: filesystem, process, environment, clocks, archive writers;
//! callers/tests: native/checkout-identity/src/hq_archive_policy.rs, hq_archive_policy_tests.rs;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_hq_archive tests.test_agent_hq_archive_policy_native.

use serde_json::{json, Map, Value};

pub(super) struct HqArchiveRetentionPolicy;

impl HqArchiveRetentionPolicy {
    pub(super) fn classify(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let kind = obj.get("kind")?.as_str()?;
        let key = obj.get("key")?.as_str()?;
        let row = obj.get("row")?.as_object()?;
        match kind {
            "run" => classify_run(obj, key, row),
            "lead_receipt" => classify_lead_receipt(obj, key, row),
            "sub_request" => classify_sub_request(obj, row),
            _ => None,
        }
    }
}

fn opt_str<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(s)) => Some(Some(s.as_str())),
        _ => None,
    }
}

fn parse_u32(bytes: &[u8]) -> Option<u32> {
    if bytes.is_empty() || !bytes.iter().all(u8::is_ascii_digit) {
        return None;
    }
    let mut acc = 0u32;
    for &b in bytes {
        acc = acc.checked_mul(10)?.checked_add(u32::from(b - b'0'))?;
    }
    Some(acc)
}

fn max_day(year: i64, month: u32) -> u32 {
    match month {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 => {
            if (year % 4 == 0 && year % 100 != 0) || year % 400 == 0 {
                29
            } else {
                28
            }
        }
        _ => 0,
    }
}

fn days_from_civil(year: i64, month: u32, day: u32) -> i64 {
    let y = year - i64::from(month <= 2);
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = (y - era * 400) as u64;
    let m = u64::from(month);
    let doy = (153 * (if m > 2 { m - 3 } else { m + 9 }) + 2) / 5 + u64::from(day) - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146097 + doe as i64 - 719468
}

fn parse_iso_utc_us(value: &str) -> Option<(i64, String)> {
    let bytes = value.as_bytes();
    if bytes.len() < 17 || bytes[4] != b'-' || bytes[7] != b'-' || bytes[13] != b':' {
        return None;
    }
    if !matches!(bytes[10], b'T' | b't' | b' ') {
        return None;
    }
    let year = i64::from(parse_u32(&bytes[0..4])?);
    let month = parse_u32(&bytes[5..7])?;
    let day = parse_u32(&bytes[8..10])?;
    let hour = parse_u32(&bytes[11..13])?;
    let minute = parse_u32(&bytes[14..16])?;
    if year < 1 || !(1..=12).contains(&month) || day < 1 || day > max_day(year, month) {
        return None;
    }
    if hour > 23 || minute > 59 {
        return None;
    }
    let mut pos = 16usize;
    let sec = if bytes.get(pos) == Some(&b':') {
        if pos + 3 > bytes.len() {
            return None;
        }
        let s = parse_u32(&bytes[pos + 1..pos + 3])?;
        if s > 59 {
            return None;
        }
        pos += 3;
        s
    } else {
        0
    };
    let micros = if bytes.get(pos) == Some(&b'.') {
        pos += 1;
        let start = pos;
        while pos < bytes.len() && bytes[pos].is_ascii_digit() {
            pos += 1;
        }
        let len = pos - start;
        if len == 0 || len > 6 {
            return None;
        }
        let mut frac = i64::from(parse_u32(&bytes[start..pos])?);
        for _ in len..6 {
            frac *= 10;
        }
        frac
    } else {
        0
    };
    let tz_secs: i64 = match bytes.get(pos) {
        Some(&b'Z' | &b'z') if pos + 1 == bytes.len() => 0,
        Some(&sign @ (b'+' | b'-')) => {
            let rest = &bytes[pos + 1..];
            let (oh, om) = if rest.len() == 5 && rest[2] == b':' {
                (parse_u32(&rest[0..2])?, parse_u32(&rest[3..5])?)
            } else if rest.len() == 4 {
                (parse_u32(&rest[0..2])?, parse_u32(&rest[2..4])?)
            } else {
                return None;
            };
            if oh > 23 || om > 59 {
                return None;
            }
            let mag = i64::from(oh) * 3600 + i64::from(om) * 60;
            if sign == b'-' {
                -mag
            } else {
                mag
            }
        }
        _ => return None,
    };
    let days = i128::from(days_from_civil(year, month, day));
    let secs = days * 86_400 + i128::from(hour) * 3600 + i128::from(minute) * 60 + i128::from(sec)
        - i128::from(tz_secs);
    let epoch_us = i64::try_from(secs * 1_000_000 + i128::from(micros)).ok()?;
    Some((epoch_us, format!("{year:04}-{month:02}")))
}

fn is_falsy_json(val: Option<&Value>) -> bool {
    match val {
        None | Some(Value::Null) | Some(Value::Bool(false)) => true,
        Some(Value::String(s)) => s.is_empty(),
        Some(Value::Number(n)) => n.as_i64() == Some(0),
        Some(Value::Array(a)) => a.is_empty(),
        Some(Value::Object(m)) => m.is_empty(),
        _ => false,
    }
}

fn classify_run(obj: &Map<String, Value>, key: &str, row: &Map<String, Value>) -> Option<Value> {
    let cutoff = obj.get("cutoff_epoch_us")?.as_i64()?;
    let parsed = row
        .get("finishedAt")
        .and_then(Value::as_str)
        .and_then(parse_iso_utc_us);
    let month = parsed.as_ref().map(|(_, m)| m.clone());
    let reason = if row.get("runId").and_then(Value::as_str) != Some(key) {
        Some("run_id_mismatch")
    } else if !matches!(
        row.get("state").and_then(Value::as_str),
        Some("done" | "failed" | "stopped")
    ) {
        Some("active_or_unknown_state")
    } else if !parsed.is_some_and(|(ts, _)| ts < cutoff) {
        Some("missing_or_unexpired_timestamp")
    } else if row.get("sessionClosed") != Some(&Value::Bool(true))
        && !is_falsy_json(row.get("sessionId"))
    {
        Some("open_session")
    } else {
        None
    };
    Some(json!({"eligible": reason.is_none(), "reason": reason, "archive_month": month}))
}

fn classify_lead_receipt(
    obj: &Map<String, Value>,
    key: &str,
    row: &Map<String, Value>,
) -> Option<Value> {
    let cutoff = obj.get("cutoff_epoch_us")?.as_i64()?;
    let source = opt_str(obj, "request_source")?;
    let reported = obj.get("reported_marker_present")?.as_bool()?;
    let parsed = row
        .get("doneAt")
        .and_then(Value::as_str)
        .and_then(parse_iso_utc_us);
    let month = parsed.as_ref().map(|(_, m)| m.clone());
    let reason = if row.get("id").and_then(Value::as_str) != Some(key) {
        Some("receipt_id_mismatch")
    } else if !matches!(
        row.get("state").and_then(Value::as_str),
        Some("done" | "failed")
    ) {
        Some("active_or_unknown_state")
    } else if !parsed.is_some_and(|(ts, _)| ts < cutoff) {
        Some("missing_or_unexpired_timestamp")
    } else if source != Some("direct") && !reported {
        Some("unreported_leader_result")
    } else {
        None
    };
    Some(json!({"eligible": reason.is_none(), "reason": reason, "archive_month": month}))
}

fn classify_sub_request(obj: &Map<String, Value>, _row: &Map<String, Value>) -> Option<Value> {
    let filename = obj.get("filename")?.as_str()?;
    let run_present = obj.get("run_present")?.as_bool()?;
    let live_exists = obj.get("live_request_exists")?.as_bool()?;
    let waiting_exists = obj.get("waiting_request_exists")?.as_bool()?;
    let reason = if !filename.ends_with(".processed.json") {
        Some("not_processed")
    } else if !run_present {
        Some("missing_run")
    } else if live_exists || waiting_exists {
        Some("active_sub_request_file")
    } else {
        None
    };
    Some(json!({"eligible": reason.is_none(), "reason": reason, "archive_month": Value::Null}))
}
