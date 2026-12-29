//! owner: Claude pre-mutation checkpoint transaction; allowed imports: active edit storage, snapshots and std;
//! forbidden imports: lifecycle, delivery and policy writers; callers/tests: pretool_edit, test_native_claude_open;
//! verification: real process comparison and interrupted publication in both checkout layouts.
use super::{absent, acquire, install, packet, private, Fs, Identity, Snapshot, State};
use serde_json::Value;
use std::{
    env, fs,
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
};

#[derive(PartialEq)]
struct Observation {
    snapshot: Snapshot,
    shared: Value,
    packet: String,
    ledger: String,
}

pub(crate) struct Opening<'a> {
    root: &'a Path,
    dir: &'a Path,
    pre: &'a str,
    rules: PathBuf,
    operation: (&'a str, &'a str, &'a str),
    create: bool,
    project: Identity,
    shared: Identity,
    directory: (u64, u64),
    ignores: Vec<Option<[i128; 5]>>,
}

fn ignore_stamps(dir: &Path) -> Option<Vec<Option<[i128; 5]>>> {
    dir.ancestors()
        .take(3)
        .map(|folder| {
            let file = folder.join(".gitignore");
            if absent(&file).is_some() {
                Some(None)
            } else {
                Some(Some(Identity::stamp(&file)?))
            }
        })
        .collect()
}

fn directory_id(dir: &Path) -> Option<(u64, u64)> {
    let m = fs::symlink_metadata(dir).ok()?;
    (m.is_dir() && m.mode() & 0o777 == 0o700 && m.uid() == unsafe { libc::geteuid() })
        .then_some((m.dev(), m.ino()))
}

impl<'a> Opening<'a> {
    // Use the close's exact claim and receipt. The registry need not end
    // with this run. A missing receipt requires Python's one-time handoff.
    pub(crate) fn worker(
        root: &Path,
        rows: &'a [Value],
        session: &str,
    ) -> Option<(&'a Value, String)> {
        let evidence = env::var_os("MORU_SUB_RUN_EVIDENCE")?;
        let dir = super::adopted_dir(root, session, &evidence)?;
        if env::current_dir().ok()? != root || rows.len() > 512 {
            return None;
        }
        State::safe_path(root, &dir.join("preflight.json"))?;
        Identity::single(&root.join(".moru/run-registry.json"))?;
        Identity::single(&dir.join("preflight.json"))?;
        absent(&dir.join(".checkpoint-transaction"))?;
        absent(&dir.join("sub-run-rebind.claim"))?;
        let row = Identity::adopted_row(root, dir.file_name()?.to_str()?, rows)?;
        Some((row, super::Claim::receipt(root, &dir, session)?))
    }

    pub(crate) fn claim_locks(root: &Path, wait: bool) -> Option<[fs::File; 2]> {
        super::locks(root, wait)
    }

    pub(crate) fn new(
        root: &'a Path,
        dir: &'a Path,
        pre: &'a str,
        operation: (&'a str, &'a str, &'a str),
        create: bool,
    ) -> Option<Self> {
        let evidence: Value = serde_json::from_str(pre).ok()?;
        let rules = PathBuf::from(evidence["rules"].as_str()?);
        if (rules != root && env::var_os("MORU_HOME")? != rules.as_os_str())
            || rules.canonicalize().ok()?.as_os_str() != rules.as_os_str()
            || super::super::project_root(root)? != root
            || env::vars_os().any(|(k, _)| k.to_string_lossy().starts_with("GIT_TRACE"))
        {
            return None;
        }
        Some(Self {
            root,
            dir,
            pre,
            operation,
            create,
            project: Identity::branch(root)?,
            shared: Identity::branch(&rules)?,
            rules,
            directory: directory_id(dir)?,
            ignores: ignore_stamps(dir)?,
        })
    }

    pub(crate) fn current(&self) -> Option<()> {
        (self.project == Identity::branch(self.root)?
            && self.ignores == ignore_stamps(self.dir)?
            && self.shared == Identity::branch(&self.rules)?
            && self.directory == directory_id(self.dir)?)
        .then_some(())
    }

    // Independent preview only. Both roots are bracketed individually,
    // then compared to a fresh, nested Python-order snapshot at commit.
    fn preview(&self) -> Option<(Snapshot, Value)> {
        if self.root == self.rules {
            return Snapshot::pair(self.root, self.root);
        }
        std::thread::scope(|scope| {
            let worker = std::thread::Builder::new()
                .spawn_scoped(scope, || Snapshot::pair(self.root, self.root))
                .ok()?;
            let shared = Snapshot::pair(&self.rules, &self.rules);
            Some((worker.join().ok()??.0, shared?.0.facts))
        })
    }

    pub(crate) fn execute(
        &self,
        confirm: impl Fn() -> Option<()>,
        effects: impl FnOnce() -> Option<()>,
    ) -> Option<impl Fn() -> Option<()> + '_> {
        // The preview is read-only. Do not hold the transaction lock across
        // document delivery or budget accounting, or reuse a Git answer.
        let (expected, _, _) = self.transaction(&confirm, None)?;
        self.current()?;
        effects()?;
        let (_, packet, sidecar) = self.transaction(&confirm, Some(&expected))?;
        Some(move || {
            (private(&self.dir.join("continuation.json"), 24576)? == packet
                && private(&self.dir.join(".mutation-baseline.json"), 2097152)? == sidecar)
                .then_some(())
        })
    }

