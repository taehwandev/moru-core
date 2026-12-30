//! Test-only scope oracle and locked live claim transitions.
use super::*;
use serde_json::json;
use sha2::{Digest, Sha256};

#[test]
fn guard_differential() {
    use crate::pretool_process as gate;
    use std::io::BufRead;
    if env::var_os("MORU_TEST_SCOPE_STREAM").is_none() {
        return;
    }
    let root = env::current_dir().unwrap();
    for line in std::io::stdin().lock().lines() {
        let (cmd, denied): (String, bool) = serde_json::from_str(&line.unwrap()).unwrap();
        let bound = env::var_os("MORU_TEST_ACTIVE").is_some();
        let guarded = gate::guarded_command(&cmd);
        let read = (!guarded || bound && gate::quoted_reader(&cmd))
            && !gate::worker_syntax(&cmd)
            && crate::pretool_scope::read_sequence(&cmd, &root).is_some();
        let writable = || {
            let global = PathBuf::from(env::var_os("MORU_STATE_HOME").unwrap());
            scope::Scope::inspect(&cmd, &root, &global)
                .is_some_and(|s| s.kind != "read_only" && s.projects.roots == [root.as_path()])
        };
        let admitted = gate::LeaderCheck::outside(&root).is_some()
            && (read || bound && !guarded && writable());
        println!(
            "guard {}",
            if !admitted {
                "-"
            } else if denied {
                "!"
            } else {
                "+"
            }
        );
    }
}

// No command, operand or path is written to the log even on mismatch.
#[test]
fn bound_scope_differential() {
    use std::io::BufRead;
    if env::var_os("MORU_TEST_SCOPE_STREAM").is_none() {
        return;
    }
    let root = env::current_dir().unwrap();
    let global = PathBuf::from(env::var_os("MORU_STATE_HOME").unwrap());
    for line in std::io::stdin().lock().lines() {
        let row: Value = serde_json::from_str(&line.unwrap()).unwrap();
        let command = row[0].as_str().unwrap();
        if crate::pretool_process::guarded_command(command)
            && !(crate::pretool_process::quoted_reader(command)
                && crate::pretool_scope::read_sequence(command, &root).is_some())
        {
            println!("scope -");
            continue;
        }
        let Some(actual) = scope::Scope::inspect(command, &root, &global) else {
            println!("scope -");
            continue;
        };
        let fields = json!([
            actual.kind,
            actual.effective,
            actual.command_cwd,
            actual.simple,
            actual.projects.roots
        ]);
        let mut differences = String::new();
        for (i, field) in ["kind", "effective", "command", "simple", "roots"]
            .iter()
            .enumerate()
        {
            if fields[i] != row[1][i] {
                differences.push_str(field);
                differences.push(' ');
            }
        }
        if !row[2].as_bool().unwrap() {
            differences.push_str("guard");
        }
        println!("scope +{differences}");
    }
}

fn fixture(root: &Path, session: &str, id: &str) -> Value {
    let digest = |s: &str| format!("{:x}", Sha256::digest(s.as_bytes()));
    let relative = format!(".moru/runs/{id}/preflight.json");
    let path = root.join(&relative);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    let fingerprint = "0".repeat(64);
    let evidence = json!({
        "project":root,"agent_run_id":id,
        "runtime_session":{"runtime":"claude","session_id":session},
        "execution_mode":{"read_only":false},
        "execution_snapshot":{"route_fingerprint":fingerprint,"request_fingerprint":fingerprint},
        "route":{"command":"bugfix","missing":[],"blocking":[],
            "request_classification":{"intent_envelope":{"authority":"envelope","schema_valid":true,
                "envelope_present":true,"effective_effect":"local_write","failures":[]}}}
    });
    fs::write(path, evidence.to_string()).unwrap();
    json!({"project_id":digest(root.to_str().unwrap()),"state":"running","run_id":id,
        "command":"bugfix","evidence_key":digest(&relative),"evidence_name":"preflight.json",
        "resume_generation":0,"request_fingerprint":fingerprint,"route_fingerprint":fingerprint})
}

