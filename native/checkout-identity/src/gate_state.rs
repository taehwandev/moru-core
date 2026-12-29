//! owner: admitted gate transaction; allowed imports: local state, atomic sibling, gate binding;
//! forbidden imports: Python and network; callers/tests: gate_process, test_native_gate_lifecycle;
//! verification: state tree parity, contention and failure after ledger replacement.
use super::{binding::Binding, Request};
use crate::{atomic_sibling::AtomicSibling as Atomic, callback_state::LocalState as State};
use serde_json::{json, Value};
use std::{
    ffi::CString,
    fs::{self, File},
    io::{self, Write},
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
    time::Instant,
};

pub(super) struct Transaction {
    base: File,
    dir: File,
    folder: PathBuf,
    locks: Vec<File>,
    project: PathBuf,
    root: PathBuf,
    original: String,
    preflight: String,
    expected_registry: String,
    registry: Option<String>,
    ledger: String,
    packet: Value,
    timings: File,
    output: String,
    next: String,
}

fn pretty(mut v: Value) -> Option<String> {
    v.sort_all_objects();
    let bytes = serde_json::to_string_pretty(&v).ok()?;
    bytes.is_ascii().then(|| bytes + "\n")
}

fn replace(dir: &File, name: &str, bytes: &str) -> io::Result<()> {
    let temp = CString::new(format!(".{name}.{}.tmp", std::process::id()))?;
    Atomic::Private.replace(dir, &temp, &CString::new(name)?, bytes.as_bytes())
}

