//! Owner: read-only mailbox status counts.
//! Allowed: std, JSON, libc UTC conversion, existing safe-path and filesystem readers.
//! Forbidden: packet delivery/consumption, receipts, locks, writes or caches.
//! Callers/tests: mailbox_status_process; native mailbox-status and bundle tests.
use crate::{callback_state::LocalState as State, discovery_fs::DiscoveryFs as Fs};
use serde_json::Value;
use std::{
    fs,
    io::Read,
    os::unix::fs::OpenOptionsExt,
    path::Path,
    time::{SystemTime, UNIX_EPOCH},
};

pub(crate) struct MailboxStatusState;

impl MailboxStatusState {
    pub(crate) fn legacy(project: &Path, runtime: &str) -> Option<usize> {
        let root = project.join(".moru/agent-mailbox");
        State::safe_path(project, &root)?;
        if !Fs::exists(&root)? {
            return Some(0);
        }
        let runs = root.join("runs");
        State::safe_path(project, &runs)?;
        if !Fs::exists(&runs)? {
            return Some(0);
        }
        let mut directories = Vec::new();
        for entry in fs::read_dir(runs).ok()? {
            let path = entry.ok()?.path();
            State::safe_path(project, &path)?;
            let name = path.file_name()?.to_str()?;
            if !path.is_dir()
                || name.len() != 32
                || !name
                    .bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
            {
                return None;
            }
            directories.push(path);
            if directories.len() > 64 {
                return None;
            }
        }
        let mut acked = 0;
        for run in directories {
            if Self::json_count(project, &run.join("inbox").join(runtime))? != 0 {
                return None; // Canonical Python owns every packet and its errors.
            }
            acked += Self::json_count(project, &run.join("acked").join(runtime))?;
            if acked > 128 {
                return None;
            }
        }
        Some(acked)
    }

    pub(crate) fn reference(
        state: &Path,
        repository: &str,
        runtime: &str,
    ) -> Option<(usize, usize, usize)> {
        let root = state.join("agent-mailbox").join(repository);
        State::safe_path(state, &root)?;
        let inbox = root.join("inbox").join(runtime);
        let mut pending = 0;
        let mut expired = 0;
        for path in Self::json_paths(state, &inbox)? {
            let expires = Self::reference_expiry(&path, repository, runtime)?;
            let now = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .ok()?
                .as_micros();
            if expires <= i64::try_from(now).ok()? {
                expired += 1;
            } else {
                pending += 1;
            }
        }
        let acked = Self::json_count(state, &root.join("acked").join(runtime))?;
        Some((pending, expired, acked))
    }