    fn transaction(
        &self,
        confirm: &impl Fn() -> Option<()>,
        expected: Option<&Observation>,
    ) -> Option<(Observation, String, String)> {
        let root = self.root;
        let dir = self.dir;
        let file = dir.join("continuation.json");
        let baseline = dir.join(".mutation-baseline.json");
        let gates = dir.join("gate-evidence.json");
        // The read-only preview asks about both paths together. All four
        // boundary observations are made anew on the actual write path.
        if expected.is_some() {
            Snapshot::ignored(root, &file)?;
        } else {
            Snapshot::ignored_set(root, dir, true)?;
        }
        let wait = expected.is_some();
        let _transaction = acquire(&dir.join(".checkpoint-transaction.lock"), wait)?;
        {
            let _pair = Self::claim_locks(root, wait)?;
            confirm()?;
            self.current()?;
        }
        if expected.is_some() {
            Snapshot::ignored_set(root, dir, false)?;
        }
        let raw = private(&file, 24576)?;
        absent(&baseline)?;
        let (snapshot, shared) = if expected.is_none() {
            self.preview()?
        } else {
            Snapshot::pair(root, &self.rules)?
        };
        if snapshot.facts["head"] != self.project.oid.trim_end()
            || shared["head"] != self.shared.oid.trim_end()
        {
            return None;
        }
        Identity::single(&gates)?;
        let ledger = State::read(&gates, 1048576)?;
        let (out, sidecar) = packet::Close::opening(
            &raw,
            self.pre,
            dir.file_name()?.to_str()?,
            &ledger,
            self.operation,
            self.create,
            &snapshot,
            &shared,
        )?;
        let observed = Observation {
            snapshot,
            shared,
            packet: raw,
            ledger,
        };
        if expected.is_some_and(|old| old != &observed) {
            return None;
        }
        let _pair = Self::claim_locks(root, wait)?;
        confirm()?;
        if expected.is_some() {
            Snapshot::ignored_set(root, dir, true)?;
        }
        let stable = |before: Option<&str>| {
            self.current()?;
            if let Some(text) = before {
                if private(&baseline, 2097152)? != text {
                    return None;
                }
            } else {
                absent(&baseline)?;
            }
            if private(&file, 24576)? != observed.packet
                || State::read(&gates, 1048576)? != observed.ledger
            {
                return None;
            }
            // Stronger than Python: reread the selected claim even after
            // the private-directory Git check. A peer may have advanced.
            confirm()
        };
        let directory = Fs::open_directory(dir)?;
        let m = directory.metadata().ok()?;
        if self.directory != (m.dev(), m.ino()) {
            return None;
        }
        if expected.is_none() {
            stable(None)?;
        } else {
            install(
                root,
                dir,
                directory,
                out.clone(),
                Some(sidecar.clone()),
                stable,
                true,
            )?;
            if private(&file, 24576)? != out || private(&baseline, 2097152)? != sidecar {
                return None;
            }
            self.current()?;
            confirm()?;
        }
        Some((observed, out, sidecar))
    }
}
