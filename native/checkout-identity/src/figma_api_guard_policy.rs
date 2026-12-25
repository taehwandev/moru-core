//! owner: FigmaApiGuardPolicy; allowed imports: serde_json, std::net;
//! forbidden imports: filesystem reads/writes, network sockets, subprocesses, environment, or clocks;
//! callers/tests: figma_handoff_policy.rs, figma_handoff_policy_tests.rs, test_figma_handoff_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_figma_api tests.test_figma_handoff_policy_native.

use serde_json::{json, Value};
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};

const LOCAL_HOST_SUFFIXES: &[&str] = &[".localhost", ".local", ".internal"];

pub(super) struct FigmaApiGuardPolicy;

impl FigmaApiGuardPolicy {
    pub(super) fn url_guard(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let mode = obj.get("mode")?.as_str()?;
        let url = obj.get("url")?.as_str()?;
        match mode {
            "api_origin" => {
                let err = "Figma API URL must use the trusted HTTPS origin.";
                let Some((scheme, has_user, host, port)) = parse_https_authority(url) else {
                    return url_deny(None, None, err);
                };
                if scheme != "https" || has_user || host != "api.figma.com" || port != 443 {
                    return url_deny(Some(&host), Some(port), err);
                }
                Some(json!({
                    "allowed": true, "needs_dns_check": false, "hostname": host, "port": port, "error": Value::Null,
                }))
            }
            "public_asset" => {
                let Some((scheme, has_user, host, port)) = parse_https_authority(url) else {
                    return url_deny(None, None, "Figma asset URL must be public HTTPS.");
                };
                if scheme != "https" || has_user {
                    return url_deny(
                        Some(&host),
                        Some(port),
                        "Figma asset URL must be public HTTPS.",
                    );
                }
                if host == "localhost" || LOCAL_HOST_SUFFIXES.iter().any(|s| host.ends_with(s)) {
                    return url_deny(
                        Some(&host),
                        Some(port),
                        "Figma asset URL must not target a local host.",
                    );
                }
                if let Ok(ip) = host.parse::<IpAddr>() {
                    let global = match ip {
                        IpAddr::V4(v4) => is_global_v4(v4),
                        IpAddr::V6(v6) => is_global_v6(v6),
                    };
                    if !global {
                        return url_deny(
                            Some(&host),
                            Some(port),
                            "Figma asset URL must not target a private address.",
                        );
                    }
                    return Some(json!({
                        "allowed": true, "needs_dns_check": false, "hostname": host, "port": port, "error": Value::Null,
                    }));
                }
                Some(json!({
                    "allowed": true, "needs_dns_check": true, "hostname": host, "port": port, "error": Value::Null,
                }))
            }
            _ => None,
        }
    }

    pub(super) fn download_guard(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let raw_fmt = obj.get("expected_format")?.as_str()?.to_ascii_lowercase();
        let max_bytes = obj.get("max_download_bytes")?.as_i64().filter(|&n| n > 0)?;
        let fmt = if raw_fmt == "jpeg" {
            "jpg"
        } else {
            raw_fmt.as_str()
        };
        let fail = |fmt_val: Option<&str>, msg: &str| {
            Some(json!({"valid": false, "normalized_format": fmt_val, "error": msg}))
        };
        if !matches!(fmt, "png" | "jpg" | "svg" | "pdf") {
            return fail(None, "Unsupported rendered asset format.");
        }
        let raw_len = match obj.get("content_length") {
            None | Some(Value::Null) => None,
            Some(v) => Some(v.as_str()?),
        };
        if let Some(raw_len) = raw_len {
            let Ok(len) = raw_len.trim().parse::<i64>() else {
                return fail(Some(fmt), "Figma asset returned an invalid Content-Length.");
            };
            if len < 0 || len > max_bytes {
                return fail(Some(fmt), "Figma asset exceeded the configured size limit.");
            }
        }
        let raw_ct = match obj.get("content_type") {
            None | Some(Value::Null) => None,
            Some(v) => Some(v.as_str()?),
        };
        if let Some(raw_ct) = raw_ct.filter(|s| !s.is_empty()) {
            let media = raw_ct
                .split(';')
                .next()
                .unwrap_or("")
                .trim()
                .to_ascii_lowercase();
            let allowed = match fmt {
                "png" => matches!(media.as_str(), "image/png" | "application/octet-stream"),
                "jpg" => matches!(media.as_str(), "image/jpeg" | "application/octet-stream"),
                "svg" => matches!(
                    media.as_str(),
                    "image/svg+xml" | "text/xml" | "application/xml" | "application/octet-stream"
                ),
                "pdf" => matches!(
                    media.as_str(),
                    "application/pdf" | "application/octet-stream"
                ),
                _ => false,
            };
            if !allowed {
                return fail(
                    Some(fmt),
                    "Figma asset returned an unexpected content type.",
                );
            }
        }
        Some(json!({"valid": true, "normalized_format": fmt, "error": Value::Null}))
    }
}

