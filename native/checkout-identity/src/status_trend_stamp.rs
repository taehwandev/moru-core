//! Owner: UTC normalization for ordinary Spill timestamp strings.
//! Allowed: existing Python whitespace and ISO date/clock grammar.
//! Forbidden: clocks, locale lookup, files, databases and provider APIs.
//! Callers/tests: status_trend_sqlite and synthetic trend report parity.
use crate::{
    overhead_stamp::{date::OverheadStampDate, OverheadStamp},
    python_text::PythonText,
};

const MICROS_PER_SECOND: i64 = 1_000_000;
const MICROS_PER_DAY: i64 = 86_400 * MICROS_PER_SECOND;

pub(super) fn utc(raw: &str) -> Option<String> {
    let text = raw.trim_matches(PythonText::whitespace);
    if text.is_empty() {
        return Some(String::new());
    }
    // The shared parser knows the build interpreter's ISO grammar. Reject
    // noncanonical offset components here as before, without expanding
    // reduced precision clocks or re-parsing fractional digits.
    if let Some(time) = text.get(11..) {
        if let Some(index) = time.find(['+', '-']) {
            let offset = &time[index + 1..];
            let whole = offset.split(['.', ',']).next()?;
            if whole.split(':').skip(1).any(|part| {
                part.len() != 2 || !part.as_bytes()[0].is_ascii_digit() || part.as_bytes()[0] > b'5'
            }) {
                return None;
            }
        }
    }
    let ticks = match OverheadStamp::parse(text)? {
        Some(stamp) => stamp.ticks(),
        // datetime.fromisoformat raises ValueError for invalid fields in
        // these forms. The reference returns the stripped source unchanged.
        None if plain_calendar_form(text) => return Some(text.to_owned()),
        None => return None,
    };
    let date = OverheadStampDate::from_ordinal(ticks.div_euclid(MICROS_PER_DAY))?;
    let within_day = ticks.rem_euclid(MICROS_PER_DAY);
    let seconds = within_day / MICROS_PER_SECOND;
    let micros = within_day % MICROS_PER_SECOND;
    let fraction = if micros == 0 {
        String::new()
    } else {
        format!(".{micros:06}")
    };
    Some(format!(
        "{:04}-{:02}-{:02}T{:02}:{:02}:{:02}{fraction}+00:00",
        date.year,
        date.month,
        date.day,
        seconds / 3600,
        (seconds / 60) % 60,
        seconds % 60,
    ))
}

fn plain_calendar_form(text: &str) -> bool {
    let bytes = text.as_bytes();
    if !matches!(bytes.len(), 10 | 13 | 16 | 19) {
        return false;
    }
    // Midnight rollover at the upper calendar bound is interpreter-specific.
    if bytes.get(11..13) == Some(b"24") {
        return false;
    }
    bytes.iter().enumerate().all(|(index, &b)| match index {
        4 | 7 => b == b'-',
        10 => matches!(b, b'T' | b' '),
        13 | 16 => b == b':',
        _ => b.is_ascii_digit(),
    })
}

#[cfg(test)]
mod tests {
    use super::utc;

    #[test]
    fn fractional_offsets_and_profile_specific_forms() {
        assert_eq!(
            utc("2026-10-05T10:01:00.1Z").as_deref(),
            (env!("MORU_ISO_GRAMMAR") == "expanded").then_some("2026-10-05T10:01:00.100000+00:00")
        );
        assert_eq!(
            utc("2024-03-01T00:00:00.000001+00:00:01.000002").as_deref(),
            Some("2024-02-29T23:59:58.999999+00:00")
        );
        assert_eq!(
            utc("2024-03-01T00:00:00.123456789+01:30").as_deref(),
            (env!("MORU_ISO_GRAMMAR") == "expanded").then_some("2024-02-29T22:30:00.123456+00:00")
        );
        assert_eq!(
            utc("2024-03-01T24:00").as_deref(),
            (env!("MORU_ISO_MIDNIGHT") == "rollover").then_some("2024-03-02T00:00:00+00:00")
        );
        assert!(utc("0001-01-01T00:00:00+01:00").is_none());
    }

    #[test]
    fn reduced_precision_preserves_calendar_boundaries() {
        for (raw, expected) in [
            ("2024-02-29", "2024-02-29T00:00:00+00:00"),
            ("2024-01-01T00+00:00:01", "2023-12-31T23:59:59+00:00"),
            ("2024-02-29 23-01:15", "2024-03-01T00:15:00+00:00"),
            ("2024-01-01T09Z", "2024-01-01T09:00:00+00:00"),
            ("2024-03-01T00:15+01:00", "2024-02-29T23:15:00+00:00"),
            (" 2024-12-31 23:59Z ", "2024-12-31T23:59:00+00:00"),
            (" 2025-02-29 ", "2025-02-29"),
            ("2024-01-01T25", "2024-01-01T25"),
            ("2024-01-01 12:60", "2024-01-01 12:60"),
            ("2024-01-01T12:00:60", "2024-01-01T12:00:60"),
        ] {
            assert_eq!(utc(raw).as_deref(), Some(expected));
        }
        for invalid in [
            "2024-13-41T12:00:00.123",
            "2024-01-01T12:00+08:60",
            "9999-12-31T24:00",
            "2024-01-01T12+00:00:60",
        ] {
            assert_eq!(utc(invalid), None);
        }
    }
}
