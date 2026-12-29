//! owner: HQ preflight transaction; allowed imports: guarded completion, process capture, atomic sibling, JSON;
//! forbidden imports: worker dispatch, grants; callers/tests: agent_sub_run_preflight, test_native_hq_preflight;
//! verification: real launcher against Python and a recording child.
use crate::{atomic_sibling::AtomicSibling, python_text::PythonText, read_process::status::capture_status};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    ffi::CString,
    fs,
    os::unix::{fs::DirBuilderExt, process::ExitStatusExt},
    path::Path,
    process::Command,
    time::Duration,
};

fn excerpt(text: &str) -> String {
    let mut lines = 0;
    let mut prev = ' ';
    let mut result = String::new();
    for c in text.chars().take(401) {
        let pair = prev == '\r' && c == '\n';
        if lines == 3 && !pair {
            break;
        }
        if !pair && matches!(c, '\n'..='\r' | '\x1c'..='\x1e' | '\u{85}' | '\u{2028}' | '\u{2029}') {
            lines += 1;
        }
        result.push(c);
        prev = c;
    }
    if result.chars().count() > 400 {
        result.chars().take(398).collect::<String>() + " …"
    } else {
        result
    }
}

fn normalize(raw: Vec<u8>) -> Result<String, String> {
    String::from_utf8(raw).map(|s| s.replace("\r\n", "\n").replace('\r', "\n")).map_err(|e| e.to_string())
}

pub(super) fn run(root: &Path, p: &Value) -> Option<Value> {
    let get = |k: &str| p.get(k)?.as_str();
    let work = Path::new(get("work")?);
    let runtime = get("runtime")?;
    let session = get("session")?;
    let route = get("route")?;
    let prompt = get("prompt")?;
    let seconds = p["timeout"].as_u64()?;
    let key = match runtime {
        "claude" => "CLAUDE_CODE_SESSION_ID",
        "codex" => "CODEX_THREAD_ID",
        "antigravity" => "ANTIGRAVITY_CONVERSATION_ID",
        "grok" => "GROK_SESSION_ID",
        _ => return None,
    };
    if get("rules")? != root.to_str()?
        || !work.is_dir()
        || work.canonicalize().ok()?.to_str()? != get("work")?
        || !(1..=600).contains(&seconds)
        || prompt.trim().is_empty()
        || !Path::new(get("python")?).is_absolute()
        || !p["rebind"].is_boolean()
        || !session.is_ascii()
        || session.is_empty()
        || session.len() > 128
        || !session.bytes().enumerate().all(|(i, b)| b.is_ascii_alphanumeric() || b == b'_' || i > 0 && b".:-".contains(&b))
    {
        return None;
    }
    let readonly = get("isolation")? == "readonly";
    let effect = get("requested")?;
    let target = get("target")?;
    if effect != get("approved")? {
        return None;
    }
    if readonly {
        if target != get("work")? || effect != "read" || !matches!(route, "review" | "analysis" | "triage") {
            return None;
        }
    } else {
        if get("isolation")? != "worktree"
            || !matches!(effect, "read" | "local_write" | "git_write")
            || !matches!(route, "analysis" | "feature" | "small-change" | "bugfix" | "writing" | "test" | "review")
            || work.file_name()?.to_str()? != format!("hq-{}", get("req")?)
            || !target.bytes().all(|b| b.is_ascii_alphanumeric() || b"_@%+=:,./-".contains(&b))
        {
            return None;
        }
        let facts = crate::stop_state::linked::judgment(Path::new(target), work)?;
        if facts["requiresOwner"] != false || facts["protected"] != false || facts["branch"].as_str()?.starts_with("release/") {
            return None;
        }
    }
    if let Some(req) = get("req") {
        if req.len() > 128 || req.is_empty() || !req.bytes().all(|b| b.is_ascii_alphanumeric() || b"_.:-".contains(&b)) {
            return None;
        }
        let file = Path::new(get("project")?).join(".moru/hq/sub-requests").join(format!("{req}.json"));
        if file.is_symlink()
            || (file.try_exists().ok()?
                && serde_json::from_slice::<Value>(&fs::read(file).ok()?).ok()?.get("approvedDiscard").is_some())
        {
            return None;
        }
    }
    let mut child = Command::new(get("python")?);
    child.current_dir(work).arg(root.join("scripts/agent-hook.py")).args([
        "start",
        "--project",
        get("work")?,
        "--rules",
        get("rules")?,
        "--command",
        route,
        "--request",
        &excerpt(prompt),
        "--intent",
        get("intent")?,
        "--target-summary",
        get("summary")?,
        "--requested-effect",
        effect,
        "--runtime",
        runtime,
        "--runtime-session-id",
        session,
    ]);
    if readonly {
        child.arg("--read-only");
    }
    if effect == "git_write" {
        child.args(["--approved-effect", effect]);
    }
    for name in "MORU_AI_TOOL MORU_SESSION_ID MORU_RUN_ID MORU_WORKER_EVIDENCE MORU_HQ_RUN_ID
        MORU_HQ_ATTEMPT_RUN_ID MORU_HQ_SUB_REQUEST_ID MORU_WORKER_RESERVATION_TOKEN MORU_PARENT_EVIDENCE_READONLY
        MORU_CAPABILITY_ENFORCEMENT MORU_SUB_RUN_EVIDENCE MORU_CORE_RUN_ID MORU_HQ_APPROVED_EFFECT MORU_RAW_AGENTS_GRANT
        CLAUDE_SESSION_ID CLAUDE_CODE_SESSION_ID CODEX_THREAD_ID ANTIGRAVITY_CONVERSATION_ID AGY_CONVERSATION_ID
        GROK_SESSION_ID GEMINI_SESSION_ID"
        .split_whitespace()
    {
        child.env_remove(name);
    }
    child.env("MORU_AI_TOOL", runtime).env(key, session);
    for (field, name) in [("hq", "MORU_HQ_ATTEMPT_RUN_ID"), ("req", "MORU_HQ_SUB_REQUEST_ID")] {
        if let Some(value) = get(field).filter(|v| !v.is_empty()) {
            child.env(name, value);
        }
    }
    // From here on every exit is terminal. Never return the decline sentinel.
    let Ok(Some((out, err, status))) = capture_status(&mut child, Duration::from_secs(seconds), None, None) else {
        return Some(
            json!({"timeout":format!("MORU_START_TIMEOUT retryable=true Moru sub-run start timed out after {seconds}s")}),
        );
    };
    if !status.success() {
        let code = status.code().unwrap_or_else(|| -status.signal().unwrap_or(1));
        let raw = if !err.is_empty() {
            err
        } else if !out.is_empty() {
            out
        } else {
            b"unknown".to_vec()
        };
        let detail: String = normalize(raw).unwrap_or_default().trim_matches(PythonText::whitespace).chars().take(400).collect();
        return Some(json!({"error":format!("Moru sub-run start failed (exit {code}): {detail}")}));
    }
    Some(normalize(out).and_then(|s| finish(p, work, &s)).unwrap_or_else(|error| json!({"error":error})))
}

