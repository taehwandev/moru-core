#!/usr/bin/env python3
"""Universal PLG/CRO Marketing, Dual-Lane Bot/Human Funnel, and OpenRouter Optimizer."""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from support.marketing_bot_lane import (  # noqa: E402
    _grouped_rate,
    _rounded_count_matches,
    _traffic_report,
    evaluate_bot_appreciation,
    split_dual_lane_traffic as _split_dual_lane,
)
from support.marketing_catalog import (  # noqa: E402
    ARCHETYPES,
    DEFAULT_FORBIDDEN_JARGON,
    _campaign_links,
    _ledger_tokens,
    _numeric_runs,
    _run_tokens,
    _runs_fit,
    build_demo_funnel_variants,
    build_utm_url,
    keyword_template_indices,
    resolve_profile,
)
from support.native_probe_transport import NativeProbe  # noqa: E402
from support.provider_http import open_provider_request  # noqa: E402

_NEGATIVE_NUM_RE = re.compile(r"^-(?:\d+(?:\.\d+)?|\.\d+)\n?\Z")
_CLI_COMMON = ("--help", "--project", "--name", "--category", "--pain", "--benefit", "--competitor", "--url", "--archetype")
_CLI_FLAGS: Dict[str, Tuple[str, ...]] = {
    "discover": _CLI_COMMON, "bot-score": _CLI_COMMON,
    "keywords": (*_CLI_COMMON, "--tier", "--lang", "--format"),
    "funnel": (*_CLI_COMMON, "--input", "--demo", "--raw-visits", "--bot-share"),
    "optimize": (*_CLI_COMMON, "--bottleneck", "--model", "--live"),
}
_CLI_CHOICES: Dict[str, Tuple[str, ...]] = {
    "--archetype": ("auto", "saas", "mobile_app", "ecommerce", "game", "devtool"),
    "--tier": ("all", "pain_point", "workflow", "comparison", "activation"),
    "--lang": ("all", "en", "ko"),
    "--format": ("json", "table"),
}
_BOTTLENECK_CODES = frozenset({
    "headline_intent_mismatch", "cta_activation_friction", "onboarding_signup_drop", "healthy_funnel",
})


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_marketing_policy(operation: str, payload: Dict[str, Any], fallback: Dict[str, Any]) -> Dict[str, Any]:
    if not NativeProbe.available():
        return fallback
    try:
        json.dumps(payload, allow_nan=False)
    except (TypeError, ValueError):
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _match_cli_flag(name: str, flags: Tuple[str, ...]) -> Tuple[str, Optional[str]]:
    if len(name) < 3 or not name.startswith("--"):
        return "none", None
    if name in flags:
        return "unique", name
    matches = [flag for flag in flags if flag.startswith(name)]
    return ("unique", matches[0]) if len(matches) == 1 else (("ambiguous", None) if matches else ("none", None))


def _cli_base(status: str, *, exit_code: int = 0, error_kind: Optional[str] = None,
              error_detail: Optional[str] = None, **overrides: Any) -> Dict[str, Any]:
    base: Dict[str, Any] = {
        "status": status, "cmd": None, "effective_archetype": None, "funnel_mode": None,
        "project": None, "name": None, "category": None, "pain": None, "benefit": None,
        "competitor": None, "url": None, "archetype": "auto", "tier": "all", "lang": "all",
        "format": "json", "input": None, "demo": False, "raw_visits": 0, "bot_share": 0.0,
        "bottleneck": "headline_intent_mismatch", "model": "openai/gpt-4o-mini", "live": False,
        "exit_code": exit_code, "error_kind": error_kind, "error_detail": error_detail,
    }
    base.update(overrides)
    return base


def _parse_cli_args_python(argv: Sequence[str]) -> Optional[Dict[str, Any]]:
    err = lambda kind, detail: _cli_base("error", exit_code=2, error_kind=kind, error_detail=detail)
    if not argv:
        return err("missing_command", "cmd")
    first = argv[0]
    if first == "--" or (first.startswith("-h") and first != "-h"):
        return None
    if first == "-h" or (len(first) >= 3 and "--help".startswith(first)):
        return _cli_base("help")
    head, sep, _ = first.partition("=")
    if sep and len(head) >= 3 and "--help".startswith(head):
        return err("ignored_argument", "-h/--help")
    flags = _CLI_FLAGS.get(first)
    if flags is None:
        return err("invalid_command", first)
    st: Dict[str, Any] = {
        "project": None, "name": None, "category": None, "pain": None, "benefit": None, "competitor": None,
        "url": None, "archetype": "auto", "tier": "all", "lang": "all", "format": "json", "input": None,
        "demo": False, "raw_visits": 0, "bot_share": 0.0, "bottleneck": "headline_intent_mismatch",
        "model": "openai/gpt-4o-mini", "live": False,
    }
    extras: List[str] = []
    after_dd, idx = False, 1
    while idx < len(argv):
        tok, idx = argv[idx], idx + 1
        if after_dd:
            extras.append(tok)
            continue
        if tok == "--":
            after_dd = True
            continue
        if tok == "-h":
            return _cli_base("help")
        if tok.startswith("-h"):
            return None
        name, has_eq, inline = tok.partition("=")
        kind, matched = _match_cli_flag(name, flags)
        if kind == "ambiguous":
            return err("ambiguous_option", name)
        if kind == "none":
            extras.append(tok)
            continue
        if matched == "--help":
            return err("ignored_argument", "-h/--help") if has_eq else _cli_base("help")
        if matched in ("--demo", "--live"):
            if has_eq:
                return err("ignored_argument", matched)
            st[matched[2:]] = True
            continue
        if has_eq:
            val = inline
        elif idx < len(argv) and (not argv[idx].startswith("-") or argv[idx] == "-" or bool(_NEGATIVE_NUM_RE.match(argv[idx]))):
            val, idx = argv[idx], idx + 1
        else:
            return err("expected_argument", matched)
        if matched in _CLI_CHOICES:
            if val not in _CLI_CHOICES[matched]:
                return err("invalid_choice", matched)
            st[matched[2:]] = val
        elif matched == "--raw-visits":
            trimmed = val.strip()
            if not trimmed:
                return err("invalid_int", matched)
            if "_" in trimmed or not trimmed.isascii():
                return None
            digits = trimmed[1:] if trimmed[0] in "+-" else trimmed
            if not digits.isdigit():
                return err("invalid_int", matched)
            parsed_int = int(trimmed)
            if not -(1 << 63) <= parsed_int < (1 << 63):
                return None
            st["raw_visits"] = parsed_int
        elif matched == "--bot-share":
            trimmed = val.strip()
            if not trimmed:
                return err("invalid_float", matched)
            if "_" in trimmed or not trimmed.isascii() or "inf" in trimmed.lower() or "nan" in trimmed.lower():
                return None
            try:
                parsed_f = float(trimmed)
            except ValueError:
                return err("invalid_float", matched)
            if not math.isfinite(parsed_f):
                return None
            st["bot_share"] = parsed_f
        else:
            st[matched[2:].replace("-", "_")] = val
    if extras:
        return err("unrecognized_arguments", " ".join(extras))
    eff_arch = "saas" if (st["archetype"] == "auto" and not st["project"]) else st["archetype"]
    fmode = ("dual_lane" if st["raw_visits"] > 0 and st["bot_share"] > 0.0 else "thompson") if first == "funnel" else None
    return _cli_base("ok", cmd=first, effective_archetype=eff_arch, funnel_mode=fmode, **st)


