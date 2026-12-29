//! owner: gate binding; allowed imports: local readers, identity, Git capture and hashing;
//! forbidden imports: writes and replay; callers/tests: gate_state, test_native_gate_lifecycle;
//! verification: stale session, route, evidence and lock controls.
#[path = "capsule_worktree_signature.rs"]
mod git;

use crate::{
    callback_state::LocalState, overhead_clock::OverheadClock, overhead_stamp::OverheadStamp,
    route_identity::RouteIdentity,
};
use git::WorktreeSignature as Git;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::path::Path;

impl Binding {
    pub(super) fn owner_error(row: &Value, folder: &Path) -> std::io::Error {
        let owner = &row["owner"];
        let pid = owner["pid"].as_i64().unwrap_or_default() as i32;
        let state = row["state"].as_str().unwrap_or("unknown");
        let id = row["run_id"].as_str().unwrap_or_default();
        let mut live = pid > 0
            && (unsafe { libc::kill(pid, 0) } == 0
                || std::io::Error::last_os_error().raw_os_error() == Some(libc::EPERM));
        #[cfg(target_os = "macos")]
        if live {
            if let Some((_, _, token)) = crate::darwin_process::DarwinParent::runtime_info(pid) {
                live = owner["start_token"]
                    .as_str()
                    .is_none_or(|v| v.is_empty() || v == token);
            }
        }
        let status = if pid < 1 {
            format!("unrecorded (run_state={state})")
        } else {
            let label = if live { "alive" } else { "exited" };
            format!("{label} (pid={pid}, run_state={state})")
        };
        let next = if live {
            "wait for the live owner to finish or start a fresh run in a separate worktree"
                .to_owned()
        } else {
            format!("start a fresh run with --continue-from {id}")
        };
        let ledger = folder.join("gate-evidence.json");
        std::io::Error::other(format!(
            "owner_changed at /run_id; owner_state={status}; ledger_path={}; next_action={next}",
            ledger.display()
        ))
    }

    // Only prove an empty advisory. Source edits, custom rules and over-25-path
    // notices need the full Python preview.
    pub(super) fn prose_preview(project: &Path) -> Option<()> {
        for name in [".agents/structure-rules.json", ".moru/structure-rules.json"] {
            if !matches!(project.join(name).symlink_metadata(), Err(e) if e.kind() == std::io::ErrorKind::NotFound)
            {
                return None;
            }
        }
        let (rules, status) = Git::git(
            project,
            &["ls-tree", "HEAD", "--", ".agents/structure-rules.json"],
            512,
        )?;
        if status != 0 || !rules.is_empty() {
            return None;
        }
        let (raw, status) = Git::git(
            project,
            &[
                "status",
                "--porcelain=v1",
                "-z",
                "--no-renames",
                "--untracked-files=all",
            ],
            65536,
        )?;
        let records = std::str::from_utf8(&raw).ok()?.strip_suffix('\0')?;
        if status != 0 || records.split('\0').count() > 25 {
            return None;
        }
        for row in records.split('\0') {
            let name = row.get(3..)?;
            if !matches!(row.get(..3)?, " M " | "M  " | "A  " | "?? ")
                || !name
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || b"_./-".contains(&c))
                || !matches!(Path::new(name).extension()?.to_str()?, "md" | "mdx")
                || !project.join(name).symlink_metadata().ok()?.is_file()
            {
                return None;
            }
        }
        Some(())
    }

    pub(super) fn ignored(project: &Path, folder: &Path) -> Option<bool> {
        let path = folder.join("continuation.json");
        Some(Git::git(project, &["check-ignore", "-q", "--", path.to_str()?], 128)?.1 == 0)
    }

    pub(super) fn read(path: &Path) -> Option<String> {
        LocalState::read(path, 1024 * 1024)
    }
}
fn hash(bytes: impl AsRef<[u8]>) -> String {
    format!("{:x}", Sha256::digest(bytes))
}
impl Binding {
    pub(super) fn now() -> Option<String> {
        let elapsed = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .ok()?;
        let time = OverheadClock::utc_seconds(elapsed.as_secs() as f64)?;
        Some(format!(
            "{}.{:06}+00:00",
            time.strip_suffix("+00:00")?,
            elapsed.subsec_micros()
        ))
    }
}
fn documents(p: &Value, root: &Path) -> Option<String> {
    let docs = &p["execution_snapshot"]["required_docs"];
    let expected = p["route"]["required_docs"].as_array()?;
    if expected.is_empty() || docs.as_array()?.len() != expected.len() {
        return None;
    }
    for (i, item) in expected.iter().enumerate() {
        let name = item.as_str()?;
        if !Path::new(name)
            .components()
            .all(|c| matches!(c, std::path::Component::Normal(_)))
            || root.join(name).canonicalize().ok()? != root.join(name)
        {
            return None;
        }
        let text = Binding::read(&root.join(name))?;
        if docs[i] != json!({"path":name,"sha256":hash(&text),"size_bytes":text.len()}) {
            return None;
        }
    }
    let mut sorted = docs.clone();
    sorted.sort_all_objects();
    Some(hash(sorted.to_string()))
}

