//! owner: BuildRuntimePolicy; allowed imports: serde_json, std::collections::BTreeSet;
//! forbidden imports: filesystem reads/writes, network, subprocesses, environment, or clocks;
//! callers/tests: scripts/build_native_runtime.py, scripts/support/native_source_inputs.py, build_runtime_policy_tests.rs, test_build_native_runtime_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_build_native_runtime tests.test_support_native_source_inputs tests.test_build_native_runtime_policy_native.

use serde_json::{json, Map, Value};
use std::collections::BTreeSet;

const POSIX_ONLY: &str = "this migration stage supports POSIX hosts only";
const TOOLCHAIN_MISSING: &str =
    "build needs an installed Rust toolchain; no tools are installed automatically";
const CACHE_DIRS: &[&str] = &["__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"];

pub(super) struct BuildRuntimePolicy;

impl BuildRuntimePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "build-runtime-preflight-plan" => preflight_plan(payload),
            "build-runtime-source-inputs" => source_inputs_policy(payload),
            "build-runtime-receipt-project" => receipt_project(payload),
            _ => None,
        }
    }
}

fn join_posix(base: &str, child: &str) -> String {
    if base == "/" {
        format!("/{child}")
    } else {
        format!("{}/{child}", base.trim_end_matches('/'))
    }
}

fn is_sha256(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn clean_path_str<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<&'a str> {
    obj.get(key)?
        .as_str()
        .filter(|s| !s.is_empty() && !s.contains('\0'))
}

fn preflight_plan(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let os_name = obj.get("os_name")?.as_str()?;
    let has_cargo = obj.get("has_cargo")?.as_bool()?;
    let has_rustc = obj.get("has_rustc")?.as_bool()?;
    if os_name != "posix" {
        return Some(json!({"admitted": false, "error": POSIX_ONLY, "plan": Value::Null}));
    }
    if !has_cargo || !has_rustc {
        return Some(json!({"admitted": false, "error": TOOLCHAIN_MISSING, "plan": Value::Null}));
    }
    let project_root = clean_path_str(obj, "project_root")?;
    let package_dir = clean_path_str(obj, "package_dir")?;
    let state_dir = clean_path_str(obj, "state_dir")?;
    let name = clean_path_str(obj, "name")?;
    let launcher_name = clean_path_str(obj, "launcher_name")?;

    let target_dir = join_posix(state_dir, "cargo-target");
    let build_log = join_posix(state_dir, "build.log");
    let manifest_path = join_posix(package_dir, "Cargo.toml");
    let release_dir = join_posix(&target_dir, "release");
    let bin_dir = join_posix(state_dir, "bin");
    let checkout_source = join_posix(&release_dir, name);
    let launcher_source = join_posix(&release_dir, launcher_name);
    let checkout_dest = join_posix(&bin_dir, name);
    let launcher_dest = join_posix(&bin_dir, launcher_name);
    let checkout_script = join_posix(project_root, "scripts/checkout_identity.py");
    let build_json = join_posix(state_dir, "build.json");

    Some(json!({
        "admitted": true,
        "error": Value::Null,
        "plan": {
            "target_dir": &target_dir,
            "build_log": build_log,
            "cargo_argv": [
                "cargo", "build", "--release", "--locked", "--offline",
                "--manifest-path", manifest_path,
            ],
            "cargo_env_overrides": {"CARGO_TARGET_DIR": &target_dir},
            "probe_env_overrides": {
                "CARGO_TARGET_DIR": &target_dir,
                "MORU_CHECKOUT_IDENTITY_BACKEND": "rust",
                "MORU_HOOK_SOFT_FAIL": "0",
            },
            "checkout_source": &checkout_source,
            "launcher_source": &launcher_source,
            "checkout_dest": checkout_dest,
            "launcher_dest": launcher_dest,
            "checkout_probe_argv": [&checkout_source],
            "launcher_probe_argv": [&launcher_source, checkout_script, "checkout-identity"],
            "rustc_version_argv": ["rustc", "--version"],
            "build_json": build_json,
        },
    }))
}

