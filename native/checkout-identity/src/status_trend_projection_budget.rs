//! owner: trend response byte budget; allowed imports: std and serde_json;
//! forbidden imports: files, databases, process and network;
//! callers/tests: trend run files and SQLite; verification: escaped UTF-8 and separator limits.
use serde_json::Value;

// Count compact JSON bytes without materializing a second copy of each row.
pub(crate) struct ProjectionBudget(usize);

impl std::io::Write for ProjectionBudget {
    fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
        self.0 = self
            .0
            .checked_sub(bytes.len())
            .ok_or(std::io::ErrorKind::WriteZero)?;
        Ok(bytes.len())
    }

    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

impl ProjectionBudget {
    pub(crate) fn new(limit: usize) -> Self {
        Self(limit)
    }

    pub(crate) fn reserve_row(&mut self, row: &Value) -> Option<()> {
        // Count the separator and escaped bytes together. A failed write may
        // have consumed several chunks, but later projects can still fit.
        let mut pending = Self(self.0.checked_sub(1)?);
        serde_json::to_writer(&mut pending, row).ok()?;
        *self = pending;
        Some(())
    }
}
