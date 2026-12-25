//! owner: MarketingCliPolicy; allowed imports: serde_json and crate::python_text::PythonText;
//! forbidden imports: filesystem, providers, subprocesses, environment, or clocks;
//! callers/tests: marketing_policy.rs, scripts/marketing-optimizer.py, marketing_policy_tests.rs, test_marketing_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_marketing_optimizer tests.test_marketing_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Value};

const OPT_FLAGS: &[&str] = &[
    "--project",
    "--name",
    "--category",
    "--pain",
    "--benefit",
    "--competitor",
    "--url",
    "--input",
];
const DEF_FLAGS: &[&str] = &[
    "--archetype",
    "--tier",
    "--lang",
    "--format",
    "--bottleneck",
    "--model",
];
const HEAD_FLAGS: &[&str] = &["--help", "--archetype"];
const KEYWORDS_EXTRA: &[&str] = &["--tier", "--lang", "--format"];
const FUNNEL_EXTRA: &[&str] = &["--input", "--demo", "--raw-visits", "--bot-share"];
const OPTIMIZE_EXTRA: &[&str] = &["--bottleneck", "--model", "--live"];

enum FlagMatch {
    Unique(&'static str),
    Ambiguous,
    None,
}

struct CliState<'a> {
    opt: [Option<&'a str>; 8],
    def: [&'a str; 6], // archetype, tier, lang, format, bottleneck, model
    demo: bool,
    live: bool,
    raw_visits: i64,
    bot_share: f64,
}

impl Default for CliState<'_> {
    fn default() -> Self {
        Self {
            opt: [None; 8],
            def: [
                "auto",
                "all",
                "all",
                "json",
                "headline_intent_mismatch",
                "openai/gpt-4o-mini",
            ],
            demo: false,
            live: false,
            raw_visits: 0,
            bot_share: 0.0,
        }
    }
}

impl CliState<'_> {
    fn to_json(
        &self,
        status: &str,
        cmd: Option<&str>,
        eff_arch: Option<&str>,
        fmode: Option<&str>,
        exit_code: i64,
        kind: Option<&str>,
        detail: Option<&str>,
    ) -> Value {
        json!({
            "status": status, "cmd": cmd, "effective_archetype": eff_arch, "funnel_mode": fmode,
            "project": self.opt[0], "name": self.opt[1], "category": self.opt[2], "pain": self.opt[3],
            "benefit": self.opt[4], "competitor": self.opt[5], "url": self.opt[6],
            "archetype": self.def[0], "tier": self.def[1], "lang": self.def[2], "format": self.def[3],
            "input": self.opt[7], "demo": self.demo, "raw_visits": self.raw_visits,
            "bot_share": self.bot_share, "bottleneck": self.def[4], "model": self.def[5],
            "live": self.live, "exit_code": exit_code, "error_kind": kind, "error_detail": detail,
        })
    }
}

pub(super) struct MarketingCliPolicy;

impl MarketingCliPolicy {
    pub(super) fn parse(payload: &Value) -> Option<Value> {
        let argv = payload
            .as_object()?
            .get("argv")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<&str>>>()?;
        if argv.is_empty() {
            return Some(cli_err("missing_command", "cmd"));
        }
        let first = argv[0];
        if first == "--" || (first.starts_with("-h") && first != "-h") {
            return None;
        }
        if first == "-h" || (first.len() >= 3 && "--help".starts_with(first)) {
            return Some(CliState::default().to_json("help", None, None, None, 0, None, None));
        }
        if let Some((head, _)) = first.split_once('=') {
            if head.len() >= 3 && "--help".starts_with(head) {
                return Some(cli_err("ignored_argument", "-h/--help"));
            }
        }
        let extra = match first {
            "discover" | "bot-score" => &[][..],
            "keywords" => KEYWORDS_EXTRA,
            "funnel" => FUNNEL_EXTRA,
            "optimize" => OPTIMIZE_EXTRA,
            _ => return Some(cli_err("invalid_command", first)),
        };
        parse_subcommand(first, extra, &argv[1..])
    }
}

fn cli_err(kind: &str, detail: &str) -> Value {
    CliState::default().to_json("error", None, None, None, 2, Some(kind), Some(detail))
}

fn match_flag(name: &str, extra: &[&'static str]) -> FlagMatch {
    if name.len() < 3 || !name.starts_with("--") {
        return FlagMatch::None;
    }
    let iter = || {
        HEAD_FLAGS
            .iter()
            .chain(&OPT_FLAGS[..7])
            .chain(extra)
            .copied()
    };
    if let Some(exact) = iter().find(|&f| f == name) {
        return FlagMatch::Unique(exact);
    }
    let mut matched = None;
    for flag in iter() {
        if flag.starts_with(name) {
            if matched.is_some() {
                return FlagMatch::Ambiguous;
            }
            matched = Some(flag);
        }
    }
    matched.map_or(FlagMatch::None, FlagMatch::Unique)
}

fn trim_ascii_num(raw: &str) -> Option<Result<&str, ()>> {
    let trimmed = raw.trim_matches(PythonText::whitespace);
    if trimmed.is_empty() {
        return Some(Err(()));
    }
    (!trimmed.contains('_') && trimmed.is_ascii()).then_some(Ok(trimmed))
}

fn parse_py_int(raw: &str) -> Option<Result<i64, ()>> {
    let Ok(trimmed) = trim_ascii_num(raw)? else {
        return Some(Err(()));
    };
    let digits = trimmed.strip_prefix(['+', '-']).unwrap_or(trimmed);
    if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return Some(Err(()));
    }
    trimmed.parse::<i64>().ok().map(Ok)
}

