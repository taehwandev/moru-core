//! owner: score distinct lowered search fields indexed by Unicode scalar;
//! allowed imports: serde_json and std collections;
//! forbidden imports: filesystem, retrieval, processes and ranking policy;
//! callers/tests: OfflineScore and OfflineFieldPoolTests;
//! verification: literal phrase boundaries, scalar order and shared expansion budget.
use serde_json::Value;
use std::collections::HashSet;

const RADIX: usize = 95;

fn digit(byte: u8) -> Option<usize> {
    (b' '..=b'~')
        .contains(&byte)
        .then(|| usize::from(byte - b' '))
}

// Score one complete field at a time. The caller has already applied
// whole-string casing, so adjacent characters must not be folded again.
pub(super) fn scores(
    alphabet: &str,
    pool: &[Value],
    score: impl Fn(&str) -> Option<i64>,
) -> Option<Vec<i64>> {
    let table: Vec<_> = alphabet.chars().take(RADIX * RADIX + 1).collect();
    if table.is_empty()
        || table.len() > RADIX * RADIX
        || table.iter().collect::<HashSet<_>>().len() != table.len()
    {
        return None;
    }
    let mut remaining = 256 * 1024usize;
    let mut used = 0;
    let mut text = String::new();
    let mut values = Vec::with_capacity(pool.len());
    for field in pool {
        let codes = field.get("order")?.as_str()?.as_bytes();
        if field.as_object()?.len() != 1 || codes.len() % 2 != 0 {
            return None;
        }
        remaining = remaining.checked_sub(codes.len() / 2)?;
        text.clear();
        for pair in codes.chunks_exact(2) {
            let slot = digit(pair[0])? * RADIX + digit(pair[1])?;
            if slot > used {
                return None;
            }
            text.push(*table.get(slot)?);
            used += usize::from(slot == used);
        }
        values.push(score(&text)?);
    }
    (used == table.len()).then_some(values)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::workflow_offline_score::OfflineScore;
    use serde_json::json;

    #[test]
    fn score_phrases_across_adjacent_codes_and_refuse_mixed_dictionaries() {
        let query = json!({
            "raw":[["한😀"],2],"expanded":[["😀한"],1],"rows":[[-1,[0,1,0,2]]],
            "field_alphabet":"한😀","field_pool":[{"order":""},{"order":"   !"},{"order":" !   !"}]
        });
        assert_eq!(OfflineScore::batch(&query), Some(json!([8])));
        for key in ["field_words", "field_chunks"] {
            let mut mixed = query.clone();
            mixed[key] = json!([]);
            assert!(OfflineScore::batch(&mixed).is_none());
        }
        for invalid in [
            json!(" !"),
            json!(" "),
            json!("  \u{7f} "),
            json!("   \""),
            json!(false),
        ] {
            let mut bad = query.clone();
            bad["field_pool"][1]["order"] = invalid;
            assert!(OfflineScore::batch(&bad).is_none());
        }
        for table in ["한한", "한", "한😀a", ""] {
            let mut bad = query.clone();
            bad["field_alphabet"] = json!(table);
            assert!(OfflineScore::batch(&bad).is_none());
        }
    }

    #[test]
    fn bound_all_fields_together_and_allow_the_second_digit_to_roll_over() {
        let mut pool = vec![json!({"order":"  ".repeat(256*1024)})];
        let width = |s: &str| Some(s.len() as i64);
        assert_eq!(scores("😀", &pool, width), Some(vec![1048576]));
        pool.push(json!({"order":"  "}));
        assert!(scores("😀", &pool, width).is_none());
        let table: String = (0..96)
            .map(|i| char::from_u32(0xac00 + i).unwrap())
            .collect();
        let codes: String = (b' '..=b'~').flat_map(|b| [' ', char::from(b)]).collect();
        assert_eq!(
            scores(&table, &[json!({"order":codes+"! "})], width),
            Some(vec![288])
        );
    }
}
