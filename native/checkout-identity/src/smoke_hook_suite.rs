//! owner: ordered E2E hook smoke steps against the caller's scratch repository.
//! allowed imports: source and encoding guards, local file checks, fixed subprocesses.
//! forbidden imports: mutation of a real project, workflow authority, network clients.
//! callers/tests: run_smoke_checks and process parity fixtures.
//! verification: exact order, positive and negative assertions, and scratch admission.
#[cfg(unix)]
use crate::smoke_workspace::SmokeWorkspace;
use crate::{
    callback_state::LocalState, pretool_guard::CallbackGuard, python_encoding::PythonEncoding,
};
use serde_json::Value;
use std::{
    env,
    ffi::{OsStr, OsString},
    fs,
    io::{self, Write},
    path::{Path, PathBuf},
    process::{Command, ExitStatus},
};

const GATE_FIXTURE: &str = include_str!("../smoke-gate-records.json");
const USAGE: &str = "usage: moru-hook smoke-checks";

pub(crate) struct SmokeHookSuite {
    root: PathBuf,
    project: PathBuf,
    python: OsString,
}

impl SmokeHookSuite {
    pub(crate) fn alias(launcher: &OsString, args: &[OsString]) -> i32 {
        match &args[1..] {
            [flag] if flag == "-h" || flag == "--help" => {
                println!("{USAGE}");
                return 0;
            }
            [] => {}
            _ => {
                eprintln!("{USAGE}");
                return 2;
            }
        }
        #[cfg(unix)]
        if let Some(python) = Self::path_python() {
            let code = Self::cli(launcher, python.as_os_str());
            if code != 125 {
                return code;
            }
        }
        crate::exec_python(launcher, args)
    }

    #[cfg(unix)]
    fn path_python() -> Option<PathBuf> {
        use std::{ffi::CString, os::unix::ffi::OsStrExt};
        for directory in env::split_paths(&env::var_os("PATH")?) {
            let path = if directory.is_absolute() {
                directory.join("python3")
            } else {
                env::current_dir().ok()?.join(directory).join("python3")
            };
            let name = CString::new(path.as_os_str().as_bytes()).ok()?;
            if path.is_file() && unsafe { libc::access(name.as_ptr(), libc::X_OK) } == 0 {
                return Some(path);
            }
        }
        None
    }

    pub(crate) fn run(launcher: &OsStr, args: &[OsString]) -> i32 {
        if args.len() == 1 && args[0] == "--unittest-report" {
            return smoke_unittest_report::run(launcher);
        }
        #[cfg(unix)]
        if let [python] = args {
            return Self::cli(launcher, python);
        }
        let Some((suite, records)) = Self::admit(launcher, args) else {
            return 125;
        };
        Self::status(suite.checks(&records))
    }

    fn status(result: Result<(), String>) -> i32 {
        match result {
            Ok(()) => 0,
            Err(error) => {
                println!("\n❌ Smoke check failed: {error}");
                1
            }
        }
    }

    #[cfg(unix)]
    fn cli(launcher: &OsStr, python: &OsStr) -> i32 {
        let temp = env::temp_dir();
        let temp = if temp.is_absolute() {
            temp
        } else {
            let Ok(path) = fs::canonicalize(temp) else {
                return 125;
            };
            path
        };
        let Some(root) = Self::source(launcher, python) else {
            return 125;
        };
        if !temp.is_absolute()
            || temp.to_str().is_none()
            || env::vars_os().any(|(key, _)| {
                let key = key.to_string_lossy();
                key.starts_with("GIT_")
                    && !matches!(
                        key.as_ref(),
                        "GIT_CONFIG_GLOBAL"
                            | "GIT_CONFIG_NOSYSTEM"
                            | "GIT_OPTIONAL_LOCKS"
                            | "GIT_TERMINAL_PROMPT"
                    )
            })
        {
            return 125;
        }
        let Some(records) = Self::records() else {
            return 125;
        };
        println!("==================================================");
        println!("Starting E2E Hook Smoke Checks");
        println!("==================================================");
        let result = SmokeWorkspace::allocate(&temp).and_then(|workspace| {
            workspace.prepare(&root)?;
            let suite = Self {
                root,
                project: workspace.path().to_owned(),
                python: python.to_owned(),
            };
            suite.checks(&records).map_err(io::Error::other)
        });
        if result.is_ok() {
            println!("\n==================================================");
            println!("✅ All E2E smoke checks passed successfully!");
            println!("==================================================");
        }
        Self::status(result.map_err(|error| error.to_string()))
    }