#[test]
fn recheck_only_current_run_before_both_writes() {
    // Isolate the process-wide session from other cargo tests.
    if env::var("MORU_SESSION_ID").as_deref() != Ok("local") {
        let status = std::process::Command::new(env::current_exe().unwrap())
            .arg("recheck_only_current_run_before_both_writes")
            .env("MORU_SESSION_ID", "local")
            .status()
            .unwrap();
        assert!(status.success());
        return;
    }
    let temp = env::temp_dir()
        .canonicalize()
        .unwrap()
        .join(format!("bound-scope-{}", std::process::id()));
    fs::create_dir(&temp).unwrap();
    let state = temp.join(".moru");
    let current = fixture(&temp, "local", &"a".repeat(32));
    let peer = fixture(&temp, "peer", &"b".repeat(32));
    let registry = state.join("run-registry.json");
    for name in [".state.lock.lock", ".run-registry.json.lock"] {
        fs::write(state.join(name), b"").unwrap();
    }
    let owner = state.join("hq/owner.json");
    fs::create_dir(state.join("hq")).unwrap();
    let appoint = |id: &str| {
        let row = json!({"schema":1,"kind":"leader","state":"running","sessionId":id});
        fs::write(&owner, row.to_string()).unwrap();
    };
    for change in ["cancel", "owner", "claims", "leader", "handoff", "peer"] {
        appoint("other");
        let mut rows = json!({"schema_version":1,"runs":[current,peer]});
        fs::write(&registry, rows.to_string()).unwrap();
        let result = record(&temp, &temp.join("global"), "claude", "local", || {
            let _guard = locked(&temp).unwrap();
            match change {
                "leader" => appoint("local"),
                "handoff" => appoint("new"),
                "cancel" => rows["runs"][0]["state"] = json!("cancelled"),
                "owner" => rows["runs"][0]["owner"] = json!("changed"),
                "claims" => {
                    fs::create_dir(state.join("claims")).unwrap();
                    fs::write(state.join("claims/changed"), b"{}").unwrap();
                }
                _ => rows["runs"][1]["state"] = json!("cancelled"),
            }
            fs::write(&registry, rows.to_string()).unwrap();
            Some(())
        });
        assert_eq!(result.is_some(), change == "peer");
        assert_eq!(
            state.join("claude-pretool-gate/local.edited").exists(),
            change == "peer"
        );
        assert_eq!(
            temp.join("global/claude-session-projects/local").exists(),
            change == "peer"
        );
        if change == "claims" {
            fs::rename(state.join("claims"), temp.join("saved")).unwrap();
        }
    }
    fs::remove_dir_all(&temp).unwrap();
}

#[test]
fn interrupted_index_append_recovers_after_the_marker() {
    let root = env::temp_dir()
        .canonicalize()
        .unwrap()
        .join(format!("bound-records-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let global = root.join("state");
    let index = global.join("claude-session-projects/local");
    let edited = root.join(".moru/claude-pretool-gate/local.edited");
    let prepare = || Record::activity(&root, &global, "local", &root, false).unwrap();
    let mut writes = prepare().into_iter();
    writes.next().unwrap().apply();
    assert_eq!(fs::read(edited).unwrap(), b"");
    assert!(!index.exists());
    // Force O_EXCL to lose the race after the first effect. Never replace
    // the peer's bytes. The next callback can finish an interrupted pair.
    fs::create_dir_all(index.parent().unwrap()).unwrap();
    fs::write(&index, "/동료\n").unwrap();
    writes.next().unwrap().apply();
    assert_eq!(fs::read_to_string(&index).unwrap(), "/동료\n");
    for _ in 0..2 {
        for write in prepare() {
            write.apply();
        }
    }
    assert_eq!(
        fs::read_to_string(index).unwrap(),
        format!("/동료\n{}\n", root.display())
    );
    fs::remove_dir_all(&root).unwrap();
}