fn capture(path: &Path) -> Option<Value> {
    let (bytes, status) = Git::git(path, &["rev-parse", "--verify", "HEAD"], 128)?;
    let head = std::str::from_utf8(&bytes).ok()?.trim();
    if status != 0 || head.len() != 40 {
        return None;
    }
    let tree = Git::capture_committed(path)?;
    Some(
        json!({"head":head,"worktree_fingerprint":tree["fingerprint"],"worktree_signature":tree["signature"]}),
    )
}

impl Binding {
    pub(super) fn drift(project: &Path, root: &Path, docs: &Value) -> Option<Value> {
        let project_state = capture(project)?;
        let rules = if root == project {
            project_state.clone()
        } else {
            capture(root)?
        };
        Some(json!({"project":project_state,"rules":rules,"required_docs_sha256":docs}))
    }
}
pub(super) struct Binding {
    pub route: Value,
    pub session: Value,
    pub digest: String,
    pub refresh: bool,
}
impl Binding {
    fn check_packet(packet: &Value) -> Option<()> {
        // Precomposed Hangul and printable ASCII are NFC. Defer every possible
        // Python secret prefix and all other Unicode to its complete validator.
        let objective = packet["work"]["objective"].as_str()?;
        if objective.is_empty()
            || objective.chars().count() > 280
            || !objective
                .chars()
                .all(|c| c == ' ' || c.is_ascii_graphic() || ('가'..='힣').contains(&c))
            || [
                "-----BEGIN",
                "AKIA",
                "ASIA",
                "ghp_",
                "gho_",
                "ghu_",
                "ghs_",
                "ghr_",
                "github_pat_",
                "sk-",
                "xox",
                "eyJ",
                "://",
            ]
            .iter()
            .any(|s| objective.contains(s))
        {
            return None;
        }
        if packet["storage_class"] != "project_local_never_sync"
            || packet["checkpoint"]["mutation_count"].as_u64()? >= (1 << 53)
            || packet["work"].as_object()?.len() != 8
            || [
                "blockers",
                "changed_scope",
                "decisions",
                "inspected_scope",
                "non_goals",
                "remaining_work",
                "verification",
            ]
            .iter()
            .any(|k| packet["work"][k] != json!([]))
        {
            return None;
        }
        if packet["drift"].as_object()?.len() != 3 {
            return None;
        }
        for root in ["project", "rules"] {
            let facts = &packet["drift"][root];
            if facts.as_object()?.len() != 3 {
                return None;
            }
            for (key, size) in [
                ("head", 40),
                ("worktree_signature", 64),
                ("worktree_fingerprint", 64),
            ] {
                let value = facts[key].as_str()?;
                if value.len() != size
                    || !value
                        .bytes()
                        .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
                {
                    return None;
                }
            }
        }
        let checkpoint = &packet["checkpoint"];
        if !checkpoint["initial_head"]
            .as_str()
            .is_some_and(|s| s.len() == 40 && s.bytes().all(|b| b.is_ascii_hexdigit()))
        {
            return None;
        }
        for key in ["first_unfinished", "last_completed"] {
            let v = checkpoint.get(key)?;
            if !v.is_null()
                && !v.as_str().is_some_and(|s| {
                    s.starts_with(|c: char| c.is_ascii_alphanumeric())
                        && s.len() <= 64
                        && s.bytes()
                            .all(|b| b.is_ascii_alphanumeric() || b" _./-".contains(&b))
                })
            {
                return None;
            }
        }
        Some(())
    }