    fn source(launcher: &OsStr, python: &OsStr) -> Option<PathBuf> {
        let root = CallbackGuard::root(launcher, "run_smoke_checks.py")?;
        root.to_str()?;
        python.to_str()?;
        let fixture = root.join("native/checkout-identity/smoke-gate-records.json");
        if LocalState::read(&fixture, GATE_FIXTURE.len() as u64)? != GATE_FIXTURE {
            return None;
        }
        (PythonEncoding::utf8() && Path::new(python).is_absolute() && Path::new(python).is_file())
            .then_some(root)
    }

    fn admit(launcher: &OsStr, args: &[OsString]) -> Option<(Self, Vec<String>)> {
        let [python, project] = args else { return None };
        let project = PathBuf::from(project);
        let physical = project.canonicalize().ok()?;
        let scratch = env::temp_dir().canonicalize().ok()?;
        let root = Self::source(launcher, python)?;
        project.to_str()?;
        if !project.is_absolute()
            || physical.parent()? != scratch
            || physical == root
            || !fs::symlink_metadata(project.join(".git")).ok()?.is_dir()
            || !LocalState::absent_dir(&project.join(".moru"))?
            || LocalState::read(&project.join("README.md"), 13)? != "Dummy project"
            || !fs::symlink_metadata(project.join(".vibeguard.json"))
                .ok()?
                .is_file()
        {
            return None;
        }
        let gates = Self::records()?;
        Some((
            Self {
                root,
                project,
                python: python.clone(),
            },
            gates,
        ))
    }

    fn records() -> Option<Vec<String>> {
        let records: Value = serde_json::from_str(GATE_FIXTURE).ok()?;
        let gates = records
            .as_array()?
            .iter()
            .map(|item| Some(item.get("gate")?.as_str()?.to_owned()))
            .collect::<Option<Vec<_>>>()?;
        (!gates.is_empty()).then_some(gates)
    }

    fn checks(&self, gates: &[String]) -> Result<(), String> {
        println!("\n--- Test 1: Start hook (triage command) ---");
        let (status, stdout, stderr) = self.hook(
            "start",
            &[
                "--command",
                "triage",
                "--request",
                "재검증해줘 이제 코덱스가 마무리했네",
            ],
        )?;
        if !status.success() {
            return Err(format!(
                "Start hook failed:\nSTDOUT: {stdout}\nSTDERR: {stderr}"
            ));
        }
        println!("SUCCESS: Start hook completed successfully.");
        let state = self.project.join(".moru");
        let legacy = state.join("preflight.json");
        let evidence = if legacy.is_file() {
            legacy
        } else {
            fs::read_dir(state.join("runs"))
                .into_iter()
                .flatten()
                .flatten()
                .map(|entry| entry.path().join("preflight.json"))
                .filter(|path| path.is_file())
                .min()
                .ok_or("preflight.json was not created!")?
        };
        let evidence = evidence.to_str().ok_or("invalid preflight path")?;
        println!("SUCCESS: preflight.json exists.");

        self.check_alignment_rejection(evidence)?;

        println!("\n--- Test 3: Gate validation success ---");
        if !fs::symlink_metadata(&state).is_ok_and(|metadata| metadata.is_dir()) {
            return Err("scratch project state directory is unavailable".into());
        }
        let batch = state.join("smoke-gates.json");
        fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&batch)
            .and_then(|mut file| file.write_all(GATE_FIXTURE.as_bytes()))
            .map_err(|error| error.to_string())?;
        let (status, stdout, stderr) = self.hook(
            "gate-batch",
            &[
                "--evidence",
                evidence,
                "--gate-json",
                &batch.to_string_lossy(),
            ],
        )?;
        if !status.success() {
            return Err(format!(
                "Failed to record the gate batch:\nSTDOUT: {stdout}\nSTDERR: {stderr}"
            ));
        }
        for gate in gates {
            if !stdout.contains(gate) && !stdout.contains("truncated") {
                return Err(format!(
                    "Gate {gate} is missing from the batch result:\n{stdout}"
                ));
            }
        }
        println!("SUCCESS: All gates populated with valid evidence.");

