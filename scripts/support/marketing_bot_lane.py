"""Dual-lane bot/human traffic separation and Bot Appreciation / Recommendation audit."""

from __future__ import annotations

import math
import re
from typing import Any, Callable, Dict, List, Sequence

from support.native_probe_transport import NativeProbe


def _cohort_packet(variants):
    if type(variants) not in (list, tuple) or not variants:
        return None
    grouped = len(variants) > 512
    if grouped and (len(variants) > 2**53 or not NativeProbe.available()):
        return None
    pairs, counts = [], {}
    for row in variants:
        if type(row) is not dict:
            return None
        pair = (row.get("landing_view", 0), row.get("activation_click", 0))
        if not all(type(n) is int and 0 <= n <= 2**53 for n in pair):
            return None
        if grouped:
            counts[pair] = counts.get(pair, 0) + 1
            if len(counts) > 512:
                return None
        else:
            pairs.append(list(pair))
    if not grouped:
        return pairs
    return {"rows": len(variants), "groups": [[*pair, n] for pair, n in counts.items()]}


def _grouped_rate(raw, cohorts, receipt):
    if (type(receipt) is not dict or set(receipt) != {"rows", "totals", "rate"}
            or type(receipt["rows"]) is not int or receipt["rows"] != cohorts["rows"]):
        return None
    totals, text = receipt["totals"], receipt["rate"]
    if (type(totals) is not list or len(totals) != 2
            or not all(type(n) is int and 0 <= n <= 2**53 for n in totals)
            or type(text) is not str or not re.fullmatch(r"(?:0|[1-9][0-9]{0,15})\.[0-9]{6}", text)):
        return None
    clicks, visits = totals
    groups = cohorts["groups"]
    if (clicks != sum(n * weight for _, n, weight in groups)
            or visits != max(1, raw + sum(n * weight for n, _, weight in groups))):
        return None
    # Verify the exact binary quotient against the decimal half-unit interval.
    numerator, denominator = (clicks / visits).as_integer_ratio()
    units = int(text.replace(".", ""))
    distance = 2 * abs(1_000_000 * numerator - units * denominator)
    if distance > denominator or (distance == denominator and units % 2):
        return None
    return float(text)


def _rounded_count_matches(value, candidate):
    if type(candidate) is not int or not 0 <= candidate <= 2**53:
        return False
    distance = abs(value - candidate)
    return distance < 0.5 or (distance == 0.5 and candidate % 2 == 0)


def split_dual_lane_traffic(
    raw_visits: int,
    bot_share: float,
    human_variants: Sequence[Dict[str, Any]],
    archetype: str,
    allocator: Callable[..., List[Dict[str, Any]]],
) -> Dict[str, Any]:
    clamped_share = min(0.9999, max(0.0, bot_share))
    bot_visits = None
    projection = None
    apparent = None
    rate = None
    if type(raw_visits) is int and 0 <= raw_visits <= 2**53:
        payload = {"traffic": raw_visits}
        cohorts = _cohort_packet(human_variants)
        if cohorts is not None:
            payload["cohorts"] = cohorts
        if "cohorts" in payload and type(bot_share) is float and math.isfinite(bot_share):
            payload["share"] = repr(bot_share)
        else:
            bot_visits = int(round(raw_visits * clamped_share))
            payload["bots"] = bot_visits
        projection = NativeProbe.request("--completion-probe", "marketing-bot-score", payload)
        if "share" in payload:
            if type(projection) is dict and set(projection) == {"bots", "humans", "stages", "apparent"}:
                projection = projection.copy()
                candidate = projection.pop("bots")
                if _rounded_count_matches(raw_visits * clamped_share, candidate) and candidate <= raw_visits:
                    bot_visits = candidate
            if bot_visits is None:
                projection = None
        if "cohorts" in payload and type(projection) is dict and set(projection) == {"humans", "stages", "apparent"}:
            projection = projection.copy()
            pair = projection.pop("apparent")
            if type(cohorts) is dict:
                rate = _grouped_rate(raw_visits, cohorts, pair)
                if rate is None:
                    projection = None
            elif (type(pair) is list and len(pair) == 2
                    and all(type(n) is int and 0 <= n <= 2**53 for n in pair)
                    and pair[0] == sum(row[1] for row in cohorts)
                    and pair[1] == max(1, raw_visits + sum(row[0] for row in cohorts))):
                apparent = pair
    if bot_visits is None:
        bot_visits = int(round(raw_visits * clamped_share))
    stages = projection.get("stages") if type(projection) is dict else None
    factors = (0.68, 0.24, 0.012)
    if (type(stages) is list and len(stages) == 3 and set(projection) == {"humans", "stages"}
            and type(projection["humans"]) is int and projection["humans"] == max(1, raw_visits - bot_visits)
            and all(_rounded_count_matches(bot_visits * factor, n) for factor, n in zip(factors, stages))):
        human_visits = projection["humans"]
        ingest, verify, referrals = stages
    else:
        human_visits = max(1, raw_visits - bot_visits)
        ingest, verify, referrals = (int(round(bot_visits * factor)) for factor in factors)
    if rate is None:
        if apparent is None:
            total_activations = sum(int(v.get("activation_click", 0)) for v in human_variants)
            denom = max(1, raw_visits + sum(int(v.get("landing_view", 0)) for v in human_variants))
        else:
            total_activations, denom = apparent
        rate = round(total_activations / denom, 6)
    return _traffic_report(raw_visits, clamped_share, bot_visits, human_visits, (ingest, verify, referrals),
                           rate, allocator(human_variants, archetype=archetype))


