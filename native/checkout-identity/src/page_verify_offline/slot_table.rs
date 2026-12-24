//! owner: positional verdict table rendering for round and CLI reports;
//! allowed imports: parent projection formatting and bounds;
//! forbidden imports: file reads, JSON parsing and policy;
//! callers/tests: page_verify_output and projection tests; verification: literal parity and size limits.

use super::{append_result, MAX_INPUT, TABLE_HEADER};

pub(crate) fn slot_table(failures: impl ExactSizeIterator<Item = bool>) -> Option<String> {
    // Both verdicts occupy four bytes. Charge the old compact JSON array,
    // including both escaped NULs, without materializing its placeholder rows.
    const ROW_BYTES: usize = r#"{"id":"\u0000","verdict":"pass","reason":"\u0000"},"#.len();
    let count = failures.len();
    if !(1..=4096).contains(&count) || 1 + count * ROW_BYTES > MAX_INPUT {
        return None;
    }
    let mut table = String::with_capacity(TABLE_HEADER.len() + count * 17);
    table.push_str(TABLE_HEADER);
    for failed in failures {
        let verdict = if failed { "fail" } else { "pass" };
        append_result(&mut table, "\0", verdict, "\0")?;
    }
    Some(table)
}
