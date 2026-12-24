//! owner: bounded overhead reply encoding; allowed imports: std and serde_json; forbidden imports: filesystem, network and stdout; callers/tests: OverheadProcess and envelope fixtures; verification: exact bytes, cap and invalid final row
use serde_json::Value;
use std::io::{self, Write};

const LIMIT: usize = 1024 * 1024;

// Keep the complete response private until every row and the newline fit.
pub(super) struct Reply(Vec<u8>);

impl Write for Reply {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        if bytes.len() > LIMIT - self.0.len() {
            return Err(io::ErrorKind::InvalidData.into());
        }
        self.0.extend_from_slice(bytes);
        Ok(bytes.len())
    }
    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

impl Reply {
    fn start() -> Self {
        Self(br#"{"schema_version":1,"result":"#.to_vec())
    }
    fn finish(mut self) -> Option<Vec<u8>> {
        self.write_all(b"}\n").ok()?;
        Some(self.0)
    }
    pub(super) fn single(value: Value) -> Option<Vec<u8>> {
        let mut reply = Self::start();
        serde_json::to_writer(&mut reply, &value).ok()?;
        reply.finish()
    }
    pub(super) fn sessions(rows: impl ExactSizeIterator<Item = Option<Value>>) -> Option<Vec<u8>> {
        let count = rows.len();
        if !(2..=8).contains(&count) {
            return None;
        }
        let mut reply = Self::start();
        reply.write_all(br#"{"sessions":["#).ok()?;
        // All replay indices are one digit. Replacing the largest encoded
        // row saves the most bytes per replay, keeping earlier rows on ties.
        let fallback = |index| {
            serde_json::json!({"fallback":index})
                .to_string()
                .into_bytes()
        };
        let mut used = reply.0.len() + count - 1 + b"]}}\n".len();
        let mut parts = Vec::with_capacity(count);
        for (index, item) in rows.enumerate() {
            let mut part = Self(Vec::new());
            // A malformed request still declines the entire batch, including
            // when it follows a row that already exhausted the writer.
            let row = item?;
            if let Err(error) = serde_json::to_writer(&mut part, &row) {
                if !error.is_io() {
                    return None;
                }
                // Reply::write fails only on the byte cap.
                part.0 = fallback(index);
            }
            used += part.0.len();
            parts.push(part.0);
            while used > LIMIT {
                let (slot, largest) = parts.iter_mut().enumerate().max_by_key(|(_, p)| p.len())?;
                let marker = fallback(slot);
                if largest.len() <= marker.len() {
                    return None;
                }
                used -= largest.len() - marker.len();
                *largest = marker;
            }
        }
        reply.0.reserve_exact(used - reply.0.len());
        for (index, bytes) in parts.into_iter().enumerate() {
            if index != 0 {
                reply.write_all(b",").ok()?;
            }
            reply.write_all(&bytes).ok()?;
        }
        reply.write_all(b"]}").ok()?;
        reply.finish()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn matches_envelope_bytes_and_discards_invalid_tail() {
        let rows = [json!({"file":"한\n\""}), json!({"fallback":1})];
        let expected = json!({"schema_version":1,"result":{"sessions":rows}});
        assert_eq!(
            Reply::sessions(rows.iter().cloned().map(Some)).unwrap(),
            format!("{expected}\n").into_bytes()
        );
        assert!(Reply::sessions([Some(json!(1)), None].into_iter()).is_none());
    }

    #[test]
    fn cap_includes_escaped_strings_and_newline() {
        let room = LIMIT - Reply::single(json!("")).unwrap().len();
        assert_eq!(Reply::single(json!("x".repeat(room))).unwrap().len(), LIMIT);
        assert!(Reply::single(json!("x".repeat(room + 1))).is_none());
        assert!(Reply::sessions([Some(json!("\n".repeat(LIMIT / 2)))].into_iter()).is_none());
    }

    fn batch(rows: &[Value]) -> Vec<u8> {
        Reply::sessions(rows.iter().cloned().map(Some)).unwrap()
    }

    fn expected(rows: &[Value]) -> Vec<u8> {
        let value = json!({"schema_version":1,"result":{"sessions":rows}});
        format!("{value}\n").into_bytes()
    }

    #[test]
    fn exact_batch_cap_preserves_wire_bytes_and_overflow_defers_only_one_row() {
        let mut rows = [
            json!({"row":""}),
            json!({"file":"한글\n\""}),
            json!({"fallback":2}),
        ];
        let space = LIMIT - expected(&rows).len();
        let mut text = "\n".repeat(space / 2);
        if space % 2 != 0 {
            text.push('x');
        }
        rows[0]["row"] = json!(text);
        assert_eq!(expected(&rows).len(), LIMIT);
        assert!(batch(&rows) == expected(&rows));
        text.push('x');
        rows[0]["row"] = json!(text);
        let actual = batch(&rows);
        rows[0] = json!({"fallback":0});
        assert_eq!(actual, expected(&rows));
    }

    #[test]
    fn oversized_rows_do_not_hide_later_invalid_input_or_valid_neighbors() {
        let large = json!({"row":"\0".repeat(LIMIT / 6 + 1)});
        for slot in [0, 3, 7] {
            let mut rows: Vec<_> = (0..8).map(|i| json!({"position":i})).collect();
            rows[slot] = large.clone();
            let actual = batch(&rows);
            rows[slot] = json!({"fallback":slot});
            assert_eq!(actual, expected(&rows));
        }
        assert!(Reply::sessions([Some(large), None].into_iter()).is_none());
    }

    #[test]
    fn cumulative_pressure_keeps_the_most_rows_and_prefers_earlier_ties() {
        let medium = json!({"data":"x".repeat(400_000)});
        let large = json!({"data":"x".repeat(700_000)});
        let mut rows = [large, medium.clone(), medium.clone(), medium];
        let actual = batch(&rows);
        rows[0] = json!({"fallback":0});
        rows[3] = json!({"fallback":3});
        assert!(actual == expected(&rows));
    }
}