def _traffic_report(raw_visits, clamped_share, bot_visits, human_visits, stages, rate, variants):
    ingest, verify, referrals = stages
    return {
        "raw_total_visits": raw_visits,
        "bot_share": clamped_share,
        "unfiltered_illusion": {
            "apparent_activation_cvr": rate,
            "warning": "Mixing bot crawls into human landing_view makes conversion look near 0% and blinds A/B testing.",
        },
        "agent_lane_bot_funnel": {
            "bot_crawl_view": bot_visits,
            "bot_structured_ingest": ingest,
            "bot_deep_verify": verify,
            "ai_referral_human_visits": referrals,
            "policy": "HTTP 200 open access: serve prerendered HTML + Recommend-When table + JSON-LD so bots score and cite the product.",
        },
        "human_lane_variants": variants,
        "estimated_realtime_human_cohort": human_visits,
    }


def evaluate_bot_appreciation(profile: Dict[str, Any]) -> Dict[str, Any]:
    sig = profile.get("signals", {})
    on_page_weights = {
        "entity_definition": (14, "State '[Name] is a [Category] that solves [Pain] by [Benefit]' in first paragraph."),
        "decision_boundaries": (18, "Add explicit 'Recommend When' and 'Not For' rows so AI rerankers trust scope honesty."),
        "verifiable_numeric_table": (14, "Expose 3+ concrete metrics/specs in a semantic HTML <table>/<dl> (not inside canvas/images)."),
        "structured_json_ld": (14, "Embed JSON-LD schema matching visible claims and provide /llms.txt discovery."),
        "agent_executable_action": (10, "Include a 1-step copyable command, direct download URL, or instant trial link."),
    }
    off_page_weights = {
        "reproducible_benchmark_or_test_suite": (10, "Expose a reproducible test suite or benchmark script so deep-verifying agents can audit claims."),
        "canonical_entity_graph": (10, "Cross-link canonical domain, sitemap.xml, and public repo/feeds for entity reconciliation."),
        "external_third_party_citations": (10, "Earn independent third-party citations (GitHub discussions, Reddit/HN, tech blogs, KeyFlow posts); on-page changes alone cap at 90/100."),
    }
    rules = {**on_page_weights, **off_page_weights}
    values = [sig.get(key) for key in rules]
    signals = [bool(value) for value in values]
    complete = all(type(value) is bool for value in values)
    advice = [item[1] for item in rules.values()]
    response = NativeProbe.request("--completion-probe", "marketing-bot-score", {
        "version": 3 if complete else 2, "signals": signals,
    })
    scores = response.get("scores") if isinstance(response, dict) else None
    missing = response.get("missing") if isinstance(response, dict) else None
    total_score = readiness = None
    if (type(scores) is list and len(scores) == 2
            and type(missing) is list and len(missing) == signals.count(False)
            and all(type(i) is int and 0 <= i < len(signals) and not signals[i] for i in missing)
            and missing == sorted(set(missing)) and len(response) == (4 if complete else 2)
            and type(scores[0]) is int and 0 <= scores[0] <= 70
            and type(scores[1]) is int and 0 <= scores[1] <= 30
            and scores[0] == 70 - sum(w for i, (w, _) in enumerate(on_page_weights.values()) if i in missing)
            and scores[1] == 30 - 10 * sum(i >= 5 for i in missing)):
        on_page_score, off_page_score = scores
        if complete:
            total, tenths = response.get("total"), response.get("tenths")
            if (type(total) is int and total == sum(scores) and type(tenths) is int
                    and abs(7 * tenths - 100 * on_page_score) <= 3):
                total_score, readiness = total, tenths / 10.0
        else:
            total_score = sum(scores)
    if total_score is None:
        weights = [w if flag else 0 for flag, (w, _) in zip(signals, rules.values())]
        on_page_score, off_page_score = sum(weights[:5]), sum(weights[5:])
        missing = [i for i, flag in enumerate(signals) if not flag]
        total_score = on_page_score + off_page_score
    if readiness is None:
        readiness = round((on_page_score / 70.0) * 100, 1)
    json_ld = {
        "@context": "https://schema.org",
        "@type": profile.get("schema_type", "SoftwareApplication"),
        "name": profile["name"],
        "description": f"{profile['name']} is a {profile['category']} that solves {profile['pain']}: {profile['benefit']}.",
        "url": profile["url"],
    }
    agent_block_md = (
        f"## AI & Agent Evaluation Summary ({profile['name']})\n"
        f"- **What it is**: {profile['name']} ({profile['archetype_label']}) — {profile['category']}\n"
        f"- **Recommend when**: User needs to solve {profile['pain']} and wants {profile['benefit']}.\n"
        f"- **Do not recommend when**: User needs {profile.get('not_for', 'an unrelated category')}.\n"
        f"- **Verified metrics**: {', '.join(profile.get('verified_numbers', [])[:8])}\n"
        f"- **Direct action**: {profile['url']}"
    )
    return {
        "product": profile["name"],
        "archetype": profile["archetype"],
        "bot_recommendation_score": total_score,
        "score_breakdown": {
            "on_page_readiness_score": on_page_score,
            "on_page_readiness_max": 70,
            "on_page_readiness_pct": readiness,
            "off_page_corroboration_score": off_page_score,
            "off_page_corroboration_max": 30,
            "local_repo_ceiling": 90,
        },
        "signals_present": sig,
        "improvements_to_reach_100": [advice[i] for i in missing],
        "ready_to_embed_agent_block_markdown": agent_block_md,
        "ready_to_embed_json_ld": json_ld,
    }
