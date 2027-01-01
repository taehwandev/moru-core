//! owner: admitted gate transaction; allowed imports: local state, atomic sibling, gate binding;
//! forbidden imports: Python and network; callers/tests: gate_process, test_native_gate_lifecycle;
//! verification: state tree parity, contention and failure after ledger replacement.
use super::{binding::Binding, Request};
use crate::{
    atomic_sibling::AtomicSibling as Atomic,
    callback_state::{LocalLock, LocalState as State},
};
use serde_json::{json, Value};
use std::{
    ffi::CString,
    fs::{self, File},
    io::{self, Write},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::{Path, PathBuf},
    time::Instant,
};

pub(super) struct Transaction {
    base: File,
    dir: File,
    folder: PathBuf,
    locks: Vec<LocalLock>,
    project: PathBuf,
    root: PathBuf,
    original: String,
    preflight: String,
    run: Value,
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
    Some(crate::python_text::PythonText::escape_json_unicode(&bytes) + "\n")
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
        identity: (&str, &str),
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
        let b = Binding::verify(project, root, path, identity, run, &ledger, &packet)?;
        let drift = Binding::drift(project, root, &packet["drift"]["required_docs_sha256"])?;
        if preflight != Binding::read(path)? {
            return None;
        }
        let (output, next) = req.output(&b.route, &ledger)?;
        if output.contains("review hook:") {
            Binding::empty_preview(project, &drift["project"]["worktree_signature"])?;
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
        let run = run.clone();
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
        Some(Self {
            output,
            next,
            run,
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

    fn claim(state: &Path) -> Option<Vec<LocalLock>> {
        Some(vec![
            State::lock(&state.join(".state.lock.lock"))?,
            State::lock(&state.join(".run-registry.json.lock"))?,
        ])
    }

    // Python state_lock uses blocking flock. Never fall back after publication.
    fn wait(path: &Path) -> io::Result<File> {
        let file = File::options()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(path)?;
        if !file.metadata()?.is_file() {
            return Err(io::ErrorKind::InvalidData.into());
        }
        file.lock()?;
        Ok(file)
    }

    fn registry_snapshot(&mut self) -> io::Result<Value> {
        let state = self.project.join(".moru");
        self.locks
            .push(LocalLock(Self::wait(&state.join(".state.lock.lock"))?));
        self.locks.push(LocalLock(Self::wait(
            &state.join(".run-registry.json.lock"),
        )?));
        if self.dir.metadata()?.ino() != fs::symlink_metadata(&self.folder)?.ino()
            || self.base.metadata()?.ino() != fs::symlink_metadata(&state)?.ino()
            || Binding::read(&self.folder.join("preflight.json")).as_ref() != Some(&self.preflight)
        {
            return Err(io::Error::other("gate state changed during publication"));
        }
        let raw =
            Binding::read(&state.join("run-registry.json")).ok_or(io::ErrorKind::InvalidData)?;
        Ok(serde_json::from_str(&raw)?)
    }

    fn ledger_claim(&mut self) -> io::Result<bool> {
        let registry = self.registry_snapshot()?;
        self.locks.push(LocalLock(Self::wait(
            &self.folder.join(".gate-evidence.json.lock"),
        )?));
        let rows = registry["runs"]
            .as_array()
            .ok_or(io::ErrorKind::InvalidData)?;
        let Some(row) = rows
            .iter()
            .rev()
            .find(|r| r["evidence_key"] == self.run["evidence_key"])
        else {
            return Ok(false);
        };
        if Binding::read(&self.folder.join("gate-evidence.json")).as_ref() != Some(&self.original) {
            return Err(io::Error::other("gate state changed during publication"));
        }
        Ok(row["run_id"] == self.run["run_id"]
            && row["owner"] == self.run["owner"]
            && matches!(
                row["state"].as_str(),
                Some("running" | "paused" | "resuming" | "failed" | "reconcile_required")
            ))
    }

    fn owner(&mut self, opening: Option<&Value>) -> io::Result<Value> {
        let registry = self.registry_snapshot()?;
        let row = registry["runs"]
            .as_array()
            .and_then(|rows| rows.iter().find(|r| r["run_id"] == self.run["run_id"]))
            .ok_or_else(|| io::Error::other("unknown_run at /run_id"))?;
        if opening.is_some() && !matches!(row["state"].as_str(), Some("running" | "resuming")) {
            return Err(io::Error::other("run_not_active at /run_id"));
        }
        if row["owner"] != self.run["owner"] {
            return Err(Binding::owner_error(row, &self.folder));
        }
        if opening.is_some_and(|v| v != &row["resume_generation"]) {
            return Err(io::Error::other("resume_generation_changed at /run_id"));
        }
        Ok(row["resume_generation"].clone())
    }

    pub fn commit(mut self, req: Request, start: Instant) -> i32 {
        match self.write(&req, start) {
            Ok(code) => code,
            Err(e) => {
                eprintln!(
                    "gate lifecycle write failed at {}: {e}",
                    self.folder.display()
                );
                1
            }
        }
    }

    fn write(&mut self, req: &Request, start: Instant) -> io::Result<i32> {
        let hook = if req.batch { "gate-batch" } else { "gate" };
        let mut writable = true;
        if let Some(registry) = &self.registry {
            self.locks.pop();
            replace(&self.base, "run-registry.json", registry)?;
            self.locks.clear();
            // Recheck the local-only boundary outside the shared registry locks.
            if !Binding::ignored(&self.project, &self.folder).unwrap_or(false) {
                return Err(io::Error::other("gate state changed during publication"));
            }
            writable = self.ledger_claim()?;
        }
        if writable {
            replace(&self.dir, "gate-evidence.json", &self.ledger)?;
        }
        self.locks.clear();
        let mut out = io::stdout().lock();
        if writable {
            out.write_all(self.output.as_bytes())?;
        } else {
            writeln!(out, "FAIL {hook}\n- gate evidence ledger update failed: gate evidence write rejected: this run claim is not writable by the caller; either another live session owns it, the claim changed, or the run is already settled. A failed or reconcile_required run stays writable so its owner can record the missing gates and rerun finish.\n- invocation request: this call was rejected before any gate ran, so no checkpoint failed and there is nothing to repair. Do not run repair-verify; correct the reported argument and rerun the same hook")?;
        }
        let checkpoint = self.checkpoint(req, writable);
        self.locks.clear();
        match checkpoint {
            Ok(()) => writeln!(out, "- continuation checkpoint: lifecycle recorded")?,
            Err(e) => writeln!(
                out,
                "- continuation checkpoint: unavailable ({e}); lifecycle continues"
            )?,
        }
        let stamp = Binding::now().ok_or(io::ErrorKind::InvalidData)?;
        let elapsed = start.elapsed().as_millis();
        let status = if writable { "SUCCESS" } else { "FAIL" };
        let line=format!("{{\"hook\": \"{hook}\", \"recorded_at\": \"{stamp}\", \"status\": \"{status}\", \"timings\": {{\"hook_total\": {elapsed}}}}}\n");
        self.timings.write_all(line.as_bytes())?;
        Ok(i32::from(!writable))
    }

    fn checkpoint(&mut self, req: &Request, writable: bool) -> io::Result<()> {
        let _transaction = LocalLock(Self::wait(
            &self.folder.join(".checkpoint-transaction.lock"),
        )?);
        let generation = self.owner(None)?;
        self.locks.clear();
        if !self.folder.join("continuation.json").try_exists()? {
            return Err(io::Error::other("missing_packet at "));
        }
        let drift = Binding::drift(
            &self.project,
            &self.root,
            &self.packet["drift"]["required_docs_sha256"],
        )
        .ok_or(io::ErrorKind::InvalidData)?;
        self.owner(Some(&generation))?;
        if Binding::read(&self.folder.join("continuation.json")).as_ref()
            != Some(&self.packet.to_string())
            || !Binding::ignored(&self.project, &self.folder).unwrap_or(false)
        {
            return Err(io::Error::other(
                "checkpoint_generation_changed at /generation",
            ));
        }
        self.packet["drift"] = drift;
        self.packet["generation"] = json!(
            self.packet["generation"]
                .as_u64()
                .ok_or(io::ErrorKind::InvalidData)?
                + 1
        );
        self.packet["updated_at"] = json!(Binding::now().ok_or(io::ErrorKind::InvalidData)?);
        self.packet["checkpoint"]["first_unfinished"] = json!(self.next);
        if writable && !req.batch {
            self.packet["checkpoint"]["last_completed"] = json!(req.entries[0].0);
        }
        self.packet.sort_all_objects();
        replace(&self.dir, "continuation.json", &self.packet.to_string()).map_err(|e| {
            if let Some(n) = e.raw_os_error() {
                io::Error::other(format!(
                    "[Errno {n}] {}",
                    e.to_string().split(" (os error").next().unwrap_or_default()
                ))
            } else {
                e
            }
        })
    }
}