fn parse_py_float(raw: &str) -> Option<Result<f64, ()>> {
    let Ok(trimmed) = trim_ascii_num(raw)? else {
        return Some(Err(()));
    };
    let lower = trimmed.to_ascii_lowercase();
    if lower.contains("inf") || lower.contains("nan") {
        return None;
    }
    match trimmed.parse::<f64>() {
        Ok(val) if val.is_finite() => Some(Ok(val)),
        Ok(_) => None,
        Err(_) => Some(Err(())),
    }
}

fn apply_value<'a>(state: &mut CliState<'a>, flag: &str, val: &'a str) -> Option<Option<Value>> {
    if let Some(i) = OPT_FLAGS.iter().position(|&f| f == flag) {
        state.opt[i] = Some(val);
        return Some(None);
    }
    if let Some(i) = DEF_FLAGS.iter().position(|&f| f == flag) {
        let ok = match i {
            0 => ["auto", "saas", "mobile_app", "ecommerce", "game", "devtool"].contains(&val),
            1 => ["all", "pain_point", "workflow", "comparison", "activation"].contains(&val),
            2 => ["all", "en", "ko"].contains(&val),
            3 => ["json", "table"].contains(&val),
            _ => true,
        };
        if !ok {
            return Some(Some(cli_err("invalid_choice", flag)));
        }
        state.def[i] = val;
        return Some(None);
    }
    match flag {
        "--raw-visits" => match parse_py_int(val)? {
            Ok(v) => state.raw_visits = v,
            Err(()) => return Some(Some(cli_err("invalid_int", flag))),
        },
        "--bot-share" => match parse_py_float(val)? {
            Ok(v) => state.bot_share = v,
            Err(()) => return Some(Some(cli_err("invalid_float", flag))),
        },
        _ => {}
    }
    Some(None)
}

fn parse_subcommand(cmd: &str, extra: &[&'static str], rest: &[&str]) -> Option<Value> {
    let mut state = CliState::default();
    let (mut extras, mut after_dd, mut idx) = (Vec::new(), false, 0usize);
    while idx < rest.len() {
        let tok = rest[idx];
        idx += 1;
        if after_dd {
            extras.push(tok);
            continue;
        }
        if tok == "--" {
            after_dd = true;
            continue;
        }
        if tok == "-h" {
            return Some(CliState::default().to_json("help", None, None, None, 0, None, None));
        }
        if tok.starts_with("-h") {
            return None;
        }
        let (name, inline) = tok
            .split_once('=')
            .map_or((tok, None), |(k, v)| (k, Some(v)));
        match match_flag(name, extra) {
            FlagMatch::Ambiguous => return Some(cli_err("ambiguous_option", name)),
            FlagMatch::None => extras.push(tok),
            FlagMatch::Unique("--help") => {
                return Some(if inline.is_some() {
                    cli_err("ignored_argument", "-h/--help")
                } else {
                    CliState::default().to_json("help", None, None, None, 0, None, None)
                });
            }
            FlagMatch::Unique(flag @ ("--demo" | "--live")) => {
                if inline.is_some() {
                    return Some(cli_err("ignored_argument", flag));
                }
                if flag == "--demo" {
                    state.demo = true;
                } else {
                    state.live = true;
                }
            }
            FlagMatch::Unique(flag) => {
                let val = match inline {
                    Some(v) => v,
                    None if idx < rest.len() && PythonText::ordinary_option_value(rest[idx]) => {
                        let v = rest[idx];
                        idx += 1;
                        v
                    }
                    None => return Some(cli_err("expected_argument", flag)),
                };
                if let Some(err) = apply_value(&mut state, flag, val)? {
                    return Some(err);
                }
            }
        }
    }
    if !extras.is_empty() {
        return Some(cli_err("unrecognized_arguments", &extras.join(" ")));
    }
    let eff = if state.def[0] == "auto" && state.opt[0].is_none() {
        "saas"
    } else {
        state.def[0]
    };
    let fmode = (cmd == "funnel").then_some(if state.raw_visits > 0 && state.bot_share > 0.0 {
        "dual_lane"
    } else {
        "thompson"
    });
    Some(state.to_json("ok", Some(cmd), Some(eff), fmode, 0, None, None))
}
