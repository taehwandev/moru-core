//! owner: DeviceMcpSpecPolicy; allowed imports: serde_json;
//! forbidden imports: filesystem, process, environment, clocks, network or state writers;
//! callers/tests: device_mcp_policy.rs, scripts/device_mcp.py, device_mcp_policy_tests.rs, test_device_mcp_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_device_mcp tests.test_device_mcp_policy_native.

use serde_json::{json, Map, Value};

pub(super) struct DeviceMcpSpecPolicy;

impl DeviceMcpSpecPolicy {
    pub(super) fn validate_spec(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let runtime = obj.get("runtime")?.as_str()?;
        let checkout_is_absolute = obj.get("checkout_is_absolute")?.as_bool()?;
        let entrypoint_within_checkout = obj.get("entrypoint_within_checkout")?.as_bool()?;
        let spec = obj.get("spec")?.as_object()?;

        let fail = |msg: &str| {
            Some(json!({
                "valid": false, "error": msg, "name": Value::Null, "env": {}, "modules": [],
            }))
        };
        if !matches!(runtime, "codex" | "claude") {
            return fail("unsupported runtime");
        }
        if spec.get("schema_version").and_then(Value::as_i64) != Some(1) {
            return fail("unsupported device MCP registry schema");
        }
        let Some(name) = spec.get("name").and_then(Value::as_str) else {
            return None;
        };
        if !valid_mcp_name(name) {
            return fail("invalid MCP name");
        }
        if !checkout_is_absolute {
            return fail("checkout must be an absolute operator-selected path");
        }
        if !entrypoint_within_checkout {
            return fail("entrypoint escapes checkout");
        }

        let mut env_out = Map::new();
        match spec.get("env") {
            None => {}
            Some(Value::Object(map)) => {
                for (k, v) in map {
                    let Some(val) = v.as_str() else {
                        return fail("env must contain string values");
                    };
                    env_out.insert(k.clone(), Value::String(val.to_string()));
                }
                if env_out.keys().any(|k| contains_secret_word(k)) {
                    return fail("device MCP registry must not contain credentials");
                }
            }
            _ => return fail("env must contain string values"),
        }

        let modules = match spec.get("health_imports") {
            None => vec!["mcp".to_string()],
            Some(Value::Array(items)) if !items.is_empty() => {
                let mut out = Vec::with_capacity(items.len());
                for item in items {
                    let Some(m) = item.as_str() else {
                        return fail("health_imports must name Python modules");
                    };
                    if !m.is_ascii() {
                        return None;
                    }
                    if !valid_ascii_module(m) {
                        return fail("health_imports must name Python modules");
                    }
                    out.push(m.to_string());
                }
                out
            }
            _ => return fail("health_imports must name Python modules"),
        };

        Some(json!({
            "valid": true,
            "error": Value::Null,
            "name": name,
            "env": Value::Object(env_out),
            "modules": modules,
        }))
    }

    pub(super) fn install_plan(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("mode")?.as_str()? {
            "clone" => {
                let url = obj.get("repository")?.as_str()?;
                let revision = obj.get("revision")?.as_str()?;
                let checkout = obj.get("checkout")?.as_str()?;
                if !valid_https_repo_url(url) {
                    return Some(json!({
                        "valid": false,
                        "error": "fresh installation requires an operator-approved HTTPS repository",
                        "commands": [],
                    }));
                }
                if !valid_full_sha1(revision) {
                    return Some(json!({
                        "valid": false,
                        "error": "fresh installation requires a full pinned commit",
                        "commands": [],
                    }));
                }
                Some(json!({
                    "valid": true,
                    "error": Value::Null,
                    "commands": [
                        ["git", "clone", "--no-checkout", url, checkout],
                        ["git", "-C", checkout, "checkout", "--detach", revision],
                    ],
                }))
            }
            "sync" => {
                let python_version = obj.get("python_version")?.as_str()?;
                let python_exists = obj.get("python_exists")?.as_bool()?;
                let mut cmd = vec![
                    "uv",
                    "sync",
                    "--frozen",
                    "--no-dev",
                    "--python",
                    python_version,
                ];
                if python_exists {
                    cmd.push("--reinstall");
                }
                Some(json!({"command": cmd}))
            }
            "register" => {
                let runtime = obj.get("runtime")?.as_str()?;
                let name = obj.get("name")?.as_str()?;
                let python = obj.get("python")?.as_str()?;
                let entrypoint = obj.get("entrypoint")?.as_str()?;
                let env_map = obj.get("env")?.as_object()?;
                let mut cmd: Vec<String> = match runtime {
                    "codex" => vec!["codex".into(), "mcp".into(), "add".into(), name.into()],
                    "claude" => vec![
                        "claude".into(),
                        "mcp".into(),
                        "add".into(),
                        "--scope".into(),
                        "user".into(),
                        "--transport".into(),
                        "stdio".into(),
                        name.into(),
                    ],
                    _ => return None,
                };
                for (key, value) in env_map {
                    let val = value.as_str()?;
                    cmd.push("--env".into());
                    cmd.push(format!("{key}={val}"));
                }
                cmd.extend(["--".into(), python.into(), "-B".into(), entrypoint.into()]);
                Some(json!({"command": cmd}))
            }
            _ => None,
        }
    }
}

fn valid_mcp_name(name: &str) -> bool {
    let mut bytes = name.bytes();
    bytes.next().is_some_and(|b| b.is_ascii_lowercase())
        && bytes.all(|b| matches!(b, b'a'..=b'z' | b'0'..=b'9' | b'_' | b'-'))
}

fn contains_secret_word(key: &str) -> bool {
    let upper = key.to_ascii_uppercase();
    upper.contains("KEY")
        || upper.contains("TOKEN")
        || upper.contains("SECRET")
        || upper.contains("PASSWORD")
}

fn valid_ascii_module(module: &str) -> bool {
    !module.is_empty()
        && module.split('.').all(|part| {
            let mut bytes = part.bytes();
            bytes
                .next()
                .is_some_and(|b| b.is_ascii_alphabetic() || b == b'_')
                && bytes.all(|b| b.is_ascii_alphanumeric() || b == b'_')
        })
}

fn valid_https_repo_url(url: &str) -> bool {
    if !url.is_ascii() || url.contains('?') || url.contains('#') {
        return false;
    }
    let Some(rest) = url
        .get(..8)
        .filter(|prefix| prefix.eq_ignore_ascii_case("https://"))
        .map(|_| &url[8..])
    else {
        return false;
    };
    let netloc = rest.split('/').next().unwrap_or("");
    !netloc.is_empty() && !netloc.contains('@')
}

fn valid_full_sha1(rev: &str) -> bool {
    rev.len() == 40 && rev.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}
