//! Owner: read-only mailbox status counts.
//! Allowed: std, JSON, sha2, libc UTC conversion, existing safe-path and filesystem readers.
//! Forbidden: packet delivery/consumption, receipts, locks, writes or caches.
//! Callers/tests: mailbox_status_process and mailbox_state; mailbox status, delivery and Stop tests.
use crate::{callback_state::LocalState as State, discovery_fs::DiscoveryFs as Fs};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::Read,
    os::unix::fs::OpenOptionsExt,
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

pub(crate) struct MailboxStatusState;

enum PacketStatus {
    Expires(i64),
    Rejected,
}

enum Binding<'a> {
    Reference(&'a str),
    Run {
        project_digest: &'a str,
        run_id: &'a str,
    },
}

impl MailboxStatusState {
    pub(crate) fn run_directories(project: &Path) -> Option<Vec<PathBuf>> {
        let root = project.join(".moru/agent-mailbox");
        State::safe_path(project, &root)?;
        if State::absent_dir(&root)? {
            return Some(Vec::new());
        }
        let runs = root.join("runs");
        if State::absent_dir(&runs)? {
            return Some(Vec::new());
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
        Some(directories)
    }

    pub(crate) fn legacy(project: &Path, runtime: &str) -> Option<(usize, usize, usize, usize)> {
        let mut acked = 0;
        let mut packets = Vec::new();
        for run in Self::run_directories(project)? {
            let run_id = run.file_name()?.to_str()?;
            for path in Self::json_paths(project, &run.join("inbox").join(runtime))? {
                packets.push((path, run_id.to_owned()));
                if packets.len() > 128 {
                    return None;
                }
            }
            acked += Self::json_count(project, &run.join("acked").join(runtime))?;
            if acked > 128 {
                return None;
            }
        }
        if packets.is_empty() {
            return Some((0, 0, acked, 0));
        }
        // Unlike repository-wide references, these records belong to one checkout and run.
        let digest = format!("{:x}", Sha256::digest(project.to_str()?.as_bytes()));
        let mut pending = 0;
        let mut expired = 0;
        let mut rejected = 0;
        for (path, run_id) in packets {
            let binding = Binding::Run {
                project_digest: &digest,
                run_id: &run_id,
            };
            let PacketStatus::Expires(expires) = Self::packet_status(&path, binding, runtime)?
            else {
                rejected += 1;
                continue;
            };
            let now = Self::now_micros()?;
            // Python samples the legacy expiry and pending counters separately.
            // Defer a near-boundary packet to that exact clock behavior.
            if expires.abs_diff(now) <= 1_000_000 {
                return None;
            }
            if expires <= now {
                expired += 1;
            } else {
                pending += 1;
            }
        }
        Some((pending, expired, acked, rejected))
    }

    fn now_micros() -> Option<i64> {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .ok()?
            .as_micros()
            .try_into()
            .ok()
    }

    pub(crate) fn reference(
        state: &Path,
        repository: &str,
        runtime: &str,
    ) -> Option<(usize, usize, usize, usize)> {
        let root = state.join("agent-mailbox").join(repository);
        State::safe_path(state, &root)?;
        let inbox = root.join("inbox").join(runtime);
        let mut expiries = Vec::new();
        let mut rejected = 0;
        for path in Self::json_paths(state, &inbox)? {
            match Self::packet_status(&path, Binding::Reference(repository), runtime)? {
                PacketStatus::Rejected => rejected += 1,
                PacketStatus::Expires(expires) => expiries.push(expires),
            }
        }
        // The reference store reads all packets before sampling its clock.
        let mut expired = 0;
        for expires in &expiries {
            expired += usize::from(*expires <= Self::now_micros()?);
        }
        let acked = Self::json_count(state, &root.join("acked").join(runtime))?;
        Some((expiries.len() - expired, expired, acked, rejected))
    }

    fn packet_status(path: &Path, binding: Binding<'_>, runtime: &str) -> Option<PacketStatus> {
        const BODY_LIMIT: usize = 32 * 1024;
        const FILE_LIMIT: usize = BODY_LIMIT + 4096;
        let id = path.file_stem()?.to_str()?;
        let file = fs::OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(path)
            .ok()?;
        let meta = file.metadata().ok()?;
        if !meta.is_file() {
            return None;
        }
        // Both Python readers reject these two cases before interpreting
        // JSON. IO errors and uncertain schemas still defer the whole status.
        if meta.len() > FILE_LIMIT as u64 {
            return Some(PacketStatus::Rejected);
        }
        let mut bytes = Vec::new();
        file.take((FILE_LIMIT + 1) as u64)
            .read_to_end(&mut bytes)
            .ok()?;
        if bytes.len() as u64 != meta.len() {
            return None;
        }
        let Ok(text) = std::str::from_utf8(&bytes) else {
            return Some(PacketStatus::Rejected);
        };
        let packet: Value = serde_json::from_str(text).ok()?;
        let fields = packet.as_object()?;
        let body = fields.get("body")?.as_str()?;
        let version = fields.get("schema_version")?.as_u64()?;
        let mut expected = match binding {
            Binding::Reference(repository) => {
                if version != 2 || fields.get("repository_id")?.as_str()? != repository {
                    return None;
                }
                9
            }
            Binding::Run {
                project_digest,
                run_id,
            } => {
                let evidence = fields.get("evidence_fingerprint")?.as_str()?;
                if version != 1
                    || fields.get("project_fingerprint")?.as_str()? != project_digest
                    || fields.get("source_run_id")?.as_str()? != run_id
                    || evidence.len() != 64
                    || !evidence
                        .bytes()
                        .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
                {
                    return None;
                }
                11
            }
        };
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
            || fields.get("message_id")?.as_str()? != id
            || id.len() != 32
            || !id
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
            || fields.get("recipient")?.as_str()? != runtime
            || !matches!(
                fields.get("sender")?.as_str()?,
                "antigravity" | "agy" | "claude" | "codex" | "grok" | "hq"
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
            .then_some(PacketStatus::Expires(expires))
    }

    fn identifier(value: &str, limit: usize, colon: bool) -> bool {
        (1..=limit).contains(&value.len())
            && value.bytes().all(|b| {
                b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-') || (colon && b == b':')
            })
    }

    fn utc_micros(value: &str) -> Option<i64> {
        // Parse only explicit HH:MM offsets. Other ISO spellings defer to
        // the host Python version, whose fromisoformat support varies.
        if !value.is_ascii() || !matches!(value.len(), 25 | 29 | 32) {
            return None;
        }
        let (value, zone) = value.split_at(value.len() - 6);
        let sign = match zone.as_bytes()[0] {
            b'+' => 1,
            b'-' => -1,
            _ => return None,
        };
        if !zone.bytes().enumerate().skip(1).all(|(i, b)| {
            if i == 3 {
                b == b':'
            } else {
                b.is_ascii_digit()
            }
        }) {
            return None;
        }
        let hours = zone[1..3].parse::<i64>().ok()?;
        let minutes = zone[4..].parse::<i64>().ok()?;
        if hours > 23 || minutes > 59 {
            return None;
        }
        let offset = sign * (hours * 3600 + minutes * 60);
        let (seconds, fraction) = match value.split_once('.') {
            Some((seconds, fraction))
                if matches!(fraction.len(), 3 | 6)
                    && fraction.bytes().all(|b| b.is_ascii_digit()) =>
            {
                (
                    seconds,
                    fraction.parse::<i64>().ok()? * if fraction.len() == 3 { 1000 } else { 1 },
                )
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
        if year == 0 || (offset != 0 && matches!(year, 1 | 9999)) {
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
        (epoch as i64)
            .checked_sub(offset)?
            .checked_mul(1_000_000)?
            .checked_add(fraction)
    }

    fn json_count(base: &Path, directory: &Path) -> Option<usize> {
        Self::visit_json(base, directory, |_| {})
    }

    fn json_paths(base: &Path, directory: &Path) -> Option<Vec<PathBuf>> {
        let mut paths = Vec::new();
        Self::visit_json(base, directory, |entry| paths.push(entry.path()))?;
        paths.sort_unstable();
        Some(paths)
    }

    fn visit_json(
        base: &Path,
        directory: &Path,
        mut visit: impl FnMut(&fs::DirEntry),
    ) -> Option<usize> {
        State::safe_path(base, directory)?;
        if !Fs::exists(directory)? {
            return Some(0);
        }
        let mut count = 0;
        for entry in fs::read_dir(directory).ok()? {
            let entry = entry.ok()?;
            let name = entry.file_name();
            // Python counts matching directories too. Only inboxes need paths.
            if Path::new(&name)
                .extension()
                .is_some_and(|ext| ext == "json")
            {
                if entry.file_type().ok()?.is_symlink() || count == 128 {
                    return None;
                }
                count += 1;
                visit(&entry);
            }
        }
        Some(count)
    }
}

#[test]
fn receipt_count_and_sorted_inbox_share_suffix_and_link_checks() {
    let root = std::env::temp_dir().join(format!("moru-mailbox-count-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let count = || MailboxStatusState::json_count(&root, &root);
    let paths = || MailboxStatusState::json_paths(&root, &root);
    let directory = root.join("z.json");
    let hidden = root.join(".hidden.json");
    fs::create_dir(&directory).unwrap();
    fs::write(&hidden, b"invalid").unwrap();
    fs::write(root.join(".json"), b"").unwrap();
    fs::write(root.join("ignore.JSON"), b"").unwrap();
    assert_eq!(count(), Some(2));
    assert_eq!(paths(), Some(vec![hidden, directory]));
    std::os::unix::fs::symlink("missing", root.join("bad.json")).unwrap();
    assert!(count().is_none());
    assert!(paths().is_none());
    fs::remove_dir_all(root).unwrap();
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

#[test]
fn mailbox_offsets_cross_calendar_boundaries_before_ttl_comparison() {
    let parse = MailboxStatusState::utc_micros;
    let utc = parse("2025-12-31T18:30:00.123000+00:00").unwrap();
    assert_eq!(parse("2026-01-01T00:00:00.123+05:30"), Some(utc));
    assert_eq!(parse("2025-12-31T15:00:00.123-03:30"), Some(utc));
    for invalid in [
        "2026-01-01T00:00:00+24:00",
        "2026-01-01T00:00:00+01:60",
        "2026-01-01T00:00:00+aa:00",
        "2026-01-01T00:00:00",
        "0001-01-01T00:00:00+09:00",
    ] {
        assert!(parse(invalid).is_none());
    }
}