    pub fn verify(
        project: &Path,
        root: &Path,
        path: &Path,
        identity: (&str, &str),
        run: &Value,
        ledger: &Value,
        packet: &Value,
    ) -> Option<Self> {
        let bytes = Binding::read(path)?;
        let p: Value = serde_json::from_str(&bytes).ok()?;
        let rid = path.parent()?.file_name()?.to_str()?;
        let relative = path.strip_prefix(project).ok()?.to_str()?;
        let (runtime, id) = identity;
        super::session::Session::settled(path, &p, runtime, id)?;
        let session = json!({"runtime":runtime,"session_id":id});
        let class = &p["route"]["request_classification"];
        let envelope = &class["intent_envelope"];
        let generation = run["resume_generation"].as_u64()?;
        let mut session = session;
        if generation != 0 || p["runtime_session"].get("resume_generation").is_some() {
            session["resume_generation"] = json!(generation);
        }
        if rid.len() != 32
            || !rid.bytes().all(|b| b.is_ascii_hexdigit())
            || relative != format!(".moru/runs/{rid}/preflight.json")
            || p["project"] != project.to_str()?
            || p["rules"] != root.to_str()?
            || p["agent_run_id"] != rid
            || p["runtime_session"] != session
            || p["work"] != json!({"schema_version":1,"id":rid,"previous_action":""})
            || p["execution_mode"]["read_only"].as_bool().is_none()
            || class["grill_me"] != false
            || envelope["schema_valid"] != true
            || envelope["failures"] != json!([])
            || !matches!(
                envelope["effective_effect"].as_str()?,
                "local_write" | "git_write" | "external_write" | "destructive" | "read"
            )
            || p["route"]["blocking"] != json!([])
            || p["route"]["missing"] != json!([])
            || run["state"] != "running"
            || run["command"] != p["route"]["command"]
            || run["run_id"] != rid
            || run["project_id"] != hash(project.to_str()?)
            || run["evidence_key"] != hash(relative)
            || run["evidence_name"] != "preflight.json"
            || run["owner"] != current_owner()?
        {
            return None;
        }
        let identity = RouteIdentity::probe(
            &serde_json::to_vec(&json!({"route":p["route"],"intake":p["request_intake"]})).ok()?,
        )?;
        let snapshot = &p["execution_snapshot"];
        for k in ["request_fingerprint", "route_fingerprint"] {
            if identity[k] != run[k] || snapshot[k] != run[k] {
                return None;
            }
        }
        let mut canonical = snapshot.clone();
        canonical.sort_all_objects();
        let digest = hash(canonical.to_string());
        let file = hash(bytes);
        if snapshot.as_object()?.len() != 4
            || snapshot["schema_version"] != 1
            || !canonical.to_string().is_ascii()
            || ledger["schema_version"] != 1
            || ledger["preflight_evidence"] != path.to_str()?
            || ledger["route_fingerprint"] != identity["route_fingerprint"]
            || ledger["preflight_evidence_sha256"] != file
            || ledger["entries"].as_array()?.iter().any(|e| {
                e["status"] != "SUCCESS"
                    || e["fields"]["execution_capsule_binding"] != digest
                    || e["gate"].as_str().is_none()
            })
            || ledger["entries"][0]["gate"] != "request intake"
            || ledger["entries"][0]["status"] != "SUCCESS"
            || ledger["entries"][0]["fields"]["execution_capsule_binding"] != digest
            || packet["binding"]
                != json!({"kind":"preflight_snapshot","filename":"preflight.json","binding_sha256":digest,"file_sha256":file})
            || packet["schema_version"] != 1
            || packet["generation"].as_u64()? >= (1 << 53) - 1
            || packet["run_id"] != rid
            || !matches!(
                packet["phase"].as_str()?,
                "scoped" | "acting" | "reviewing" | "verifying"
            )
            || packet["work"].get("requirements").is_some()
            || !packet["checkpoint"].get("mutation_pending")?.is_null()
            || packet["drift"]["required_docs_sha256"] != documents(&p, root)?
        {
            return None;
        }
        Self::check_packet(packet)?;
        let updated = run["updated_at"].as_str()?;
        for value in [
            updated,
            packet["updated_at"].as_str()?,
            run["started_at"].as_str()?,
        ] {
            if !value.ends_with("+00:00")
                || !matches!(value.len(), 25 | 32)
                || !OverheadStamp::parse(value)??.aware()
            {
                return None;
            }
        }
        let age =
            OverheadStamp::parse(&Self::now()?)??.ticks() - OverheadStamp::parse(updated)??.ticks();
        if !updated.ends_with("+00:00") || !(-999999..3_599_000_000).contains(&age) {
            return None;
        }
        Some(Self {
            route: p["route"].clone(),
            session,
            digest,
            refresh: age >= 60_000_000,
        })
    }
}

#[cfg(not(target_os = "macos"))]
fn current_owner() -> Option<Value> {
    None
}

#[cfg(target_os = "macos")]
fn current_owner() -> Option<Value> {
    use crate::darwin_process::DarwinParent;
    let runtime = |name: &str| {
        matches!(
            name,
            "agy" | "agy-real" | "codex" | "claude" | "grok" | "muse"
        ) || ["grok-macos", "grok-linux", "muse-bin-"]
            .iter()
            .any(|s| name.starts_with(s))
    };
    let leader = unsafe { libc::getsid(0) };
    if leader <= 1 {
        return None;
    }
    let (parent, name, birth) = DarwinParent::runtime_info(leader)?;
    if runtime(&name) {
        return Some(json!({"pid":leader,"start_token":birth}));
    }
    let mut pid = if unsafe { libc::getpid() } == leader {
        leader
    } else {
        unsafe { libc::getppid() }
    };
    for _ in 0..32 {
        if pid <= 1 || pid == leader {
            break;
        }
        let (next, name, birth) = DarwinParent::runtime_info(pid)?;
        if runtime(&name) {
            return Some(json!({"pid":pid,"start_token":birth}));
        }
        pid = next;
    }
    let anchor = if parent == 1 { leader } else { parent };
    Some(json!({"pid":anchor,"start_token":DarwinParent::runtime_info(anchor)?.2}))
}