impl Transaction {
    pub fn prepare(
        project: &Path,
        root: &Path,
        path: &Path,
        id: &str,
        req: &Request,
    ) -> Option<Self> {
        let folder = path.parent()?;
        let state = project.join(".moru");
        let base = Atomic::open_directory(&state)?;
        let dir = Atomic::open_directory(folder)?;
        if !Binding::ignored(project, folder)?
            || dir.metadata().ok()?.mode() & 0o777 != 0o700
            || fs::symlink_metadata(folder.join("continuation.json"))
                .ok()?
                .mode()
                & 0o077
                != 0
        {
            return None;
        }
        let mut locks = Self::claim(&state)?;
        locks.push(State::lock(&folder.join(".gate-evidence.json.lock"))?);
        // Probe the checkpoint lock without waiting under the claim locks.
        // Its actual transaction begins after ledger publication and output.
        let probe = State::lock(&folder.join(".checkpoint-transaction.lock"))?;
        Self::check_files(folder)?;
        let preflight = Binding::read(path)?;
        let current = Binding::read(&state.join("run-registry.json"))?;
        let mut registry: Value = serde_json::from_str(&current).ok()?;
        if registry["schema_version"] != 1 {
            return None;
        }
        let original = Binding::read(&folder.join("gate-evidence.json"))?;
        let mut ledger: Value = serde_json::from_str(&original).ok()?;
        let raw_packet = Binding::read(&folder.join("continuation.json"))?;
        let packet: Value = serde_json::from_str(&raw_packet).ok()?;
        if raw_packet.len() > 23 * 1024
            || raw_packet != packet.to_string()
            || packet.as_object()?.len() != 10
            || packet["checkpoint"].as_object()?.len() != 5
        {
            return None;
        }
        let rid = folder.file_name()?.to_str()?;
        let mut matches = registry["runs"]
            .as_array_mut()?
            .iter_mut()
            .filter(|r| r["run_id"] == rid);
        let run = matches.next()?;
        if matches.next().is_some() {
            return None;
        }
        let b = Binding::verify(project, root, path, id, run, &ledger, &packet)?;
        let drift = Binding::drift(project, root, &packet["drift"]["required_docs_sha256"])?;
        if preflight != Binding::read(path)? {
            return None;
        }
        let (output, next) = req.output(&b.route, &ledger)?;
        if output.contains("review hook:")
            && drift["project"]["worktree_signature"]
                != "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        {
            return None;
        }
        let mut states = json!({});
        for key in ["project", "rules"] {
            states[key] = drift[key].clone();
            states[key].as_object_mut()?.remove("worktree_signature");
        }
        for mut entry in req.validated(&b.route, project, root)? {
            entry["created_at"] = json!(Binding::now()?);
            entry["fields"]["execution_capsule_binding"] = json!(b.digest);
            let name = entry["gate"].as_str()?;
            if matches!(name, "tests" | "source docs") {
                entry["reuse_snapshot"] = json!({"schema_version":1,"project":project,"rules":root,"session":b.session,"states":states});
            }
            ledger["entries"].as_array_mut()?.push(entry);
        }
        let registry = if b.refresh {
            if pretty(registry.clone())? != current {
                return None;
            }
            let run = registry["runs"]
                .as_array_mut()?
                .iter_mut()
                .find(|r| r["run_id"] == rid)?;
            run["updated_at"] = json!(Binding::now()?);
            Some(pretty(registry)?)
        } else {
            None
        };
        let timings =
            Atomic::open_relative(&dir, c"timings.jsonl", libc::O_WRONLY | libc::O_APPEND)?;
        drop(probe);
        let expected_registry = registry.clone().unwrap_or(current);
        Some(Self {
            output,
            next,
            expected_registry,
            original,
            preflight,
            project: project.into(),
            root: root.into(),
            base,
            dir,
            folder: folder.into(),
            locks,
            registry,
            ledger: pretty(ledger)?,
            packet,
            timings,
        })
    }

    fn check_files(folder: &Path) -> Option<()> {
        for item in fs::read_dir(folder).ok()? {
            let item = item.ok()?;
            if !matches!(
                item.file_name().to_str()?,
                "preflight.json"
                    | "gate-evidence.json"
                    | "continuation.json"
                    | "timings.jsonl"
                    | "compaction-user-words.json"
                    | "required-docs-delivered.json"
                    | "required-docs-delivered.json.lock"
                    | "required-docs-payload-hash.json"
                    | "sub-run-binding.json"
                    | "sub-run-owner.claim"
                    | "sub-run-rebind.claim"
                    | ".sub-run-owner.claim.lock"
                    | ".checkpoint-transaction.lock"
                    | ".gate-evidence.json.lock"
            ) || !item.file_type().ok()?.is_file()
                || item.metadata().ok()?.nlink() != 1
            {
                return None;
            }
        }
        Some(())
    }

    fn claim(state: &Path) -> Option<Vec<File>> {
        Some(vec![
            State::lock(&state.join(".state.lock.lock"))?,
            State::lock(&state.join(".run-registry.json.lock"))?,
        ])
    }

    // Once a heartbeat or ledger could be visible, an intervening change
    // terminates this invocation. No error here can select compatibility.
    fn reclaim(&mut self, checkpoint: bool) -> io::Result<()> {
        let state = self.project.join(".moru");
        let busy = || io::Error::from(io::ErrorKind::WouldBlock);
        self.locks.extend(Self::claim(&state).ok_or_else(busy)?);
        if !checkpoint {
            self.locks
                .push(State::lock(&self.folder.join(".gate-evidence.json.lock")).ok_or_else(busy)?);
        }
        let expected = if checkpoint {
            &self.ledger
        } else {
            &self.original
        };
        if Binding::read(&state.join("run-registry.json")).as_ref() != Some(&self.expected_registry)
            || Binding::read(&self.folder.join("gate-evidence.json")).as_ref() != Some(expected)
            || Binding::read(&self.folder.join("preflight.json")).as_ref() != Some(&self.preflight)
            || Binding::read(&self.folder.join("continuation.json")).as_ref()
                != Some(&self.packet.to_string())
            || !Binding::ignored(&self.project, &self.folder).unwrap_or(false)
            || self.dir.metadata()?.ino() != fs::symlink_metadata(&self.folder)?.ino()
            || self.base.metadata()?.ino() != fs::symlink_metadata(&state)?.ino()
        {
            return Err(io::Error::other("gate state changed during publication"));
        }
        Ok(())
    }

    pub fn commit(mut self, req: Request, start: Instant) -> i32 {
        match self.write(&req, start) {
            Ok(()) => 0,
            Err(e) => {
                eprintln!(
                    "gate lifecycle write failed at {}: {e}",
                    self.folder.display()
                );
                1
            }
        }
    }

    fn write(&mut self, req: &Request, start: Instant) -> io::Result<()> {
        if let Some(registry) = &self.registry {
            self.locks.pop();
            replace(&self.base, "run-registry.json", registry)?;
            self.locks.clear();
            self.reclaim(false)?;
        }
        replace(&self.dir, "gate-evidence.json", &self.ledger)?;
        self.locks.clear();
        let mut out = io::stdout().lock();
        out.write_all(self.output.as_bytes())?;
        self.locks.push(
            State::lock(&self.folder.join(".checkpoint-transaction.lock"))
                .ok_or(io::ErrorKind::WouldBlock)?,
        );
        let drift = Binding::drift(
            &self.project,
            &self.root,
            &self.packet["drift"]["required_docs_sha256"],
        )
        .ok_or(io::ErrorKind::InvalidData)?;
        self.reclaim(true)?;
        self.packet["drift"] = drift;
        self.packet["generation"] = json!(
            self.packet["generation"]
                .as_u64()
                .ok_or(io::ErrorKind::InvalidData)?
                + 1
        );
        self.packet["updated_at"] = json!(Binding::now().ok_or(io::ErrorKind::InvalidData)?);
        self.packet["checkpoint"]["first_unfinished"] = json!(self.next);
        if !req.batch {
            self.packet["checkpoint"]["last_completed"] = json!(req.entries[0].0);
        }
        self.packet.sort_all_objects();
        replace(&self.dir, "continuation.json", &self.packet.to_string())?;
        self.locks.clear();
        writeln!(out, "- continuation checkpoint: lifecycle recorded")?;
        let hook = if req.batch { "gate-batch" } else { "gate" };
        let stamp = Binding::now().ok_or(io::ErrorKind::InvalidData)?;
        let elapsed = start.elapsed().as_millis();
        let line=format!("{{\"hook\": \"{hook}\", \"recorded_at\": \"{stamp}\", \"status\": \"SUCCESS\", \"timings\": {{\"hook_total\": {elapsed}}}}}\n");
        self.timings.write_all(line.as_bytes())
    }
}