fn source_inputs_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "filter_scripts" => {
            let entries = obj.get("entries")?.as_array()?;
            let mut source_files: BTreeSet<&str> = BTreeSet::new();
            let mut directories: BTreeSet<&str> = BTreeSet::from(["scripts"]);
            for entry in entries {
                let rec = entry.as_object()?;
                let relative = rec.get("relative")?.as_str()?;
                let is_dir = rec.get("is_dir")?.as_bool()?;
                let Some(under_scripts) = relative.strip_prefix("scripts/") else {
                    if relative == "scripts" && is_dir {
                        directories.insert("scripts");
                        continue;
                    }
                    return None;
                };
                if under_scripts
                    .split('/')
                    .any(|part| CACHE_DIRS.contains(&part))
                {
                    continue;
                }
                if is_dir {
                    directories.insert(relative);
                } else if relative.ends_with(".py")
                    || relative == "scripts/research-triage/decision_contract.json"
                {
                    source_files.insert(relative);
                }
            }
            let files_vec: Vec<&str> = source_files.into_iter().collect();
            let dirs_vec: Vec<&str> = directories.into_iter().collect();
            Some(json!({"source_files": files_vec, "directories": dirs_vec}))
        }
        "order_inputs" => {
            let has_generator = obj.get("has_generator")?.as_bool()?;
            let mut rust_files: Vec<&str> = obj
                .get("rust_files")?
                .as_array()?
                .iter()
                .map(Value::as_str)
                .collect::<Option<Vec<_>>>()?;
            rust_files.sort_unstable();
            if !has_generator {
                let mut inputs = Vec::with_capacity(2 + rust_files.len());
                inputs.push("native/checkout-identity/Cargo.toml");
                inputs.push("native/checkout-identity/Cargo.lock");
                inputs.extend(rust_files);
                return Some(json!({"schema": "legacy", "inputs": inputs}));
            }
            let extra = obj
                .get("extra_package_files")?
                .as_array()?
                .iter()
                .map(Value::as_str)
                .collect::<Option<Vec<_>>>()?;
            let scripts = obj
                .get("script_sources")?
                .as_array()?
                .iter()
                .map(Value::as_str)
                .collect::<Option<Vec<_>>>()?;
            let mut all: BTreeSet<&str> = BTreeSet::from([
                "native/checkout-identity/Cargo.toml",
                "native/checkout-identity/Cargo.lock",
                "native/checkout-identity/build.rs",
                "scripts/support/native_source_inputs.py",
            ]);
            all.extend(rust_files);
            all.extend(extra);
            all.extend(scripts);
            let ordered: Vec<&str> = all.into_iter().collect();
            Some(json!({"schema": "full", "inputs": ordered}))
        }
        _ => None,
    }
}

fn validate_artifact<'a>(value: &'a Value, label: &str) -> Result<(&'a str, u64, &'a str), String> {
    let Some(obj) = value.as_object() else {
        return Err(format!("{label} artifact must be an object"));
    };
    let Some(binary) = clean_path_str(obj, "binary") else {
        return Err(format!("{label} binary path must be non-empty"));
    };
    let Some(bytes) = obj.get("bytes").and_then(Value::as_u64) else {
        return Err(format!("{label} byte count must be a non-negative integer"));
    };
    let Some(sha256) = obj
        .get("sha256")
        .and_then(Value::as_str)
        .filter(|s| is_sha256(s))
    else {
        return Err(format!(
            "{label} sha256 must be 64 lowercase hex characters"
        ));
    };
    Ok((binary, bytes, sha256))
}

fn receipt_project(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let checkout_raw = obj.get("checkout_artifact")?;
    let launcher_raw = obj.get("launcher_artifact")?;
    let rustc_raw = obj.get("rustc")?.as_str()?;
    let sources_raw = obj.get("source_sha256")?.as_object()?;

    let (co_bin, co_bytes, co_sha) = match validate_artifact(checkout_raw, "checkout") {
        Ok(parts) => parts,
        Err(err) => return Some(json!({"valid": false, "error": err, "receipt": Value::Null})),
    };
    let (la_bin, la_bytes, la_sha) = match validate_artifact(launcher_raw, "launcher") {
        Ok(parts) => parts,
        Err(err) => return Some(json!({"valid": false, "error": err, "receipt": Value::Null})),
    };
    let rustc = rustc_raw.trim();
    if rustc.is_empty() {
        return Some(json!({
            "valid": false,
            "error": "rustc version output must not be empty",
            "receipt": Value::Null,
        }));
    }
    let mut source_sha256 = Map::new();
    for (rel, digest_val) in sources_raw {
        if rel.is_empty()
            || rel.starts_with('/')
            || rel.contains('\0')
            || rel.split('/').any(|p| p == "..")
        {
            return Some(json!({
                "valid": false,
                "error": format!("invalid source path: {rel}"),
                "receipt": Value::Null,
            }));
        }
        let Some(digest) = digest_val.as_str().filter(|s| is_sha256(s)) else {
            return Some(json!({
                "valid": false,
                "error": format!("invalid source sha256 for {rel}"),
                "receipt": Value::Null,
            }));
        };
        source_sha256.insert(rel.clone(), json!(digest));
    }

    Some(json!({
        "valid": true,
        "error": Value::Null,
        "receipt": {
            "binary": co_bin,
            "bytes": co_bytes,
            "sha256": co_sha,
            "rustc": rustc,
            "launcher": {
                "binary": la_bin,
                "bytes": la_bytes,
                "sha256": la_sha,
            },
            "source_sha256": Value::Object(source_sha256),
        },
    }))
}

#[cfg(test)]
#[path = "build_runtime_policy_tests.rs"]
mod tests;