fn is_global_v4(ip: Ipv4Addr) -> bool {
    let [a, b, c, _] = ip.octets();
    !(a == 0
        || a == 10
        || (a == 100 && (64..=127).contains(&b))
        || a == 127
        || (a == 169 && b == 254)
        || (a == 172 && (16..=31).contains(&b))
        || (a == 192 && b == 0 && (c == 0 || c == 2))
        || (a == 192 && b == 168)
        || (a == 198 && (b == 18 || b == 19 || (b == 51 && c == 100)))
        || (a == 203 && b == 0 && c == 113)
        || a >= 224)
}

fn is_global_v6(ip: Ipv6Addr) -> bool {
    let s = ip.segments();
    if s[0..6] == [0, 0, 0, 0, 0, 0xffff] {
        return is_global_v4(Ipv4Addr::new(
            (s[6] >> 8) as u8,
            s[6] as u8,
            (s[7] >> 8) as u8,
            s[7] as u8,
        ));
    }
    !(ip.is_unspecified()
        || ip.is_loopback()
        || (s[0] & 0xfe00) == 0xfc00
        || (s[0] & 0xffc0) == 0xfe80
        || (s[0] & 0xff00) == 0xff00
        || (s[0] == 0x2001 && s[1] == 0x0db8)
        || (s[0] == 0x0100 && s[1..4] == [0, 0, 0]))
}

fn parse_https_authority(url: &str) -> Option<(String, bool, String, u16)> {
    if url.chars().any(|c| c.is_control() || c.is_whitespace()) {
        return None;
    }
    let (scheme_raw, rest) = url.split_once("://")?;
    let scheme = scheme_raw.to_ascii_lowercase();
    let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
    let (userinfo, hostport) = match authority.rsplit_once('@') {
        Some((u, h)) => (Some(u), h),
        None => (None, authority),
    };
    let (host_raw, port_raw) = if let Some(after_open) = hostport.strip_prefix('[') {
        let (inside, tail) = after_open.split_once(']')?;
        let port = match tail {
            "" => None,
            t if t.starts_with(':') => Some(&t[1..]),
            _ => return None,
        };
        (inside, port)
    } else if let Some((h, p)) = hostport.rsplit_once(':') {
        if h.contains(':') {
            return None;
        }
        (h, Some(p))
    } else {
        (hostport, None)
    };
    let host = host_raw
        .to_ascii_lowercase()
        .trim_end_matches('.')
        .to_owned();
    if host.is_empty() {
        return None;
    }
    let port = match port_raw {
        None | Some("") => 443,
        Some(p) => p.parse::<u16>().ok().filter(|&n| n > 0)?,
    };
    Some((scheme, userinfo.is_some(), host, port))
}

fn url_deny(host: Option<&str>, port: Option<u16>, error: &str) -> Option<Value> {
    Some(json!({
        "allowed": false, "needs_dns_check": false, "hostname": host, "port": port, "error": error,
    }))
}
