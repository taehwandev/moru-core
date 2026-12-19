"""Dual-lane bot/human traffic separation and Bot Appreciation / Recommendation audit."""

from __future__ import annotations

import math
from typing import Any, Callable, Dict, List, Sequence

from support.native_probe_transport import NativeProbe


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
    if type(raw_visits) is int and 0 <= raw_visits <= 2**53:
        payload = {"traffic": raw_visits}
        if (type(human_variants) in (list, tuple) and 0 < len(human_variants) <= 512
                and all(type(v) is dict for v in human_variants)):
            cohorts = [[v.get("landing_view", 0), v.get("activation_click", 0)] for v in human_variants]
            if all(type(n) is int and 0 <= n <= 2**53 for row in cohorts for n in row):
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
                if type(candidate) is int and 0 <= candidate <= raw_visits:
                    distance = abs(raw_visits * clamped_share - candidate)
                    if distance < 0.5 or (distance == 0.5 and candidate % 2 == 0):
                        bot_visits = candidate
            if bot_visits is None:
                projection = None
        if "cohorts" in payload and type(projection) is dict and set(projection) == {"humans", "stages", "apparent"}:
            projection = projection.copy()
            pair = projection.pop("apparent")
            if (type(pair) is list and len(pair) == 2
                    and all(type(n) is int and 0 <= n <= 2**53 for n in pair)
                    and pair[1] >= max(1, raw_visits)):
                apparent = pair
    if bot_visits is None:
        bot_visits = int(round(raw_visits * clamped_share))
    stages = projection.get("stages") if type(projection) is dict else None
    if (type(stages) is list and len(stages) == 3 and set(projection) == {"humans", "stages"}
            and type(projection["humans"]) is int and projection["humans"] == max(1, raw_visits - bot_visits)
            and all(type(n) is int for n in stages)
            and bot_visits >= stages[0] >= stages[1] >= stages[2] >= 0):
        human_visits = projection["humans"]
        ingest, verify, referrals = stages
    else:
        human_visits = max(1, raw_visits - bot_visits)
        ingest, verify, referrals = (int(round(bot_visits * rate)) for rate in (0.68, 0.24, 0.012))
    if apparent is None:
        total_activations = sum(int(v.get("activation_click", 0)) for v in human_variants)
        denom = max(1, raw_visits + sum(int(v.get("landing_view", 0)) for v in human_variants))
    else:
        total_activations, denom = apparent
    return {
        "raw_total_visits": raw_visits,
        "bot_share": clamped_share,
        "unfiltered_illusion": {
            "apparent_activation_cvr": round(total_activations / denom, 6),
            "warning": "Mixing bot crawls into human landing_view makes conversion look near 0% and blinds A/B testing.",
        },
        "agent_lane_bot_funnel": {
            "bot_crawl_view": bot_visits,
            "bot_structured_ingest": ingest,
            "bot_deep_verify": verify,
            "ai_referral_human_visits": referrals,
            "policy": "HTTP 200 open access: serve prerendered HTML + Recommend-When table + JSON-LD so bots score and cite the product.",
        },
        "human_lane_variants": allocator(human_variants, archetype=archetype),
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
