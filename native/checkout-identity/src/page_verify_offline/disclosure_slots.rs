//! owner: disclosure slot formatting; allowed imports: parent report constants, serde_json and std;
//! forbidden imports: I/O, providers and policy decisions; callers/tests: CLI and offline report;
//! verification: ordered slot parity with the literal renderer and malformed positions.

use super::{FOOTER, HEADER};
use serde_json::Value;
use std::fmt::Write;

// CLI disclosures bind every field. Offline rows use two bits for claim
// and reason presence and must leave all unselected positions empty.
pub(crate) fn disclosure_slots(indices: &[Value], presence: Option<&[u8]>) -> Option<String> {
    if !(1..=4096).contains(&indices.len()) {
        return None;
    }
    let mut text = String::with_capacity(HEADER.len() + indices.len() * 20 + FOOTER.len());
    text.push_str(HEADER);
    let mut next = 0;
    for index in indices {
        let index = usize::try_from(index.as_u64()?).ok()?;
        if index < next || index >= 4096 {
            return None;
        }
        let mask = if let Some(codes) = presence {
            if codes.get(next..index)?.iter().any(|&c| c != b'0') {
                return None;
            }
            (*codes.get(index)?).checked_sub(b'0').filter(|&v| v <= 3)?
        } else {
            3
        };
        next = index + 1;
        let claim = if mask & 1 == 0 { "" } else { "\0" };
        let reason = if mask & 2 == 0 { "unverified" } else { "\0" };
        writeln!(text, "- \0: {claim} ({reason})").ok()?;
    }
    if let Some(codes) = presence {
        if codes[next..].iter().any(|&c| c != b'0') {
            return None;
        }
    }
    // Each fixed slot is at most 20 bytes, including both defaults.
    text.push_str(FOOTER);
    Some(text)
}