def _parse_cli_args(argv: Sequence[str]) -> Optional[Dict[str, Any]]:
    fallback = _parse_cli_args_python(argv)
    return None if fallback is None else _exact_marketing_policy("marketing-cli-parse", {"argv": list(argv)}, fallback)


def _evaluate_diagnosis_policy_python(mode: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    if mode == "archetype_thresholds":
        arch = payload["archetype"]
        resolved = arch if arch in ARCHETYPES else "saas"
        spec = ARCHETYPES[resolved]
        return {"resolved_archetype": resolved, "label": spec["label"], "schema_type": spec["schema_type"],
                "thresholds": dict(spec["thresholds"])}
    if mode == "diagnose":
        counts = [max(1, int(payload["counts"][0])), *[int(v) for v in payload["counts"][1:]]]
        floors = [float(v) for v in payload["thresholds"]]
        stage = next((i for i, fl in enumerate(floors) if counts[i + 1] / max(1, counts[i]) < fl), 3)
        code, advice = _stage_diagnosis(counts, floors, stage)
        return {"stage": stage, "bottleneck_code": code, "optimization_action": advice}
    raise ValueError(f"unsupported diagnosis mode: {mode}")


def _evaluate_diagnosis_policy(mode: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    return _exact_marketing_policy("marketing-diagnosis-policy", {"mode": mode, **payload},
                                   _evaluate_diagnosis_policy_python(mode, payload))


def _evaluate_allocation_policy_python(mode: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    if mode == "explore_check":
        pairs = payload["pairs"]
        draws = int(payload["draws"])
        explore = len(pairs) > 1 and any(int(t) < 100 for t, _ in pairs)
        floor = min(float(payload["min_explore_floor"]), 1.0 / len(pairs)) if explore else 0.0
        beta = [[1 + min(max(1, int(t)), max(0, int(h))), 1 + (max(1, int(t)) - min(max(1, int(t)), max(0, int(h))))]
                for t, h in pairs]
        return {"explore": explore, "draws": draws, "effective_floor": floor, "beta": beta}
    if mode == "normalize_shares":
        wins, draws, explore = [int(w) for w in payload["wins"]], int(payload["draws"]), bool(payload["explore"])
        floor = min(float(payload["min_explore_floor"]), 1.0 / len(wins)) if explore else 0.0
        if explore:
            adj = [max(floor, w / float(draws)) for w in wins]
            total = sum(adj)
            shares = [round(s / total, 4) for s in adj]
        else:
            shares = [round(w / float(draws), 4) for w in wins]
        return {"shares": shares, "effective_floor": floor, "sum_shares": round(sum(shares), 4)}
    if mode == "validate_constraints":
        variants = payload["variants"]
        min_floor = payload.get("min_explore_floor")
        violations: List[str] = []
        if not variants:
            return {"valid": False, "violations": ["empty_variants"], "share_sum": 0.0}
        eff = min(float(min_floor), 1.0 / len(variants)) if min_floor is not None else None
        share_sum = 0.0
        for idx, row in enumerate(variants):
            share = float(row["thompson_traffic_share"])
            if not (0.0 <= share <= 1.0):
                violations.append(f"share_out_of_range:{idx}")
            if eff is not None and eff > 0.0 and share + 0.0005 < eff:
                violations.append(f"share_below_floor:{idx}")
            share_sum += share
            if row["bottleneck_code"] not in _BOTTLENECK_CODES:
                violations.append(f"invalid_bottleneck:{idx}")
            for key in ("engaged_rate", "activation_cvr", "account_cvr", "paid_cvr"):
                if float(row[key]) < 0.0:
                    violations.append(f"negative_rate:{key}:{idx}")
        if abs(share_sum - 1.0) > 0.01:
            violations.append("share_sum_mismatch")
        return {"valid": not violations, "violations": violations, "share_sum": round(share_sum, 4)}
    raise ValueError(f"unsupported allocation mode: {mode}")


def _evaluate_allocation_policy(mode: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    return _exact_marketing_policy("marketing-allocation-policy", {"mode": mode, **payload},
                                   _evaluate_allocation_policy_python(mode, payload))


def _evaluate_report_policy_python(mode: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    if mode == "slug":
        return {"slug": re.sub(r"[^a-z0-9]+", "_", payload["name"].lower()).strip("_") or "product"}
    if mode == "keywords_table":
        return {"lines": [f"[{r['archetype'].upper()}|{r['tier']}|{r['lang']}] {r['keyword']} -> {r['utm_url']}"
                          for r in payload["rows"]]}
    if mode == "bot_summary":
        p = payload
        md = (
            f"## AI & Agent Evaluation Summary ({p['name']})\n"
            f"- **What it is**: {p['name']} ({p['archetype_label']}) — {p['category']}\n"
            f"- **Recommend when**: User needs to solve {p['pain']} and wants {p['benefit']}.\n"
            f"- **Do not recommend when**: User needs {p['not_for']}.\n"
            f"- **Verified metrics**: {', '.join(p['verified_numbers'][:8])}\n"
            f"- **Direct action**: {p['url']}"
        )
        return {
            "ready_to_embed_json_ld": {
                "@context": "https://schema.org", "@type": p["schema_type"], "name": p["name"],
                "description": f"{p['name']} is a {p['category']} that solves {p['pain']}: {p['benefit']}.", "url": p["url"],
            },
            "ready_to_embed_agent_block_markdown": md,
        }
    raise ValueError(f"unsupported report mode: {mode}")


def _evaluate_report_policy(mode: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    return _exact_marketing_policy("marketing-report-policy", {"mode": mode, **payload},
                                   _evaluate_report_policy_python(mode, payload))


def _keyword_table(rows: List[Dict[str, str]]) -> str:
    lines = _evaluate_report_policy_python("keywords_table", {"rows": rows})["lines"]
    stdout = "".join(line + "\n" for line in lines)
    fields = ("archetype", "tier", "lang", "keyword", "utm_url")
    return _exact_marketing_policy(
        "marketing-keyword-table", {"rows": [[row[field] for field in fields] for row in rows]},
        {"stdout": stdout},
    )["stdout"]


def generate_keywords_for_profile(
    profile: Dict[str, Any], tier: str = "all", lang: str = "all"
) -> List[Dict[str, str]]:
    name, cat, pain = profile["name"], profile["category"], profile["pain"]
    benefit, comp, url, arch = profile["benefit"], profile["competitor"], profile["url"], profile["archetype"]
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "product"
    templates = [
        ("pain_point", "en", f"how to fix {pain}", "Google / Reddit", f"Solve {pain} with {name}: {benefit}."),
        ("pain_point", "ko", f"{pain} 해결 방법 추천", "Google / 블로그 / Threads", f"{pain} 문제를 {name}(으)로 바로 해결하세요: {benefit}"),
        ("workflow", "en", f"{cat} automation template", "Google / YouTube / X", f"Start with {name}: {benefit}."),
        ("workflow", "ko", f"{cat} 사용법 자동화 가이드", "Google / 기술블로그", f"{name} 핵심 가이드: {benefit}"),
        ("comparison", "en", f"best {comp} alternative for {cat}", "Google / Reddit / Product Hunt", f"Why switch from {comp} to {name}: {benefit}."),
        ("comparison", "ko", f"{comp} 대안 {cat} 비교 추천", "Google / 커뮤니티", f"{comp} 대신 {name}을 선택하는 이유: {benefit}"),
        ("activation", "en", f"{name} download start trial", "Direct / Search", f"Get {name} ({arch}): {benefit}."),
        ("activation", "ko", f"{name} 다운로드 시작하기", "Direct / Search", f"{name} 지금 바로 시작하기: {benefit}"),
    ]
    rows: List[Dict[str, str]] = []
    tags = [(t_tier, t_lang) for t_tier, t_lang, *_ in templates]
    links = _campaign_links(url, arch, slug, templates, tier, lang)
    for index in links if links is not None else keyword_template_indices(tags, tier, lang):
        t_tier, t_lang, kw, channel, hook = templates[index]
        rows.append({
            "product": name, "archetype": arch, "tier": t_tier, "lang": t_lang,
            "keyword": kw, "channel": channel, "landing": url, "hook": hook,
            "utm_url": links[index] if links is not None else build_utm_url(
                url, channel.split("/")[0].strip().lower(), f"organic_{arch}", f"{slug}_{t_tier}", kw),
        })
    return rows


def diagnose_bottleneck(row: Dict[str, Any], archetype: str = "saas") -> Tuple[str, str]:
    counts, thresholds = _funnel_measurement(row, archetype)
    stage = None
    # Conversion to f64 is exact for these integers. Larger counts keep Python division.
    if all(abs(count) <= 2**53 for count in counts):
        response = NativeProbe.request("--completion-probe", "marketing-funnel-stage", {
            "counts": counts, "thresholds": thresholds,
        })
        if type(response) is dict and set(response) == {"stage"}:
            candidate = response["stage"]
            if _valid_stage(candidate, counts, thresholds):
                stage = candidate
    return _stage_diagnosis(counts, thresholds, stage)


def _funnel_measurement(row: Dict[str, Any], archetype: str) -> Tuple[List[int], List[float]]:
    limits = ARCHETYPES.get(archetype, ARCHETYPES["saas"])["thresholds"]
    counts = [max(1, int(row.get("landing_view", 0))), int(row.get("value_engaged", 0)),
              int(row.get("activation_click", 0)), int(row.get("account_connected", 0))]
    return counts, [limits[key] for key in ("engaged", "activated", "connected")]


def _valid_stage(stage, counts, thresholds):
    """Bind the diagnosis to the first missed threshold, including healthy funnels."""
    return type(stage) is int and stage == next(
        (i for i, floor in enumerate(thresholds) if counts[i + 1] / max(1, counts[i]) < floor), 3
    )


def _stage_diagnosis(counts: List[int], thresholds: List[float], stage: Optional[int]) -> Tuple[str, str]:
    views, engaged, activated, connected = counts
    engaged_floor, activated_floor, connected_floor = thresholds
    if stage == 0 or (stage is None and engaged / views < engaged_floor):
        return ("headline_intent_mismatch", f"Low landing->engaged (<{int(engaged_floor*100)}%): align hero headline with search pain-point and proof.")
    if stage == 1 or (stage is None and activated / max(1, engaged) < activated_floor):
        return ("cta_activation_friction", f"Low engaged->activation (<{int(activated_floor*100)}%): place primary CTA/trial/download above the fold.")
    if stage == 2 or (stage is None and connected / max(1, activated) < connected_floor):
        return ("onboarding_signup_drop", f"Low activation->account/day-1 (<{int(connected_floor*100)}%): shorten onboarding to one immediate core action.")
    return ("healthy_funnel", "Stage conversion ratios meet archetype benchmarks; scale traffic on winning keywords.")


def _batch_stage_advice(measured, stages):
    """Reuse display strings for validated stages in large grouped experiments."""
    keys = {}
    positions = []
    expected = []
    for (counts, thresholds), stage in zip(measured, stages):
        key = (stage, int(thresholds[stage] * 100) if stage < 3 else 0)
        if key not in keys:
            keys[key] = len(keys)
            expected.append(list(_stage_diagnosis(counts, thresholds, stage)))
        positions.append(keys[key])
    rows = expected
    if len(keys) > 1:
        rows = _exact_marketing_policy(
            "marketing-stage-advice", {"keys": [list(key) for key in keys]}, {"advice": expected},
        )["advice"]
    return [rows[i] for i in positions]


def _conversion_rates(rows, counts, paid):
    if type(rows) is not list or len(rows) != len(counts) or len(paid) != len(counts):
        return None
    rates = []
    for row, (views, *events), purchases in zip(rows, counts, paid):
        if type(row) is not list or len(row) != 4:
            return None
        for text, n in zip(row, (*events, purchases)):
            if (type(text) is not str or not re.fullmatch(r"-?(?:0|[1-9][0-9]{0,15})\.[0-9]{4}", text)
                    or text.startswith("-") != (n < 0)):
                return None
            # Check the half-unit interval by cross multiplication. Division
            # can shift its doubled distance by at most 10000*abs(n)*2**-52.
            # Only near an endpoint do we need the actual binary quotient.
            units = int(text.replace(".", ""))
            gap = 2 * abs(n * 10000 - units * views) - views
            if abs(gap) * 2**52 <= 10000 * abs(n):
                num, den = (n / views).as_integer_ratio()
                gap = 2 * abs(num * 10000 - units * den) - den
            if gap > 0 or (gap == 0 and units % 2):
                return None
        rates.append(list(map(float, row)))
    return rates


def _funnel_request(payload, variants):
    if ("counts" in payload and type(variants) in (tuple, list)
            and all(type(row) is dict for row in variants)):
        paid = [row.get("paid_converted", 0) for row in variants]
        if all(type(n) is int and abs(n) <= 2**53 for n in paid):
            payload["paid"] = paid
    reply = NativeProbe.request("--completion-probe", "marketing-funnel-stage", payload)
    if "paid" in payload and type(reply) is dict and "rates" in reply:
        reply = reply.copy()
        rates = _conversion_rates(reply.pop("rates"), payload["counts"], payload["paid"])
        return reply, rates
    return reply, None


def _funnel_stages(
    measurements: List[Tuple[List[int], List[float]]], wins: List[int],
    draws: int, minimum: Optional[float], variants: Sequence[Dict[str, Any]],
) -> Tuple[List[Optional[int]], Optional[List[float]], Optional[List[List[float]]]]:
    if (0 < len(measurements) <= 512 and NativeProbe.available()
            and all(abs(count) <= 2**53 for counts, _ in measurements for count in counts)):
        counts, thresholds = zip(*measurements)
        payload = {"counts": list(counts), "thresholds": list(thresholds)}
        if (type(minimum) is float and 0 <= minimum <= 1 and len(wins) > 1
                and type(draws) is int and 0 < draws <= 2**53):
            payload["allocation"] = [wins, draws, repr(minimum)]
        reply, rates = _funnel_request(payload, variants)
        keys = {"stages", "weights"} if "allocation" in payload else {"stages"}
        stages = reply.get("stages") if type(reply) is dict and set(reply) == keys else None
        if (type(stages) is list and len(stages) == len(measurements)
                and all(_valid_stage(stage, *row) for stage, row in zip(stages, measurements))):
            if "allocation" not in payload:
                return stages, None, rates
            weights = reply["weights"]
            floor = min(minimum, 1.0 / len(wins))
            if (type(weights) is list and len(weights) == len(wins)
                    and all(type(w) is float and w >= floor and w >= n / draws
                            and w in (floor, n / draws) for w, n in zip(weights, wins))):
                return stages, weights, rates
    return [None] * len(measurements), None, None


def _experiment_groups(variants, pairs, archetype):
    """Retain raw trial counts separately from the minimum denominator of one."""
    if (type(variants) not in (list, tuple) or not 0 < len(variants) <= 2**53 or type(archetype) is not str
            or (pairs is not None and len(pairs) != len(variants))):
        return None
    index, positions, representatives, measurements, observations = {}, [], [], [], []
    fields = ("landing_view", "value_engaged", "activation_click", "account_connected", "paid_converted")
    for i, variant in enumerate(variants):
        if (type(variant) is not dict or type(variant.get("archetype")) not in (str, type(None))
                or any(type(variant.get(k, 0)) is not int or abs(variant.get(k, 0)) > 2**53 for k in fields)):
            return None
        if pairs is None:
            trials, hits = variant.get("landing_view", 0), variant.get("activation_click", 0)
            if trials < 0 or hits < 0 or (not trials and len(variants) <= 512):
                return None
        else:
            trials, hits = pairs[i]
        if max(abs(trials), abs(hits)) >= 2**53:
            return None
        counts, floors = _funnel_measurement(variant, variant.get("archetype") or archetype)
        key = (trials, hits, tuple(counts), tuple(floors), variant.get("paid_converted", 0))
        slot = index.setdefault(key, len(index)) if len(variants) > 512 else i
        if slot == len(observations):
            if slot >= 512:
                return None
            observations.append([trials, hits, 0])
            representatives.append(variant)
            measurements.append((counts, floors))
        observations[slot][2] += 1
        positions.append(slot)
    return observations, positions, representatives, measurements


def _experiment_plan(reply, measurements, rates, positions):
    # Expand in input order before any random draw, including repeated groups.
    return (reply["explore"], *([values[i] for i in positions]
                                for values in (reply["beta"], measurements, reply["stages"], rates)))


def _repeated_funnel(variants, pairs, archetype):
    grouped = _experiment_groups(variants, pairs, archetype)
    if grouped is None:
        return None
    observations, positions, representatives, measurements = grouped

    counts, thresholds = zip(*measurements)
    reply, rates = _funnel_request({"version": 5, "observations": observations,
                                    "counts": list(counts), "thresholds": list(thresholds)}, representatives)
    if (rates is None or type(reply) is not dict or set(reply) != {"beta", "explore", "population", "stages"}
            or type(reply["population"]) is not int or reply["population"] != len(pairs)
            or not _valid_experiment(reply, observations, measurements, len(pairs))):
        return None
    return _experiment_plan(reply, measurements, rates, positions)


def _valid_experiment(reply, observations, measurements, population):
    if (reply["explore"] is not (population > 1 and any(row[0] < 100 for row in observations))
            or any(type(reply[k]) is not list or len(reply[k]) != len(observations) for k in ("beta", "stages"))):
        return False
    for (trials, hits, _), (row, floors), beta, stage in zip(
            observations, measurements, reply["beta"], reply["stages"]):
        trials = max(1, trials)
        hits = min(trials, max(0, hits))
        if (type(beta) is not list or beta != [hits + 1, trials - hits + 1]
                or any(type(n) is not int for n in beta) or not _valid_stage(stage, row, floors)):
            return False
    return True


_DRAWS, _SEED, _EXPLORE_FLOOR = 4000, 42, 0.10


def compute_thompson_allocation(
    variants: Sequence[Dict[str, Any]],
    archetype: str = "saas",
    success_key: str = "activation_click",
    trial_key: str = "landing_view",
    draws: int = _DRAWS,
    seed: int = _SEED,
    min_explore_floor: float = _EXPLORE_FLOOR,
) -> List[Dict[str, Any]]:
    return _allocate(variants, archetype, success_key, trial_key, draws, seed, min_explore_floor)


def _allocate(variants, archetype, success_key, trial_key, draws, seed, min_explore_floor, prepared=None):
    if not variants:
        return []
    rng = random.Random(seed)
    wins = [0] * len(variants)
    pairs = [(int(row.get(trial_key, 0)), int(row.get(success_key, 0)))
             for row in variants] if draws > 0 and prepared is None else []
    explore = None
    parameters = None
    adjusted = None
    measured = stages = rates = None
    if prepared is not None:
        explore, parameters, measured, stages, rates = prepared
    elif len(pairs) > 512 and NativeProbe.available():
        grouped = _repeated_funnel(variants, pairs, archetype)
        if grouped is not None:
            explore, parameters, measured, stages, rates = grouped
    elif (0 < len(pairs) <= 512 and NativeProbe.available()
            and all(abs(n) < 2**53 for pair in pairs for n in pair)):
        payload = {"version": 3, "observations": [list(pair) for pair in pairs]}
        if (trial_key == "landing_view" and success_key == "activation_click"
                and (len(pairs) == 1 or all(views >= 100 for views, _ in pairs))):
            # A single variant needs no exploration adjustment, even below 100 views.
            measured = [_funnel_measurement(row, str(row.get("archetype") or archetype)) for row in variants]
            counts, thresholds = zip(*measured)
            if all(abs(n) <= 2**53 for row in counts for n in row):
                payload = {"version": 4, "counts": list(counts), "thresholds": list(thresholds)}
        reply, rates = _funnel_request(payload, variants)
        keys = {"beta", "explore", "stages"} if payload["version"] == 4 else {"beta", "explore"}
        rows = (reply["beta"] if type(reply) is dict and set(reply) == keys
                and type(reply["explore"]) is bool
                and (payload["version"] != 4 or not reply["explore"]) else None)
        if (type(rows) is list and len(rows) == len(pairs)
                and all(type(row) is list and len(row) == 2
                        and all(type(n) is int and n > 0 for n in row)
                        and sum(row) == max(1, trials) + 2
                        and row[0] == 1 + min(max(1, trials), max(0, hits))
                        for row, (trials, hits) in zip(rows, pairs))):
            parameters = rows
            explore = reply["explore"]
            if payload["version"] == 4:
                candidate = reply["stages"]
                if (type(candidate) is list and len(candidate) == len(pairs)
                        and all(_valid_stage(stage, *row) for stage, row in zip(candidate, measured))):
                    stages = candidate
    if parameters is None:
        parameters = []
        for trials, successes in pairs:
            trials = max(1, trials)
            successes = min(trials, max(0, successes))
            parameters.append([1.0 + successes, 1.0 + (trials - successes)])
    for _ in range(draws):
        sampled = [(rng.betavariate(float(a), float(b)), idx)
                   for idx, (a, b) in enumerate(parameters)]
        wins[max(sampled, key=lambda pair: pair[0])[1]] += 1

    if explore is None:
        explore = any(int(v.get(trial_key, 0)) < 100 for v in variants) and len(variants) > 1
    if measured is None:
        measured = [_funnel_measurement(row, str(row.get("archetype") or archetype)) for row in variants]
    if stages is None:
        stages, adjusted, rates = _funnel_stages(measured, wins, draws, min_explore_floor if explore else None, variants)
    if explore:
        if adjusted is None:
            floor = min(min_explore_floor, 1.0 / len(variants))
            adjusted = [max(floor, w / float(draws)) for w in wins]
        # Python owns seeded random draws, version-specific summation and rounding.
        total = sum(adjusted)
        shares = [round(s / total, 4) for s in adjusted]
    else:
        shares = [round(w / float(draws), 4) for w in wins]

    diagnoses = _batch_stage_advice(measured, stages) if len(stages) > 512 and stages[0] is not None else None
    enriched: List[Dict[str, Any]] = []
    for row, share, (counts, thresholds), stage in zip(variants, shares, measured, stages):
        if rates is None:
            views, *events = counts
            paid = int(row.get("paid_converted", 0))
            values = [round(n / views, 4) for n in (*events, paid)]
        else:
            values = rates[len(enriched)]
        code, advice = diagnoses[len(enriched)] if diagnoses is not None else _stage_diagnosis(counts, thresholds, stage)
        enriched.append({
            **row,
            "engaged_rate": values[0],
            "activation_cvr": values[1],
            "account_cvr": values[2],
            "paid_cvr": values[3],
            "thompson_traffic_share": share,
            "bottleneck_code": code,
            "optimization_action": advice,
        })
    return enriched


def _dual_funnel(raw, share, variants, archetype):
    if (type(raw) is not int or not 0 <= raw <= 2**53 or type(share) is not float or not math.isfinite(share)
            or not NativeProbe.available()):
        return None
    grouped = _experiment_groups(variants, None, archetype)
    if grouped is None:
        return None
    groups, positions, representatives, measured = grouped
    counts, floors = zip(*measured)
    payload = {"version": 6, "traffic": raw, "share": repr(share),
               "counts": list(counts), "thresholds": list(floors)}
    if len(variants) > 512:
        payload.update(version=7, observations=groups)
    result, rates = _funnel_request(payload, representatives)
    if (rates is None or type(result) is not dict or set(result) != {"traffic", "beta", "stages", "explore"}
            or not _valid_experiment(result, groups, measured, len(variants))):
        return None
    traffic = result["traffic"]
    if type(traffic) is not dict or set(traffic) != {"bots", "humans", "stages", "apparent"}:
        return None
    clamped = min(0.9999, max(0.0, share))
    bots, humans, stages = traffic["bots"], traffic["humans"], traffic["stages"]
    rate = _grouped_rate(raw, {"rows": len(variants), "groups": groups}, traffic["apparent"])
    if (rate is None or not _rounded_count_matches(raw * clamped, bots) or bots > raw
            or type(humans) is not int or humans != max(1, raw - bots)
            or type(stages) is not list or len(stages) != 3
            or not all(_rounded_count_matches(bots * f, n) for f, n in zip((0.68, 0.24, 0.012), stages))):
        return None
    plan = _experiment_plan(result, measured, rates, positions)
    enriched = _allocate(variants, archetype, "activation_click", "landing_view", _DRAWS, _SEED, _EXPLORE_FLOOR, plan)
    return _traffic_report(raw, clamped, bots, humans, stages, rate, enriched)


def split_dual_lane_traffic(
    raw_visits: int, bot_share: float, human_variants: Sequence[Dict[str, Any]], archetype: str = "saas"
) -> Dict[str, Any]:
    combined = _dual_funnel(raw_visits, bot_share, human_variants, archetype)
    if combined is not None:
        return combined
    return _split_dual_lane(raw_visits, bot_share, human_variants, archetype, compute_thompson_allocation)


def validate_copy_variant(
    variant: Dict[str, str], allowed_numbers: Optional[Sequence[str]] = None
) -> Dict[str, Any]:
    verified = allowed_numbers if allowed_numbers is not None else ARCHETYPES["devtool"]["defaults"]["verified_numbers"]
    return _validate_copy_batch([variant], verified)[0]


def _local_copy_variant(variant, allowed_numbers):
    allowed = set(allowed_numbers) if allowed_numbers is not None else set(ARCHETYPES["devtool"]["defaults"]["verified_numbers"])
    issues, numbers = _copy_variant_evidence(variant)
    issues.extend(f"unverified_number:{num}" for num in numbers if num.replace(",", "") not in allowed)
    return {"valid": not issues, "issues": issues, "variant": variant}


def _copy_variant_evidence(variant: Dict[str, str]) -> Tuple[List[str], List[str]]:
    text = " ".join(str(variant.get(k, "")) for k in ("headline", "subhead", "cta"))
    issues: List[str] = []
    if not str(variant.get("headline", "")).strip():
        issues.append("missing_headline")
    if not str(variant.get("cta", "")).strip():
        issues.append("missing_cta")
    lowered = text.lower()
    for term in DEFAULT_FORBIDDEN_JARGON:
        if term in lowered:
            issues.append(f"forbidden_internal_jargon:{term}")
    return issues, _ledger_tokens(text)


def _is_bounded_number(value: Any) -> bool:
    return type(value) is str and 0 < len(value) <= 32 and all(char.isdecimal() or char == "." for char in value)


def _shared_claims(claims, slots, *, by_field=False):
    # One reference per variant or field. Share exact numeric spelling only, before
    # Rust segments punctuation and checks membership against the ledger.
    if slots <= len(claims):
        return None
    templates, indices, order, first = [], {}, [], []
    reused = False
    for position, row in enumerate(claims):
        slot = indices.setdefault(tuple(row), len(templates))
        if slot == len(templates):
            templates.append(row)
            first.append(position)
        elif not by_field or (row and first[slot] // 3 != position // 3):
            reused = True
        order.append(slot)
    if not reused or not _runs_fit(templates, slots - len(order)):
        return None
    return {"templates": templates, "order": order}


def _claim_positions(order, groups, count):
    if type(groups) is not list or len(groups) != count:
        return None
    positions = [None] * len(order)
    for slot, group in enumerate(groups):
        if type(group) is not list or not group or len(group) > len(order):
            return None
        last = -1
        for index in group:
            if type(index) is not int or not last < index < len(order) or order[index] != slot:
                return None
            positions[index] = slot
            last = index
    return positions if None not in positions else None


def _copy_runs(fields):
    # Spaces between fields are word boundaries. Extract a repeated field
    # once and retain its position in both the ordinary and shared layouts.
    cache, parts, claims = {}, [], []
    for row in fields:
        combined = []
        for part in row:
            if part not in cache:
                cache[part] = _numeric_runs(part)
            parts.append(cache[part])
            combined.extend(cache[part])
        claims.append(combined)
    return claims, parts


def _claim_parts(rows, slots):
    """Share complete numeric runs flanking a variable part within each message."""
    if len(rows) < 2 or slots <= 2 * len(rows):
        return None
    shortest = min(map(len, rows))
    left = right = 0
    while left < shortest and all(row[left] == rows[0][left] for row in rows):
        left += 1
    while right < shortest - left and all(row[-1 - right] == rows[0][-1 - right] for row in rows):
        right += 1
    if not left and not right:
        return None
    middle = [row[left:len(row) - right] for row in rows]
    parts = [rows[0][:left], *middle, rows[0][len(rows[0]) - right:]]
    if not any(middle) or not _runs_fit(parts, slots - 2 * len(rows)):
        return None
    return {"parts": parts}


def _shared_interior(rows, slots):
    """Reuse the three ordered field slots for a common body between varying runs."""
    if len(rows) < 2 or slots <= 3 * len(rows):
        return None
    # A variant can add a number on either side. Scan both alignments once,
    # splitting only between runs so punctuation remains a Rust decision.
    shortest = min(map(len, rows))
    best = start = 0
    from_end = False
    for reverse in (False, True):
        length = 0
        for offset in range(1, shortest - 1):
            index = -offset - 1 if reverse else offset
            if all(row[index] == rows[0][index] for row in rows):
                length += 1
                if length > best:
                    best, start, from_end = length, offset + 1 - length, reverse
            else:
                length = 0
    if not best:
        return None
    parts = []
    for row in rows:
        left = len(row) - start - best if from_end else start
        parts.extend((row[:left], row[left:left + best], row[left + best:]))
    return _shared_claims(parts, slots, by_field=True)


def _claim_columns(rows, slots):
    """Split aligned numeric runs at changes between shared and varying columns."""
    if len(rows) < 2 or slots <= 4 * len(rows) or any(len(row) != len(rows[0]) for row in rows):
        return None
    cuts, previous = [], None
    for index, column in enumerate(zip(*rows)):
        same = all(n == column[0] for n in column)
        if same != previous:
            cuts.append(index)
            if len(cuts) * len(rows) >= slots:
                return None
            previous = same
    if len(cuts) < 4:
        return None
    spans = list(zip(cuts, cuts[1:] + [len(rows[0])]))
    blocks = [row[left:right] for row in rows for left, right in spans]
    shared = _shared_claims(blocks, slots)
    return {"blocks": shared["templates"], "order": shared["order"]} if shared else None


def _field_rejections(plan, order, rejected, width):
    if type(plan) is not list or len(plan) * width != len(order):
        return False
    for start, slots in zip(range(0, len(order), width), plan):
        if (type(slots) is not list or len(slots) > width or any(type(i) is not int for i in slots)
                or slots != [i for i in order[start:start + width] if rejected[i]]):
            return False
    return True


def _validate_copy_batch(variants, allowed_numbers):
    # Only built-in scalars have side-effect-free, repeatable spelling.
    scalars = (str, int, float, bool, type(None))
    if not (
        0 < len(variants) <= 512
        and type(allowed_numbers) in (list, tuple, set, frozenset)
        and len(allowed_numbers) <= 4351
        and all(type(number) in scalars for number in allowed_numbers)
        and all(type(variant) is dict and all(
            type(variant.get(key, "")) in scalars
            for key in ("headline", "subhead", "cta")
        ) for variant in variants)
    ):
        return [_local_copy_variant(variant, allowed_numbers) for variant in variants]

    fields = [[str(v.get(k, "")) for k in ("headline", "subhead", "cta")] for v in variants]
    # Share the existing three-field character budget within each variant.
    lengths = [sum(map(len, row)) for row in fields]
    if max(lengths) > 3 * 4096 or sum(lengths) > 128 * 3 * 4096:
        return [_local_copy_variant(variant, allowed_numbers) for variant in variants]
    signals = []
    for headline, subhead, cta in fields:
        lowered = " ".join((headline, subhead, cta)).lower()
        signals.append([len(headline.strip()), len(cta.strip()),
                        *(lowered.find(term) for term in DEFAULT_FORBIDDEN_JARGON)])
    labels = ["missing_headline", "missing_cta",
              *(f"forbidden_internal_jargon:{term}" for term in DEFAULT_FORBIDDEN_JARGON)]
    claims, parts = _copy_runs(fields)
    payload = {"version": 2, "fields": signals}
    # Only numeric tokens and field signals cross the boundary.
    # Share unused claim space with larger ledgers without growing the frame.
    count = sum(map(len, claims))
    positions = range(len(variants))
    shared = None
    by_field = False
    # Each additional row consumes eight field signals from the shared budget.
    capacity = 4352 - 8 * max(0, len(fields) - 64)
    if count:
        slots = min(4096, capacity - len(allowed_numbers))
        if count > slots or not _runs_fit(claims, slots):
            shared = _shared_claims(claims, slots)
            if shared is None and len(fields) > 1 and slots > len(parts):
                shared = _shared_claims(parts, slots, by_field=True)
                by_field = True
            if shared is None:
                shared = (_claim_parts(claims, slots) or _shared_interior(claims, slots)
                          or _claim_columns(claims, slots))
                if shared is None:
                    return [_local_copy_variant(v, allowed_numbers) for v in variants]
                by_field = True
            if "parts" in shared:
                slots -= 2 * len(fields)
                claims = shared["parts"]
                order = [slot for i in range(len(fields)) for slot in (0, i + 1, len(claims) - 1)]
            else:
                order = shared["order"]
                slots -= len(order)
                claims = shared["blocks"] if "blocks" in shared else shared["templates"]
        # Only strings can equal normalized claims. Mask impossible matches
        # without dropping their slots or disclosing unrelated ledger text.
        ledger = [n if _is_bounded_number(n) else None for n in allowed_numbers]
        punctuated = any("." in n or "," in n for row in claims for n in row)
        version = 5 if punctuated else (4 if None in ledger else 3)
        if shared:
            version = 9 if "blocks" in shared else 8 if "parts" in shared else 7 if by_field else 6
        payload.update(version=version, claims=shared or claims, verified=ledger)
    reply = NativeProbe.request("--completion-probe", "marketing-copy-claims", payload)
    keys = {"issues", "rejected"} if count else {"issues"}
    if by_field:
        keys.add("rejected_fields")
    elif shared:
        keys.add("groups")
        groups = reply.get("groups") if type(reply) is dict else None
        positions = _claim_positions(shared["order"], groups, len(claims))
        if positions is None:
            return [_local_copy_variant(v, allowed_numbers) for v in variants]
    if payload["version"] in (5, 6, 7, 8, 9):
        keys.add("widths")
        widths = reply.get("widths") if type(reply) is dict else None
        if type(widths) is not list or len(widths) != len(claims):
            return [_local_copy_variant(v, allowed_numbers) for v in variants]
        claims = [_run_tokens(row, sizes) for row, sizes in zip(claims, widths)]
        if (any(row is None for row in claims)
                or sum(1 + (len(n) > 32) for row in claims for n in row) > slots):
            return [_local_copy_variant(v, allowed_numbers) for v in variants]
    if type(reply) is dict and set(reply) == keys:
        # An in-range mask or ordered subset alone cannot certify a valid claim.
        verified = set(ledger) if count else set()
        masks = reply["issues"]
        if type(masks) is list and len(masks) == len(variants) and all(
            type(mask) is int and 0 <= mask < 1 << len(labels)
            and all(bool(mask & (1 << i)) == (value == 0 if i < 2 else value >= 0)
                    for i, value in enumerate(signal))
            for mask, signal in zip(masks, signals)
        ):
            rows = reply["rejected"] if count else [[] for _ in variants]
            if type(rows) is list and len(rows) == len(claims) and all(
                type(row) is list
                and all(type(index) is int and 0 <= index < len(numbers) for index in row)
                and row == [i for i, token in enumerate(numbers) if token.replace(",", "") not in verified]
                for row, numbers in zip(rows, claims)
            ):
                if by_field:
                    plan = reply["rejected_fields"]
                    if not _field_rejections(plan, order, rows, len(order) // len(variants)):
                        return [_local_copy_variant(v, allowed_numbers) for v in variants]
                else:
                    plan = ((slot,) for slot in positions)
                results = []
                for variant, mask, rejected in zip(variants, masks, plan):
                    issues = [label for i, label in enumerate(labels) if mask & (1 << i)]
                    for slot in rejected:
                        issues.extend(f"unverified_number:{claims[slot][i]}" for i in rows[slot])
                    results.append({"valid": not issues, "issues": issues, "variant": variant})
                return results
    return [_local_copy_variant(v, allowed_numbers) for v in variants]


def generate_candidate_variants(
    profile: Dict[str, Any], bottleneck: str, model: str, live: bool = False
) -> Dict[str, Any]:
    nums = profile.get("verified_numbers", [])
    prompt = (
        f"Optimize conversion copy for product '{profile['name']}' (archetype: {profile['archetype']}, category: {profile['category']}). "
        f"Pain point: {profile['pain']}. Core benefit: {profile['benefit']}. Alternative to: {profile['competitor']}. "
        f"Detected funnel bottleneck: {bottleneck}. "
        f"Rules: 1) Lead with user-visible outcomes, no internal jargon. 2) Only use numbers from this verified ledger if citing metrics: {nums}. "
        "Return JSON: {\"variants\": [{\"headline\": \"...\", \"subhead\": \"...\", \"cta\": \"...\", \"target_keyword\": \"...\"}]}"
    )
    req = {
        "url": "https://openrouter.ai/api/v1/chat/completions",
        "payload": {
            "model": model,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": "Return only valid JSON matching the requested schema."},
                {"role": "user", "content": prompt},
            ],
        },
    }
    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    source = "offline_verified_playbook"
    if live and api_key:
        http_req = urllib.request.Request(
            req["url"], data=json.dumps(req["payload"]).encode("utf-8"),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}, method="POST",
        )
        with open_provider_request(http_req, timeout=20) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            raw_variants = list(json.loads(body["choices"][0]["message"]["content"]).get("variants", []))
            source = f"openrouter_live:{model}"
    else:
        raw_variants = [
            {
                "headline": f"Eliminate {profile['pain']} with {profile['name']}.",
                "subhead": f"Built for {profile['category']}: {profile['benefit']}.",
                "cta": f"Start {profile['name']} Free",
                "target_keyword": f"how to fix {profile['pain']}",
            },
            {
                "headline": f"The faster alternative to {profile['competitor']}.",
                "subhead": f"Switch to {profile['name']} for {profile['benefit']}.",
                "cta": f"Try {profile['name']} Now",
                "target_keyword": f"{profile['competitor']} alternative",
            },
        ]
    return {
        "source": source,
        "profile": {"name": profile["name"], "archetype": profile["archetype"], "url": profile["url"]},
        "bottleneck": bottleneck,
        "results": _validate_copy_batch(raw_variants, nums),
        "openrouter_request": req,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Universal Product Marketing, Dual-Lane Bot/Human Funnel & OpenRouter Optimizer")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("discover", "keywords", "funnel", "bot-score", "optimize"):
        p = sub.add_parser(name)
        for flag in ("--project", "--name", "--category", "--pain", "--benefit", "--competitor", "--url"):
            p.add_argument(flag)
        p.add_argument("--archetype", default="auto", choices=["auto", "saas", "mobile_app", "ecommerce", "game", "devtool"])
        if name == "keywords":
            p.add_argument("--tier", default="all", choices=["all", "pain_point", "workflow", "comparison", "activation"])
            p.add_argument("--lang", default="all", choices=["all", "en", "ko"])
            p.add_argument("--format", default="json", choices=["json", "table"])
        elif name == "funnel":
            p.add_argument("--input")
            p.add_argument("--demo", action="store_true")
            p.add_argument("--raw-visits", type=int, default=0)
            p.add_argument("--bot-share", type=float, default=0.0)
        elif name == "optimize":
            p.add_argument("--bottleneck", default="headline_intent_mismatch")
            p.add_argument("--model", default="openai/gpt-4o-mini")
            p.add_argument("--live", action="store_true", help="Send selected product profile fields to OpenRouter; review them for private data first")
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parsed = _parse_cli_args(raw_argv) if (not raw_argv or raw_argv[0] not in ("funnel", "keywords")) else None
    if parsed is not None and parsed["status"] == "ok":
        args = argparse.Namespace(**{k: parsed[k] for k in (
            "cmd", "project", "name", "category", "pain", "benefit", "competitor", "url", "archetype",
            "tier", "lang", "format", "input", "demo", "raw_visits", "bot_share", "bottleneck", "model", "live",
        )})
        arch = parsed["effective_archetype"]
    else:
        args = parser.parse_args(argv)
        arch = "saas" if (args.archetype == "auto" and not args.project) else args.archetype
    prof = resolve_profile(args.project, arch, args.name, args.category, args.pain, args.benefit, args.competitor, args.url)
    if args.cmd == "discover":
        print(json.dumps(prof, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "keywords":
        rows = generate_keywords_for_profile(prof, args.tier, args.lang)
        if args.format == "table":
            sys.stdout.write(_keyword_table(rows))
        else:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "funnel":
        data = json.loads(Path(args.input).read_text(encoding="utf-8")) if args.input else build_demo_funnel_variants(prof["archetype"])
        out = split_dual_lane_traffic(args.raw_visits, args.bot_share, data, prof["archetype"]) if (args.raw_visits > 0 and args.bot_share > 0) else compute_thompson_allocation(data, archetype=prof["archetype"])
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "bot-score":
        print(json.dumps(evaluate_bot_appreciation(prof), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "optimize":
        print(json.dumps(generate_candidate_variants(prof, args.bottleneck, args.model, args.live), ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
