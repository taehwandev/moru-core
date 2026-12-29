//! owner: one bracketed Claude mutation snapshot; allowed imports: bounded Git pipes, local reads, SHA and JSON;
//! forbidden imports: writes, ignore caching and policy; callers/tests: active Claude post, test_native_claude_active;
//! verification: byte parity against Python and rejection of moving Git and dirty state.
use crate::{
    atomic_sibling::AtomicSibling, callback_state::LocalState, read_process::status::capture_status,
};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    ffi::CString,
    io::Read,
    os::unix::fs::MetadataExt,
    path::Path,
    process::{Command, Stdio},
    time::Duration,
};

fn git(root: &Path, args: &[&str], input: Option<Vec<u8>>, trace: bool) -> Option<Vec<u8>> {
    let mut cmd = Command::new("git");
    cmd.current_dir(root)
        .args(args)
        .stdin(Stdio::null())
        .env("GIT_OPTIONAL_LOCKS", "0");
    if trace {
        cmd.env("GIT_TRACE2_EVENT", "1")
            .env("GIT_TRACE2_EVENT_NESTING", "0");
    }
    let (out, err, status) = capture_status(
        &mut cmd,
        Duration::from_secs(10),
        Some(16 * 1024 * 1024),
        input,
    )
    .ok()??;
    if !status.success() {
        return None;
    }
    if trace {
        let mut seen = false;
        let mut scanned = None;
        for line in std::str::from_utf8(&err).ok()?.lines() {
            let row: Value = serde_json::from_str(line).ok()?;
            if row["key"] == "refresh/sum_scan" {
                if scanned.is_some() {
                    return None;
                }
                scanned = Some(row["value"].as_str()?.parse::<usize>().ok()?);
            }
            if line.contains("\"def_repo\"") {
                if seen
                    || row["event"] != "def_repo"
                    || row["repo"] != 1
                    || row["worktree"] != root.to_str()?
                {
                    return None;
                }
                seen = true;
            }
        }
        // A stat-only change can trigger diff's implicit update-index even
        // with optional locks disabled. Leave that refresh to Python.
        let modified = out
            .split(|b| *b == 0)
            .filter(|r| r.starts_with(b"1 ") && r.get(3) == Some(&b'M'));
        if !seen || scanned? != modified.count() {
            return None;
        }
    } else if !err.is_empty() {
        return None;
    }
    Some(out)
}

fn frame(hash: &mut Sha256, label: &[u8], value: &[u8]) {
    hash.update((label.len() as u32).to_be_bytes());
    hash.update(label);
    hash.update((value.len() as u64).to_be_bytes());
    hash.update(value);
}

fn key(m: &std::fs::Metadata) -> String {
    let mt = m.mtime() as i128 * 1_000_000_000 + m.mtime_nsec() as i128;
    let ct = m.ctime() as i128 * 1_000_000_000 + m.ctime_nsec() as i128;
    format!(
        "{}\0{}\0{mt}\0{ct}\0{}\0{}",
        m.mode(),
        m.size(),
        m.dev(),
        m.ino()
    )
}

fn fields(raw: &[u8]) -> Option<BTreeMap<&str, (&[u8], &str)>> {
    let mut rows = BTreeMap::new();
    for record in std::str::from_utf8(raw).ok()?.split_terminator('\0') {
        let (name, xy) = if let Some(name) = record.strip_prefix("? ") {
            (name, "?")
        } else {
            let mut parts = record.splitn(9, ' ');
            if parts.next()? != "1" {
                return None;
            }
            let xy = parts.next()?;
            if !matches!(xy, ".M" | "M." | "MM" | "A." | "AM") || parts.next()? != "N..." {
                return None;
            }
            for _ in 0..3 {
                if !matches!(parts.next()?, "100644" | "100755" | "000000") {
                    return None;
                }
            }
            for _ in 0..2 {
                if !super::hex(parts.next()?, 40) {
                    return None;
                }
            }
            (parts.next()?, xy)
        };
        if name
            .split('/')
            .any(|n| matches!(n, "" | "." | ".." | ".moru" | ".git"))
            || rows.insert(name, (record.as_bytes(), xy)).is_some()
            || rows.len() > 256
        {
            return None;
        }
    }
    Some(rows)
}

#[derive(PartialEq)]
pub(super) struct Snapshot {
    pub(super) states: Value,
    pub(super) facts: Value,
    records: Vec<u8>,
}

impl Snapshot {
    pub(super) fn ignored(root: &Path, p: &Path) -> Option<()> {
        git(root, &["check-ignore", "-q", p.to_str()?], None, false).map(|_| ())
    }
    pub(super) fn ignored_set(root: &Path, dir: &Path, both: bool) -> Option<()> {
        let mut input = format!("{}\0", dir.join("continuation.json").to_str()?);
        if both {
            input.push_str(&format!(
                "{}\0",
                dir.join(".mutation-baseline.json").to_str()?
            ));
        }
        let out = git(
            root,
            &["check-ignore", "--stdin", "-z"],
            Some(input.as_bytes().to_vec()),
            false,
        )?;
        (out == input.as_bytes()).then_some(())
    }

