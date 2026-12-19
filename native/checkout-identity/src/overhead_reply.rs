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
    pub(super) fn sessions(rows: impl Iterator<Item = Option<Value>>) -> Option<Vec<u8>> {
        let mut reply = Self::start();
        reply.write_all(br#"{"sessions":["#).ok()?;
        for (index, row) in rows.enumerate() {
            if index != 0 {
                reply.write_all(b",").ok()?;
            }
            serde_json::to_writer(&mut reply, &row?).ok()?;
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
}