        println!("\n--- Test 4: Finish hook check ---");
        let (status, stdout, stderr) = self.hook(
            "finish",
            &[
                "--evidence",
                evidence,
                "--allow-vibeguard-review",
                "E2E testing in temporary directory",
            ],
        )?;
        if !status.success() {
            return Err(format!(
                "Finish hook failed:\nSTDOUT: {stdout}\nSTDERR: {stderr}"
            ));
        }
        println!("SUCCESS: Finish hook approved completed triage workflow.");

        self.check_query()
    }

    fn check_query(&self) -> Result<(), String> {
        println!("\n--- Test 5: Workflow search query check ---");
        // Keep both index creation and search inside fresh scratch space.
        let unavailable = "Smoke query fixture is unavailable.";
        let rules = self.project.join("smoke-docs");
        let source = self.root.join("workflows/skills/request-triage/SKILL.md");
        let document = LocalState::read(&source, 128 * 1024).ok_or(unavailable)?;
        fs::create_dir(&rules).map_err(|_| unavailable)?;
        fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(rules.join("triage.md"))
            .and_then(|mut file| file.write_all(document.as_bytes()))
            .map_err(|_| unavailable)?;
        let root = rules.to_str().ok_or(unavailable)?;
        let (status, stdout, stderr) = self.command(
            "workflow.py",
            &["query", "triage", "--rules", root, "--format", "json"],
        )?;
        if !status.success() {
            return Err(format!("Workflow query failed: {stderr}"));
        }
        let reply = serde_json::from_str::<Value>(&stdout).unwrap_or_default();
        if reply["query"] != "triage"
            || !reply["results"]
                .as_array()
                .is_some_and(|rows| rows.iter().any(|row| row["path"] == "triage.md"))
        {
            return Err("Expected search results not found!".into());
        }
        println!("SUCCESS: Search query returned results correctly.");
        Ok(())
    }

    fn check_alignment_rejection(&self, evidence: &str) -> Result<(), String> {
        println!("\n--- Test 2: Gate validation failures (checking constraints) ---");
        let (status, stdout, _) = self.hook(
            "gate",
            &[
                "--evidence",
                evidence,
                "--gate-name",
                "alignment brief",
                "--status",
                "SUCCESS",
                "--gate-evidence",
                "invalid brief without shared understanding phrase",
            ],
        )?;
        if status.success() {
            return Err(
                "Gate should have failed validation due to missing required phrases!".into(),
            );
        }
        // The child already ran. Even code 125 is a failed check, never a suite decline.
        if status.code() != Some(1) || !alignment_rejection(&stdout) {
            return Err(
                "Expected gate exit 1 and the missing alignment brief fields on stdout.".into(),
            );
        }
        println!("SUCCESS: Gate validation correctly rejected weak alignment brief.");
        Ok(())
    }

    fn hook(&self, action: &str, extra: &[&str]) -> Result<(ExitStatus, String, String), String> {
        let project = self.project.to_string_lossy();
        let root = self.root.to_string_lossy();
        let mut args = vec![action, "--project", &project, "--rules", &root];
        args.extend_from_slice(extra);
        self.command("agent-hook.py", &args)
    }

    fn command(&self, script: &str, args: &[&str]) -> Result<(ExitStatus, String, String), String> {
        let script = self.root.join("scripts").join(script);
        println!(
            "Running command: {} {} {}",
            self.python.to_string_lossy(),
            script.display(),
            args.join(" ")
        );
        let output = Command::new(&self.python)
            .arg(script)
            .args(args)
            .current_dir(&self.root)
            .output()
            .map_err(|error| error.to_string())?;
        let decode = |bytes| {
            String::from_utf8(bytes)
                .map(|text| text.replace("\r\n", "\n").replace('\r', "\n"))
                .map_err(|error| error.to_string())
        };
        Ok((
            output.status,
            decode(output.stdout)?,
            decode(output.stderr)?,
        ))
    }
}

fn alignment_rejection(stdout: &str) -> bool {
    let mut lines = stdout.lines();
    let (Some("FAIL gate"), Some(detail)) = (lines.next(), lines.next()) else {
        return false;
    };
    detail.starts_with(concat!(
        "- gate evidence ledger update failed: alignment brief evidence must state shared understanding, ",
        "possible differences, ",
    )) && detail.ends_with(concat!(
        ". Missing: possible differences; unsupported assumptions/unknowns or minimal blocker questions; ",
        "user-visible checkpoint",
    ))
        && !lines.any(|line| line.starts_with("SUCCESS ") || line.starts_with("FAIL "))
}

#[path = "smoke_unittest_report.rs"]
mod smoke_unittest_report;
