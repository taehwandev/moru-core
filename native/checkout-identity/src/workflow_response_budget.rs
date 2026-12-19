//! owner: workflow JSON response byte limits; allowed imports: std io and serde_json; forbidden imports: filesystem and process execution; callers/tests: Markdown validation and graph targets; verification: escaped Unicode, separators and exact limits
use serde_json::Value;
use std::io::{self, Write};

pub(in super::super) struct Budget(usize);

impl Budget {
    pub(in super::super) fn new(bytes: usize) -> Self {
        Self(bytes)
    }

    // A failed reservation ends the projection. No partial response is returned.
    pub(in super::super) fn accepts(&mut self, value: &Value, overhead: usize) -> bool {
        let Some(left) = self.0.checked_sub(overhead) else {
            return false;
        };
        self.0 = left;
        serde_json::to_writer(self, value).is_ok()
    }
}

impl Write for Budget {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        self.0 = self
            .0
            .checked_sub(bytes.len())
            .ok_or(io::ErrorKind::WriteZero)?;
        Ok(bytes.len())
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn compact_json_matches_exact_and_cumulative_limits() {
        for value in [Value::Null, serde_json::json!({"text":"가🙂\n\"\\"})] {
            let size = serde_json::to_vec(&value).unwrap().len();
            assert!(Budget::new(size).accepts(&value, 0));
            assert!(!Budget::new(size - 1).accepts(&value, 0));
            let mut budget = Budget::new(2 * size + 1);
            assert!(budget.accepts(&value, 1));
            assert!(!budget.accepts(&value, 1));
        }
    }
}