fn finish(p: &Value, work: &Path, stdout: &str) -> Result<Value, String> {
    let mut id = "";
    let mut file = Path::new("");
    for line in stdout.lines().map(str::trim) {
        if let Some(s) = line.strip_prefix("- run id:") {
            id = s.trim();
        }
        if let Some(s) = line.strip_prefix("- evidence:") {
            file = Path::new(s.trim());
        }
    }
    if id.is_empty() || !file.is_file() {
        return Err("Moru sub-run start did not emit a valid bound preflight evidence path".into());
    }
    let file = file.canonicalize().map_err(|e| e.to_string())?;
    let directory = file.parent().ok_or("invalid evidence")?;
    let path = file.to_str().ok_or("invalid evidence path")?;
    if !work.join(".moru/runs").canonicalize().is_ok_and(|runs| directory.starts_with(runs)) {
        return Err(format!("preflight evidence ({path}) is outside work_dir ({})", work.display()));
    }
    let raw = fs::read_to_string(&file).map_err(|e| e.to_string())?;
    let Ok(data) = serde_json::from_str::<Value>(&raw) else {
        return Ok(json!({"invalid_json":raw}));
    };
    if data["runtime_session"]["session_id"] != p["session"] {
        return Err("preflight evidence session binding does not match requested session_id".into());
    }
    if data["project"].as_str().and_then(|s| Path::new(s).canonicalize().ok()).as_deref() != Some(work) {
        return Err("preflight evidence project does not match work_dir".into());
    }
    let session = p["session"].as_str().unwrap();
    let rebind = p["rebind"] == true;
    let quoted = PythonText::json_ascii(work.to_str().unwrap()).ok_or("invalid path")?;
    let marker = format!(
        r#"{{"schema": 1, "placeholderSessionId": "{session}", "workDir": {quoted}, "runtime": {}, "rebind": {rebind}}}"#,
        p["runtime"]
    );
    let marker_path = directory.join("sub-run-binding.json");
    if marker_path.is_symlink() {
        return Err("unsafe binding marker".into());
    }
    fs::write(&marker_path, marker).map_err(|e| {
        format!(
            "[Errno {}] {}: '{}'",
            e.raw_os_error().unwrap_or(0),
            e.to_string().split(" (os error").next().unwrap_or_default(),
            marker_path.display()
        )
    })?;
    let mut env = json!({"MORU_SUB_RUN_EVIDENCE":path,"MORU_CORE_RUN_ID":id,"MORU_SUB_RUN_SESSION_ID":session,
        "MORU_HQ_REQUESTING_PROJECT":p["project"],"MORU_HQ_TARGET_REPO":p["target"],"MORU_HQ_APPROVED_EFFECT":p["approved"]});
    if p["hq"].as_str().is_some_and(|v| !v.is_empty()) {
        env["MORU_HQ_ATTEMPT_RUN_ID"] = p["hq"].clone();
    }
    let suffix = if rebind { " (placeholder; first hook binds your session)" } else { "" };
    let target = p["target"].as_str().unwrap();
    let cwd = if p["isolation"] == "readonly" { "target repo" } else { work.to_str().unwrap() };
    let effect = p["approved"].as_str().unwrap();
    let mut header=format!("[Moru Sub-Run Preflight]\n- Target repo: {target}\n- cwd: {cwd}\n- Run: {id}\n- Evidence: {path}\n- Session: {session}{suffix}\n- Approved effect: {effect} (no escalation without approval)\n");
    if effect == "read" {
        header.push_str("Already started. Keep the project read-only. Even with no diff, follow the bound route's required gates, review if required, and finish. The hooks may record only this run's Moru evidence.\n\
If plan mode or permissions prevent closeout, report findings and the blocked step once. Keep restrictions in place, do not request write access or claim verification.");
    } else {
        header.push_str("Already started. Use this run for review and finish before reporting completion.");
        if effect == "git_write" {
            header.push_str(&format!("\nFor approved commits, stage named files and check the staged diff before committing. Preserve unrelated edits and existing staged work.\n\
Only for owner-approved local main integration, review the entire main..HEAD range and pending edits.\n\
Run your own checks, review and finish here, then commit any approved edits. Never reuse another receipt.\n\
Verify a clean target on main, ancestry and exact reviewed HEAD. In this session run\n\
git -C {target} merge --ff-only <full-reviewed-SHA>\n\
Verify main afterwards. A commit alone does not authorize merging. No push or deployment."));
        }
    }
    header.push_str("\n\n");
    let text = p["prompt"].as_str().unwrap();
    let prompt = header.clone() + &brief(directory, text)?;
    Ok(json!({"handoff":{"rebind":rebind,"coreRunId":id,"evidencePath":path,"sessionId":session,"runtime":p["runtime"],
        "requestingProject":p["project"],"targetRepo":p["target"],"workDir":work,"route":p["route"],
        "requestedEffect":p["requested"],"approvedEffect":p["approved"],"env":env,"prompt":prompt,
        "contextUsage":{"originalBytes":header.len()+text.len(),"injectedBytes":prompt.len()}}}))
}

fn brief(directory: &Path, text: &str) -> Result<String, String> {
    if text.len() <= 8192 {
        return Ok(text.into());
    }
    let context = directory.join("context");
    fs::DirBuilder::new().mode(0o700).recursive(true).create(&context).map_err(|e| e.to_string())?;
    let name = format!("{:x}.txt", Sha256::digest(text.as_bytes()));
    let suffix = format!("\n\n[Context abbreviated; read the full text at {}]", context.join(&name).display());
    let mut end = 8192usize.checked_sub(suffix.len()).ok_or("context budget is smaller than the reference path")?;
    while !text.is_char_boundary(end) {
        end -= 1;
    }
    let dir = AtomicSibling::open_directory(&context).ok_or("invalid context directory")?;
    let tmp = CString::new(format!(".brief-{}", std::process::id())).unwrap();
    AtomicSibling::Private.replace(&dir, &tmp, &CString::new(name).unwrap(), text.as_bytes()).map_err(|e| e.to_string())?;
    Ok(text[..end].to_owned() + &suffix)
}
