//! Owner: boolean operators in literal jq filters. Allowed imports: sibling jq.
//! Forbidden imports: execution, loaders, environment and filesystem.
//! Callers/tests: FileQuery, test_native_pretool_bash, test_native_pretool_queries.
//! Verification: silent projections and byte-preserving replay on unsafe neighbours.

use super::jq;

pub(super) fn data_projection(filter: &str) -> bool {
    if jq::projection(filter) {
        return true;
    }
    if filter.contains('\\') || !(filter.contains(" and ") || filter.contains(" or ")) {
        return false;
    }
    // Only the operands matter for the read proof. Use the existing binary
    // expression grammar for both sides. This string never reaches jq or Python.
    let mut shape = String::with_capacity(filter.len());
    let mut quoted = false;
    let mut rest = filter;
    while !rest.is_empty() {
        if !quoted {
            if let Some(tail) = rest
                .strip_prefix(" and ")
                .or_else(|| rest.strip_prefix(" or "))
            {
                shape.push_str(" == ");
                rest = tail;
                continue;
            }
        }
        let Some(ch) = rest.chars().next() else {
            return false;
        };
        if ch == '"' {
            quoted = !quoted;
        }
        shape.push(ch);
        rest = &rest[ch.len_utf8()..];
    }
    !quoted && jq::projection(&shape)
}
