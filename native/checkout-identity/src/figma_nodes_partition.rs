//! owner: Figma nodes query partition; allowed imports: serde_json;
//! forbidden imports: network and filesystem; callers/tests: extraction rows
//! dispatch and inline fixtures; verification: Python urlencode parity.
use serde_json::{json, Value};

pub(super) fn partition(input: &Value) -> Option<Value> {
    let [ids, max_batch_size, max_query_chars] = input.as_array()?.as_slice() else {
        return None;
    };
    let max_batch_size = usize::try_from(max_batch_size.as_i64()?.max(1)).ok()?;
    let max_query_chars = usize::try_from(max_query_chars.as_i64()?.max(0)).ok()?;
    let mut sizes = Vec::new();
    let mut count = 0;
    let mut length = 4; // ids=
    for id in ids.as_array()? {
        let encoded_id = id.as_str()?.bytes().map(encoded_byte_length).sum::<usize>();
        // Commas in the joined value become %2C.
        if count > 0 && (count == max_batch_size || length + 3 + encoded_id > max_query_chars) {
            sizes.push(count);
            count = 0;
            length = 4;
        }
        length += encoded_id + if count == 0 { 0 } else { 3 };
        count += 1;
    }
    if count > 0 {
        sizes.push(count);
    }
    Some(json!(sizes))
}

fn encoded_byte_length(byte: u8) -> usize {
    if byte.is_ascii_alphanumeric() || b"-_.~ ".contains(&byte) {
        1
    } else {
        3
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn matches_quote_plus_and_keeps_oversized_singletons() {
        let ids = json!(["a ~*+", "é", "x"]);
        assert_eq!(partition(&json!([ids, 100, 22])), Some(json!([2, 1])));
        assert_eq!(partition(&json!([ids, 100, 21])), Some(json!([1, 2])));
        assert_eq!(partition(&json!([ids, 0, 1])), Some(json!([1, 1, 1])));
        assert_eq!(
            partition(&json!([["", "", ""], 2, 100])),
            Some(json!([2, 1]))
        );
        assert_eq!(partition(&json!([[], 100, 7000])), Some(json!([])));
    }
}
