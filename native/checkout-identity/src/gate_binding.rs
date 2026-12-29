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
    let expected: &[&str] = if p["route"]["command"] == "feature" {
        &[
            "common/skills/agent-operating-skill/SKILL.md",
            "workflows/skills/feature-implementation/references/current-guidance.md",
            "common/skills/testing/references/final-check.md",
            "workflows/skills/review-and-commit/SKILL.md",
        ]
    } else {
        &[
            "common/skills/agent-operating-skill/SKILL.md",
            "common/skills/performance-verification/SKILL.md",
            "common/skills/performance-verification/references/current-guidance.md",
            "common/skills/web-performance-verification/SKILL.md",
            "common/skills/web-performance-verification/references/current-guidance.md",
            "common/skills/testing/SKILL.md",
            "common/skills/scenario-driven-testing/references/current-guidance.md",
        ]
    };
    if p["route"]["required_docs"] != json!(expected) || docs.as_array()?.len() != expected.len() {
        return None;
    }
    for (i, name) in expected.iter().enumerate() {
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
    let verified =
        Git::capture(&json!({"path":path,"max_files":5000,"max_bytes":268435456,"strong":false}))?;
    if verified["signature"] != tree["signature"] {
        return None;
    }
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
    pub feature: bool,
    pub session: Value,
    pub digest: String,
    pub refresh: bool,
}
impl Binding {
    pub fn verify(
        project: &Path,
        root: &Path,
        path: &Path,
        id: &str,
        run: &Value,
        ledger: &Value,
        packet: &Value,
    ) -> Option<Self> {
        let bytes = Binding::read(path)?;
        let p: Value = serde_json::from_str(&bytes).ok()?;
        let rid = path.parent()?.file_name()?.to_str()?;
        let relative = path.strip_prefix(project).ok()?.to_str()?;
        let session = json!({"runtime":"codex","session_id":id});
        let class = &p["route"]["request_classification"];
        let envelope = &class["intent_envelope"];
        let feature = match p["route"]["command"].as_str()? {
            "feature"
                if p["route"]["gates"]
                    == json!(["tests", "review hook", "retrospective check"]) =>
            {
                true
            }
            "webperf" if p["route"]["gates"] == json!(super::WEB_GATES) => false,
            _ => return None,
        };
        if rid.len() != 32
            || !rid.bytes().all(|b| b.is_ascii_hexdigit())
            || relative != format!(".moru/runs/{rid}/preflight.json")
            || p["project"] != project.to_str()?
            || p["rules"] != root.to_str()?
            || p["agent_run_id"] != rid
            || p["runtime_session"] != session
            || p["work"] != json!({"schema_version":1,"id":rid,"previous_action":""})
            || p["execution_mode"] != json!({"read_only":false})
            || class["grill_me"] != false
            || envelope["schema_valid"] != true
            || envelope["failures"] != json!([])
            || !matches!(
                envelope["effective_effect"].as_str()?,
                "local_write" | "git_write"
            )
            || p["route"]["blocking"] != json!([])
            || p["route"]["missing"] != json!([])
            || run["state"] != "running"
            || run["command"] != p["route"]["command"]
            || run["run_id"] != rid
            || run["project_id"] != hash(project.to_str()?)
            || run["evidence_key"] != hash(relative)
            || run["evidence_name"] != "preflight.json"
            || run["resume_generation"] != 0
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
            || ledger["entries"].as_array()?.len() != 1
            || ledger["entries"][0]["gate"] != "request intake"
            || ledger["entries"][0]["status"] != "SUCCESS"
            || ledger["entries"][0]["fields"]["execution_capsule_binding"] != digest
            || packet["binding"]
                != json!({"kind":"preflight_snapshot","filename":"preflight.json","binding_sha256":digest,"file_sha256":file})
            || packet["schema_version"] != 1
            || packet["generation"] != 0
            || packet["run_id"] != rid
            || packet["phase"] != "scoped"
            || packet["work"].get("requirements").is_some()
            || packet["checkpoint"]["first_unfinished"]
                != (if feature { "tests" } else { "source docs" })
            || !packet["checkpoint"].get("mutation_pending")?.is_null()
            || packet["drift"]["required_docs_sha256"] != documents(&p, root)?
        {
            return None;
        }
        if packet["storage_class"] != "project_local_never_sync"
            || packet["checkpoint"]["mutation_count"] != 0
            || packet["checkpoint"]["initial_head"] != packet["drift"]["project"]["head"]
            || packet["checkpoint"].get("last_completed")? != &Value::Null
            || packet["work"]
                != json!({"blockers":[],"changed_scope":[],"decisions":[],"inspected_scope":[],"non_goals":[],"objective":format!("{} workflow",run["command"].as_str()?),"remaining_work":[],"verification":[]})
        {
            return None;
        }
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
            feature,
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