    fn reference_expiry(path: &Path, repository: &str, runtime: &str) -> Option<i64> {
        const BODY_LIMIT: usize = 32 * 1024;
        const FILE_LIMIT: usize = BODY_LIMIT + 4096;
        let file = fs::OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(path)
            .ok()?;
        if !file.metadata().ok()?.is_file() {
            return None;
        }
        let mut bytes = Vec::new();
        file.take((FILE_LIMIT + 1) as u64)
            .read_to_end(&mut bytes)
            .ok()?;
        if bytes.len() > FILE_LIMIT {
            return None;
        }
        let packet: Value = serde_json::from_slice(&bytes).ok()?;
        let fields = packet.as_object()?;
        let id = path.file_stem()?.to_str()?;
        let body = fields.get("body")?.as_str()?;
        let mut expected = 9;
        for (key, limit, colon) in [("moru_session_id", 128, false), ("dedupe_key", 160, true)] {
            if let Some(value) = fields.get(key) {
                // Only canonical writer output. Whitespace and malformed
                // metadata defer to Python without consuming the packet.
                if !Self::identifier(value.as_str()?, limit, colon) {
                    return None;
                }
                expected += 1;
            }
        }
        if fields.len() != expected
            || fields.get("schema_version")?.as_u64()? != 2
            || fields.get("message_id")?.as_str()? != id
            || id.len() != 32
            || !id
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
            || fields.get("repository_id")?.as_str()? != repository
            || fields.get("recipient")?.as_str()? != runtime
            || !matches!(
                fields.get("sender")?.as_str()?,
                "antigravity" | "claude" | "codex" | "grok"
            )
            || !matches!(
                fields.get("kind")?.as_str()?,
                "opinion" | "review" | "task" | "result"
            )
            || body
                .trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c))
                .is_empty()
            || body.len() > BODY_LIMIT
        {
            return None;
        }
        let created = Self::utc_micros(fields.get("created_at")?.as_str()?)?;
        let expires = Self::utc_micros(fields.get("expires_at")?.as_str()?)?;
        (1..=604_800_000_000)
            .contains(&(expires - created))
            .then_some(expires)
    }

    fn identifier(value: &str, limit: usize, colon: bool) -> bool {
        (1..=limit).contains(&value.len())
            && value.bytes().all(|b| {
                b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-') || (colon && b == b':')
            })
    }

    fn utc_micros(value: &str) -> Option<i64> {
        // The reference writer emits UTC ISO timestamps, with an optional
        // six-digit fraction. Other Python-compatible spellings defer.
        let value = value.strip_suffix("+00:00")?;
        let (seconds, fraction) = match value.split_once('.') {
            Some((seconds, fraction))
                if fraction.len() == 6 && fraction.bytes().all(|b| b.is_ascii_digit()) =>
            {
                (seconds, fraction.parse::<i64>().ok()?)
            }
            Some(_) => return None,
            None => (value, 0),
        };
        let bytes = seconds.as_bytes();
        if bytes.len() != 19
            || !bytes.iter().enumerate().all(|(i, b)| match i {
                4 | 7 => *b == b'-',
                10 => *b == b'T',
                13 | 16 => *b == b':',
                _ => b.is_ascii_digit(),
            })
        {
            return None;
        }
        let part = |start, end| seconds.get(start..end)?.parse::<i32>().ok();
        let year = part(0, 4)?;
        if year == 0 {
            return None;
        }
        let mut time: libc::tm = unsafe { std::mem::zeroed() };
        time.tm_year = year - 1900;
        time.tm_mon = part(5, 7)? - 1;
        time.tm_mday = part(8, 10)?;
        time.tm_hour = part(11, 13)?;
        time.tm_min = part(14, 16)?;
        time.tm_sec = part(17, 19)?;
        let original = time;
        // timegm normalizes invalid dates, so compare all calendar fields.
        let epoch = unsafe { libc::timegm(&mut time) };
        if (
            time.tm_year,
            time.tm_mon,
            time.tm_mday,
            time.tm_hour,
            time.tm_min,
            time.tm_sec,
        ) != (
            original.tm_year,
            original.tm_mon,
            original.tm_mday,
            original.tm_hour,
            original.tm_min,
            original.tm_sec,
        ) {
            return None;
        }
        (epoch as i64).checked_mul(1_000_000)?.checked_add(fraction)
    }

    fn json_count(base: &Path, directory: &Path) -> Option<usize> {
        Some(Self::json_paths(base, directory)?.len())
    }

    fn json_paths(base: &Path, directory: &Path) -> Option<Vec<std::path::PathBuf>> {
        State::safe_path(base, directory)?;
        if !Fs::exists(directory)? {
            return Some(Vec::new());
        }
        let mut paths = Vec::new();
        for entry in fs::read_dir(directory).ok()? {
            let entry = entry.ok()?;
            // Python counts suffix-matching entries, including directories;
            // acknowledgement payloads are not parsed or validated by status.
            if entry.path().extension().is_some_and(|ext| ext == "json") {
                if entry.file_type().ok()?.is_symlink() {
                    return None;
                }
                paths.push(entry.path());
                if paths.len() > 128 {
                    return None;
                }
            }
        }
        paths.sort_unstable();
        Some(paths)
    }
}

#[test]
fn status_metadata_preserves_distinct_identifier_profiles() {
    assert!(MailboxStatusState::identifier(&"a".repeat(128), 128, false));
    assert!(!MailboxStatusState::identifier(
        &"a".repeat(129),
        128,
        false
    ));
    assert!(MailboxStatusState::identifier(&":".repeat(160), 160, true));
    assert!(!MailboxStatusState::identifier(&":".repeat(161), 160, true));
    assert!(!MailboxStatusState::identifier("a:b", 128, false));
    for invalid in ["", " ", "a/b", "한글"] {
        assert!(!MailboxStatusState::identifier(invalid, 160, true));
    }
}