    fn status(root: &Path) -> Option<(String, Vec<u8>)> {
        let out = git(
            root,
            &[
                "status",
                "--porcelain=v2",
                "-z",
                "--untracked-files=all",
                "--branch",
                "--no-ahead-behind",
            ],
            None,
            true,
        )?;
        let mut pieces = out.splitn(3, |b| *b == 0);
        let oid = std::str::from_utf8(pieces.next()?)
            .ok()?
            .strip_prefix("# branch.oid ")?;
        let branch = std::str::from_utf8(pieces.next()?)
            .ok()?
            .strip_prefix("# branch.head ")?;
        if !super::hex(oid, 40) || branch.starts_with('(') {
            return None;
        }
        let mut rest = pieces.next()?;
        if rest.starts_with(b"# branch.upstream ") {
            rest = rest.splitn(2, |b| *b == 0).nth(1)?;
        }
        Some((oid.to_owned(), rest.to_vec()))
    }

    // Python frames added content in the strong digest and metadata in
    // the cheap signature. The path-opaque mutation baseline is separate.
    fn read(root: &Path, raw: &[u8]) -> Option<(Value, String, Sha256)> {
        let rows = fields(raw)?;
        let mut sig = Sha256::new();
        for name in rows.keys() {
            frame(&mut sig, b"status-path", name.as_bytes());
        }
        let mut strong = sig.clone();
        let mut states = json!({});
        let mut remaining = 32 * 1024 * 1024u64;
        for (name, (record, xy)) in rows {
            let path = root.join(name);
            LocalState::safe_path(root, &path)?;
            let parent = AtomicSibling::open_directory(path.parent()?)?;
            let leaf = CString::new(path.file_name()?.to_str()?).ok()?;
            let mut file = AtomicSibling::open_relative(&parent, &leaf, libc::O_RDONLY)?;
            let m = file.metadata().ok()?;
            if !m.is_file() || m.nlink() != 1 {
                return None;
            }
            remaining = remaining.checked_sub(m.size())?;
            let mut data = Vec::new();
            (&mut file).take(m.size() + 1).read_to_end(&mut data).ok()?;
            if data.len() as u64 != m.size() || key(&m) != key(&file.metadata().ok()?) {
                return None;
            }
            if xy.len() == 2 && !xy.contains('.') {
                frame(&mut sig, b"partial-status", record);
                frame(&mut strong, b"partial-status", record);
            }
            frame(&mut sig, b"worktree-path", name.as_bytes());
            frame(&mut sig, b"worktree-metadata", key(&m).as_bytes());
            let mode = (m.mode() & 0o7777).to_string();
            if xy == "?" || xy.starts_with('A') {
                frame(&mut strong, b"added-path", name.as_bytes());
                frame(&mut strong, b"added-mode", mode.as_bytes());
                frame(
                    &mut strong,
                    b"added-content-size",
                    data.len().to_string().as_bytes(),
                );
                frame(&mut strong, b"added-content-sha256", &Sha256::digest(&data));
            }
            let mut hash = Sha256::new();
            hash.update(record);
            hash.update(b"\0file\0");
            hash.update(mode);
            hash.update([0]);
            hash.update(data);
            states[super::sha(name)] = json!(format!("{:x}", hash.finalize()));
        }
        Some((states, format!("{:x}", sig.finalize()), strong))
    }

    pub(super) fn pair(root: &Path, rules: &Path) -> Option<(Self, Value)> {
        let (oid, records) = Self::status(root)?;
        let (states, signature, mut content) = Self::read(root, &records)?;
        let mut args = vec!["-c", "diff.autoRefreshIndex=false", "diff", &oid];
        args.extend(["--binary", "--no-renames", "--diff-filter=a"]);
        args.extend(["--no-ext-diff", "--no-textconv", "--"]);
        let diff = git(root, &args, None, false)?;
        frame(
            &mut content,
            b"working-tree-size",
            diff.len().to_string().as_bytes(),
        );
        frame(&mut content, b"working-tree-sha256", &Sha256::digest(&diff));
        let facts = json!({"head":oid,"worktree_signature":signature,"worktree_fingerprint":format!("{:x}",content.finalize())});
        let shared = if root == rules {
            facts.clone()
        } else {
            Self::pair(rules, rules)?.0.facts
        };
        let (end, last) = Self::status(root)?;
        let (now, sig, _) = Self::read(root, &last)?;
        if end != oid || sig != signature || last != records || states != now {
            return None;
        }
        Some((
            Self {
                states,
                facts,
                records,
            },
            shared,
        ))
    }

    pub(super) fn confirm(&self, root: &Path) -> Option<()> {
        let raw = git(
            root,
            &["status", "--porcelain=v2", "-z", "--untracked-files=all"],
            None,
            false,
        )?;
        let (states, sig, _) = Self::read(root, &raw)?;
        (raw == self.records && states == self.states && self.facts["worktree_signature"] == sig)
            .then_some(())
    }
}
