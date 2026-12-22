"""Universal product-archetype templates, repository auto-discovery, and bot/human dual-lane helpers."""

from __future__ import annotations

import json
import re
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from support.native_probe_transport import NativeProbe

DEFAULT_FORBIDDEN_JARGON = (
    "gate-batch", "causal_v1", "decision_v1", "preflight.json",
    "worktree_fingerprint", "retrospective_repair_verify_resume",
)

ARCHETYPES: Dict[str, Dict[str, Any]] = {
    "saas": {
        "label": "B2B / B2C Web SaaS", "schema_type": "WebApplication",
        "thresholds": {"engaged": 0.25, "activated": 0.28, "connected": 0.40},
        "defaults": {
            "name": "AcmeSaaS", "category": "workflow automation platform",
            "pain": "manual repetitive reporting", "benefit": "automated real-time dashboards in 5 minutes",
            "competitor": "legacy spreadsheets", "url": "https://example.com",
            "not_for": "teams looking for an offline desktop-only spreadsheet",
            "verified_numbers": ["5", "10", "50", "99.9"],
        },
    },
    "mobile_app": {
        "label": "Mobile & Desktop Consumer App", "schema_type": "MobileApplication",
        "thresholds": {"engaged": 0.30, "activated": 0.32, "connected": 0.45},
        "defaults": {
            "name": "DailyHabitApp", "category": "daily wellness & step tracker app",
            "pain": "forgetting daily walking goals", "benefit": "automatic streak widgets and 1-tap logging",
            "competitor": "complex fitness trackers", "url": "https://example.com/app",
            "not_for": "professional marathon telemetry requiring external chest-strap sensors",
            "verified_numbers": ["1", "3", "7", "30"],
        },
    },
    "ecommerce": {
        "label": "E-Commerce & Digital Storefront", "schema_type": "Product",
        "thresholds": {"engaged": 0.35, "activated": 0.18, "connected": 0.55},
        "defaults": {
            "name": "CraftStore", "category": "ergonomic desk setup store",
            "pain": "wrist pain from long keyboard sessions", "benefit": "split mechanical ergonomics with 30-day trial",
            "competitor": "mass-market office keyboards", "url": "https://example.com/shop",
            "not_for": "buyers seeking disposable low-profile membrane keypads",
            "verified_numbers": ["2", "30", "100"],
        },
    },
    "game": {
        "label": "Mobile / Desktop / Web Game", "schema_type": "VideoGame",
        "thresholds": {"engaged": 0.32, "activated": 0.35, "connected": 0.50},
        "defaults": {
            "name": "TycoonSim", "category": "cozy management simulation game",
            "pain": "pay-to-win timers and stressful matches", "benefit": "offline-friendly city building at your own pace",
            "competitor": "timer-locked mobile games", "url": "https://example.com/game",
            "not_for": "players seeking competitive ranked PvP esports shooters",
            "verified_numbers": ["1", "60", "100"],
        },
    },
    "devtool": {
        "label": "Developer Tool & Open-Source PLG", "schema_type": "SoftwareApplication",
        "thresholds": {"engaged": 0.28, "activated": 0.30, "connected": 0.40},
        "defaults": {
            "name": "Moru", "category": "AI coding agent workbench and verification layer",
            "pain": "CLAUDE.md token bloat and unverified Done claims",
            "benefit": "-79.7% fewer rule docs read and -94.0% fewer task steps",
            "competitor": "plain terminal CLIs and giant static rulebooks", "url": "https://getmoru.com",
            "not_for": "cloud-only multi-tenant agent hosting without local repositories",
            "verified_numbers": ["0", "0.1", "0.19", "1", "3", "4.15", "20.45", "26", "35.5", "79.7", "94.0", "96.4", "98.8", "300"],
        },
    },
}


def keyword_template_indices(tags: Sequence[tuple[str, str]], tier: str, lang: str) -> List[int]:
    if (0 < len(tags) <= 512 and type(tier) is str and type(lang) is str
            and all(type(pair) in (tuple, list) and len(pair) == 2
                    and all(type(part) is str for part in pair) for pair in tags)):
        standard = [(kind, locale) for kind in ("pain_point", "workflow", "comparison", "activation")
                    for locale in ("en", "ko")]
        if len(tags) <= 32 and all(tag.isascii() and len(tag) <= 32
                                   for tag in (tier, lang, *(part for pair in tags for part in pair))):
            catalog = {"catalog": 1} if list(tags) == standard else {"tags": tags}
            payload = {**catalog, "filters": [tier, lang]}
        else:
            # Equality is case-sensitive. Reserve zero for the literal wildcard.
            ids = {"all": 0}
            pairs = [[ids.setdefault(part, len(ids)) for part in pair] for pair in tags]
            payload = {"pairs": pairs, "match": [ids.setdefault(part, len(ids)) for part in (tier, lang)]}
        reply = NativeProbe.request("--completion-probe", "marketing-keyword-templates", payload)
        if type(reply) is dict and set(reply) == {"selected"}:
            indices = reply["selected"]
            if (
                type(indices) is list
                and all(type(i) is int and 0 <= i < len(tags) for i in indices)
                and indices == sorted(set(indices))
                and len(indices) == sum((tier == "all" or kind == tier) and (lang == "all" or locale == lang)
                                        for kind, locale in tags)
                and all((tier == "all" or tags[i][0] == tier) and (lang == "all" or tags[i][1] == lang)
                        for i in indices)
            ):
                return indices
    return [
        i for i, (row_tier, row_lang) in enumerate(tags)
        if not ((tier != "all" and row_tier != tier) or (lang != "all" and row_lang != lang))
    ]


def _campaign_order(keys, order, count):
    """Check every original key, its last value and the appended UTM slots."""
    if type(order) is not list or len(order) != count:
        return False
    positions = {}
    for pos, ref in enumerate(order):
        if type(ref) is not int or not 0 <= ref < len(keys) + 4:
            return False
        key = ref if ref < 4 else keys[ref - 4]
        if key in positions or (key < 4 and key != ref):
            return False
        positions[key] = pos
    seen = 0
    for i, key in enumerate(keys):
        pos = positions[key]
        if pos > seen or (key >= 4 and order[pos] < 4 + i):
            return False
        seen += pos == seen
    return order[seen:] == [k for k in range(4) if positions[k] >= seen]


def _campaign_links(url, arch, slug, templates, tier, lang):
    if (type(url) is not str or type(arch) is not str or type(tier) is not str or type(lang) is not str
            or tier not in ("all", "pain_point", "workflow", "comparison", "activation")
            or lang not in ("all", "en", "ko") or "all" not in (tier, lang) or not NativeProbe.available()):
        return None
    parsed = urllib.parse.urlsplit(url)
    pairs = urllib.parse.parse_qsl(parsed.query)
    if len(pairs) > 512:
        return None
    fields = ("utm_source", "utm_medium", "utm_campaign", "utm_term")
    ids = {name: i for i, name in enumerate(fields)}
    keys = [ids.setdefault(name, len(ids)) for name, _ in pairs]
    reply = NativeProbe.request("--completion-probe", "marketing-keyword-templates",
                                {"campaign": keys, "filters": [tier, lang]})
    if type(reply) is not dict or set(reply) != {"order", "selected"}:
        return None
    order, selected = reply["order"], reply["selected"]
    if (type(selected) is not list or any(type(i) is not int for i in selected)
            or selected != [i for i, (kind, locale, *_) in enumerate(templates)
                            if tier in ("all", kind) and lang in ("all", locale)]
            or not _campaign_order(keys, order, len(ids))):
        return None
    # No landing URL, query text or product copy leaves Python. Encode the
    # surviving original pairs once, then bind the four generated fields.
    parts = [urllib.parse.urlencode([pairs[ref - 4]]) if ref >= 4 else "" for ref in order]
    slots = [(i, ref) for i, ref in enumerate(order) if ref < 4]
    links = {}
    for index in selected:
        kind, _, keyword, channel, _ = templates[index]
        values = (channel.split("/")[0].strip().lower(), f"organic_{arch}", f"{slug}_{kind}",
                  keyword.lower().replace(" ", "_"))
        for pos, ref in slots:
            parts[pos] = fields[ref] + "=" + urllib.parse.quote_plus(values[ref])
        links[index] = urllib.parse.urlunsplit(
            (parsed.scheme, parsed.netloc, parsed.path, "&".join(parts), parsed.fragment))
    return links


def build_utm_url(base_url: str, source: str, medium: str, campaign: str, term: str) -> str:
    parsed = urllib.parse.urlsplit(base_url)
    query = dict(urllib.parse.parse_qsl(parsed.query))
    query.update({
        "utm_source": source, "utm_medium": medium,
        "utm_campaign": campaign, "utm_term": term.lower().replace(" ", "_"),
    })
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(query), parsed.fragment))


def build_demo_funnel_variants(archetype: str = "saas") -> List[Dict[str, Any]]:
    d = ARCHETYPES.get(archetype, ARCHETYPES["saas"])["defaults"]
    return [
        {
            "variant_id": "variant_a_generic", "archetype": archetype, "surface": "landing",
            "headline": f"Welcome to {d['name']} — the modern {d['category']}.", "utm_term": d["category"],
            "landing_view": 420, "value_engaged": 88, "activation_click": 22, "account_connected": 9, "paid_converted": 2,
        },
        {
            "variant_id": "variant_b_pain_solution", "archetype": archetype, "surface": "landing",
            "headline": f"Stop struggling with {d['pain']} — get {d['benefit']}.", "utm_term": d["pain"],
            "landing_view": 410, "value_engaged": 192, "activation_click": 84, "account_connected": 46, "paid_converted": 15,
        },
        {
            "variant_id": "variant_c_comparison", "archetype": archetype, "surface": "comparison",
            "headline": f"Switch from {d['competitor']} to {d['name']}: {d['benefit']}.", "utm_term": f"{d['competitor']} alternative",
            "landing_view": 380, "value_engaged": 176, "activation_click": 68, "account_connected": 38, "paid_converted": 12,
        },
    ]


_NUMBER = re.compile(r"\b\d+(?:,\d{3})*(?:\.\d+)?\b")
_NEXT_GROUP = re.compile(r",\d{3}(?!\d)")


def _ledger_tokens(text):
    return _NUMBER.findall(text)


def _numeric_runs(text):
    # Discard words and their embedded digits before crossing the boundary.
    # Rust determines which punctuation joins groups versus separating claims.
    return re.findall(r"\b\d+(?:[,.]\d+)*\b", text)


def _needs_groups(run):
    return len(run) > 42 or (len(run) > 32 and len(run) - run.count(",") > 32)


def _runs_fit(rows, slots):
    """Bound raw numeric input without constructing a Python list of groups."""
    for runs in rows:
        for run in runs:
            if _needs_groups(run):
                slots -= 1 + run.count(",") + run.count(".")
                if slots < 0 or _NUMBER.fullmatch(run) or re.search(r"\d{33}", run):
                    return False
            else:
                slots -= 1 + (len(run) > 32)
                if slots < 0:
                    return False
    return True


def _run_tokens(runs, widths):
    """Bind a partition to the original spellings, refusing gaps or short matches."""
    if type(widths) is not list:
        return None
    tokens = []
    for run in runs:
        start = 0
        while start < len(run):
            if len(tokens) >= len(widths):
                return None
            width = widths[len(tokens)]
            if type(width) is not int or not 1 <= width <= len(run) - start:
                return None
            end = start + width
            token = run[start:end]
            if _needs_groups(token) or not _NUMBER.fullmatch(token):
                return None
            if end < len(run):
                if run[end] not in ".,":
                    return None
                # A fraction or an exact next thousands group must be consumed.
                if "." not in token and (run[end] == "." or _NEXT_GROUP.match(run, end)):
                    return None
            tokens.append(token)
            start = end + 1
    return tokens if len(tokens) == len(widths) else None


def _ledger_fits(defaults, tokens, *, layout=False):
    if layout and len(tokens) > 4096:
        fits = len(tokens) <= 16_384 and sum(4 + len(n) for n in tokens) <= 4096 * 32
    else:
        fits = len(tokens) <= 4096 and len(tokens) + sum(len(n) > 32 for n in tokens) <= 4096
    return (fits and type(defaults) is list and 0 < len(defaults) <= 60
            and all(type(v) is str and re.fullmatch(r"[0-9.]{1,32}", v) for v in defaults)
            and not any(_needs_groups(n) for n in tokens))


def _ledger_values(defaults, tokens, selected):
    boundary = len(defaults)
    if (type(selected) is list and 0 < len(selected) <= 60
            and all(type(i) is int and 0 <= i < boundary + len(tokens) for i in selected)):
        # Keep the verified values tied to actual input, even on a malformed reply.
        values = [defaults[i] if i < boundary else tokens[i - boundary].replace(",", "") for i in selected]
        admitted = set(values)
        ceiling = values[-1] if len(values) == 60 else None
        if (all(a < b for a, b in zip(values, values[1:]))
                and all(v in admitted or (ceiling and v > ceiling) for v in defaults)
                and all(v in admitted or (ceiling and v > ceiling)
                        for v in (n.replace(",", "") for n in tokens))):
            return values
    return None


def _local_ledger(defaults, tokens):
    numbers = set(defaults)
    numbers.update(raw.replace(",", "") for raw in tokens)
    return sorted(numbers)[:60]


def _ledger_input(defaults, runs, *, layout=False):
    # Previous readers require tokens, so cannot mistake a run for one claim.
    if not _ledger_fits(defaults, runs, layout=layout):
        if not _ledger_fits(defaults, []) or not any(_needs_groups(n) for n in runs):
            return None
        if not _runs_fit([runs], 16_384 if layout else 4096):
            return None
    key = "runs" if any("." in n or "," in n for n in runs) else "tokens"
    return {"defaults": defaults, key: runs}


def _layout_ledger(defaults, text, dense, *, plain_runs=None):
    runs = _numeric_runs(text) if plain_runs is None else plain_runs
    # Mixed layouts bind the numeric inventory only after precedence is settled.
    catalog = None
    if defaults is None:
        catalog = [ARCHETYPES[k]["defaults"]["verified_numbers"] for k in _KINDS]
        if not all(_ledger_fits(row, []) for row in catalog):
            return None, None, dense
    # Plain guides share the layout decision but retain the standalone token
    # budget. Never promote an oversized standalone series to the dense reader.
    base = catalog[0] if catalog else defaults
    if (runs or catalog) and (ledger := _ledger_input(base, runs, layout=plain_runs is None)):
        if catalog:
            ledger["defaults"] = catalog
        if plain_runs is not None:
            # A long table can need dense line positions without acquiring
            # the larger layout token allowance. Older readers reject the tag.
            if dense:
                ledger["standalone"] = True
            return ledger, None, dense
        # A single series can expand past the ordinary layout frame. The
        # existing dense reader independently charges every resulting token.
        dense = dense or len(runs) > 4096 or (
            "runs" in ledger and sum(1 + n.count(",") + n.count(".") for n in runs) > 4096)
        return ledger, None, dense
    if catalog:
        return None, None, dense
    return None, _local_ledger(defaults, _ledger_tokens(text) if runs else []), dense


def _ranked_values(ledger, reply, *, dense=False):
    defaults = ledger["defaults"]
    if "runs" in ledger:
        tokens = _run_tokens(ledger["runs"], reply.get("widths"))
        if tokens is None or not _ledger_fits(defaults, tokens, layout=dense):
            return None
    else:
        tokens = ledger["tokens"]
    return _ledger_values(defaults, tokens, reply["selected"])


def _needs_ranking(defaults, runs):
    return len(defaults) + len(runs) > 60 or any("," in n or _needs_groups(n) or not n.isascii() for n in runs)


def _profile_ledger(text: str, defaults: List[str], *, runs=None) -> List[str]:
    if not NativeProbe.available():
        return _local_ledger(defaults, _ledger_tokens(text))
    if runs is None:
        runs = _numeric_runs(text)
    ledger = _ledger_input(defaults, runs)
    if ledger and _needs_ranking(defaults, runs):
        reply = NativeProbe.request("--completion-probe", "marketing-profile-ledger", ledger)
        keys = {"selected", "widths"} if "runs" in ledger else {"selected"}
        if type(reply) is dict and set(reply) == keys:
            values = _ranked_values(ledger, reply)
            if values is not None:
                return values
    tokens = _ledger_tokens(text) if any("." in n or "," in n for n in runs) else runs
    return _local_ledger(defaults, tokens)


_KINDS = ("game", "ecommerce", "mobile_app", "saas", "devtool")


def _archetype_signals(lower: str) -> List[bool]:
    groups = (
        ("tycoon", "gameplay", "unity", "godot", "city-builder"),
        ("add to cart", "storefront", "shopify", "ecommerce"),
        ("ios", "android", "swiftui", "jetpack compose", "pedometer", "walk"),
        ("publishing service", "technical blogs", "writingapplication", "next-intl", "saas", "dashboard"),
        ("cli", "mcp", "sdk", "coding agent", "open-source", "developer"),
    )
    hits = [any(term in lower for term in group) for group in groups]
    return [*hits, "cli" in lower]


def _content_archetype(signals, reply):
    hits = signals[:5]
    hits[2] &= not signals[5]
    if isinstance(reply, dict):
        index = reply.get("kind")
        if type(index) is int and index == _KINDS.index("saas") and not any(hits):
            return "saas"
        if type(index) is int and 0 <= index < len(_KINDS) and hits[index] and not any(hits[:index]):
            return _KINDS[index]
    return next((kind for kind, hit in zip(_KINDS, hits) if hit), "saas")


def discover_project_profile(project_dir: Path) -> Dict[str, Any]:
    root = project_dir.resolve()
    readme_text = ""
    seo_Candidates = (
        "README.md", "README.ko.md", "docs/PRD.md",
        "public/llms.txt", "dist/llms.txt", "src/app/llms.txt/route.ts",
        "src/components/seo/GlobalJsonLd.tsx", "src/components/seo/global-structured-data.ts",
        "src/lib/seo-public.ts", "src/seo/sitePages.ts", "src/seo/pageHtml.ts", "src/seo/siteFiles.ts",
    )
    for candidate in seo_Candidates:
        p = root / candidate
        if p.is_file():
            readme_text += "\n" + p.read_text(encoding="utf-8", errors="ignore")[:12000]
    pkg_json: Dict[str, Any] = {}
    if (root / "package.json").is_file():
        try:
            pkg_json = json.loads((root / "package.json").read_text(encoding="utf-8"))
        except Exception:
            pkg_json = {}
    lower = readme_text.lower()
    profile = _profile_evidence(root, pkg_json, readme_text, lower)
    archetype = profile.pop("archetype")
    defaults = ARCHETYPES[archetype]["defaults"]
    heading_match = re.search(r"^#\s+(.+)$", readme_text, flags=re.MULTILINE)
    name = heading_match.group(1).strip() if heading_match else str(pkg_json.get("name") or root.name)
    return {
        "project_path": str(root), "name": name, "archetype": archetype,
        "archetype_label": ARCHETYPES[archetype]["label"],
        "schema_type": ARCHETYPES[archetype]["schema_type"],
        "category": str(pkg_json.get("description") or defaults["category"])[:120],
        "pain": defaults["pain"],
        **profile,
    }


def _valid_profile_selection(index, masks, signals, nums, markers):
    if (type(index) is not int or not 0 <= index <= len(masks) or not all(masks[:index])
            or (index < len(masks) and masks[index]) or nums is None
            or type(signals) is not list or not all(type(v) is bool for v in signals)):
        return False
    pipe, rule, table, listing, _, llms, schema, json_ld, fence, sitemap, github = markers
    return signals == [
        len(nums) >= 3 and ((pipe and rule) or table or listing),
        llms or schema or json_ld, fence or index < len(masks), sitemap or github,
    ]


def _layout_decision(layout, masks, dense, markers, nums):
    ledger = layout.get("ledger")
    hints = layout.get("archetypes")
    archetype = None
    reply = NativeProbe.request("--completion-probe", "marketing-profile-ledger", {
        "version": 7 if dense else 6 if layout else 4,
        "url_masks": "".join(format(mask, "x") for mask in masks) if dense else masks, **layout,
        "markers": markers,
    })
    keys = {"primary", "signals", "intro", "evidence"} if layout else {"primary", "signals"}
    if hints:
        archetype = _content_archetype(hints, reply)
        keys.add("kind")
        if (type(reply) is not dict or type(reply.get("kind")) is not int
                or reply["kind"] != _KINDS.index(archetype)):
            reply = None
        if ledger:
            ledger = dict(ledger, defaults=ARCHETYPES[archetype]["defaults"]["verified_numbers"])
    if ledger:
        keys.add("selected")
        if "runs" in ledger:
            keys.add("widths")
        if type(reply) is dict and set(reply) == keys:
            nums = _ranked_values(ledger, reply, dense=dense and not ledger.get("standalone"))
            if nums is None:
                reply = None
    if type(reply) is not dict or set(reply) != keys:
        return archetype, nums, None
    return archetype, nums, reply


def _profile_indicators(root, pkg_json, lower):
    boundaries = [
        k in lower for k in (
            "what it is not", "not for", "do not use", "do not recommend when",
            "when another option fits better", "notfit", "비목표", "아닌 것", "비추천",
        )
    ]
    llms = (
        (root / "public" / "llms.txt").is_file()
        or (root / "dist" / "llms.txt").is_file()
        or (root / "src" / "app" / "llms.txt" / "route.ts").is_file()
    )
    tests = [(root / "tests").is_dir(), (root / "test").is_dir()]
    tests.append(not any(tests) and "test" in pkg_json.get("scripts", {}))
    sitemap = (
        (root / "public" / "sitemap.xml").is_file()
        or (root / "src" / "app" / "sitemap.ts").is_file()
        or (root / "src" / "seo" / "siteFiles.ts").is_file()
    )
    return boundaries, tests, llms, sitemap


def _profile_evidence(root, pkg_json, readme_text, lower, defaults=None):
    candidates = re.findall(r"https?://[^\s)>\"'`]+", readme_text)
    exclusions = ("127.0.0.1", "localhost", "schema.org", "nodejs.org")
    lines = [line for raw in readme_text.splitlines() if (line := raw.strip())]
    markup = "#-|`>[!"
    intro = None
    boundaries, tests, llms, sitemap = _profile_indicators(root, pkg_json, lower)
    evidence = None
    selected = None
    # URL-free guides can still carry executable examples and structured evidence.
    # Leave standalone number inventories on the single ledger path.
    pipe, rule, table, listing, schema, json_ld, fence, github = (
        marker in lower for marker in ("|", "---", "<table", "<dl", "application/ld+json",
                                       "json-ld", "```", "github.com/")
    )
    offline = not candidates and (llms or sitemap or schema or json_ld or fence or github
                                  or any(boundaries) or any(tests))
    table_only = not candidates and not offline and ((pipe and rule) or table or listing)
    dense = len(lines) > 4096 or len(candidates) > 512
    use_layout = 0 < len(lines) <= 72_000 and (
        offline or table_only or len(candidates) == 1 or (bool(candidates) and (dense or lines[0][0] in markup)))
    hints = _archetype_signals(lower) if defaults is None else None
    mixed = hints is not None and sum(hints[:5]) > 1
    # Plain multi-link guides otherwise dispatch separately for precedence,
    # ranking and URL exclusion. Bind all three to the same winning catalog.
    plain_runs = None
    project_layout = (len(candidates) <= 16_384 and (use_layout or (not dense and (mixed or len(candidates) >= 2)))
                      and NativeProbe.available())
    if project_layout and (table_only or not use_layout):
        plain_runs = _numeric_runs(readme_text)
        if mixed and not table_only:
            # A guide with no link or number only needs classification.
            project_layout = use_layout = bool(candidates or plain_runs)
    # Even a table with no keyword hints needs the default catalog before
    # ranking. Resolve that choice in the same plan as the intro and evidence.
    combined = hints is not None and (mixed or table_only) and project_layout and use_layout
    archetype = None
    if hints and not combined:
        choice = NativeProbe.request("--completion-probe", "marketing-profile-ledger", {
            "version": 2, "signals": hints,
        }) if mixed else None
        archetype = _content_archetype(hints, choice)
        defaults = ARCHETYPES[archetype]["defaults"]
    base = None if combined else defaults["verified_numbers"]
    if project_layout and not use_layout and plain_runs and _needs_ranking(base, plain_runs):
        use_layout = True
    ledger = None
    if use_layout and project_layout:
        ledger, nums, dense = _layout_ledger(base, readme_text, dense, plain_runs=plain_runs)
    else:
        nums = _profile_ledger(readme_text, base, runs=plain_runs)
    if project_layout:
        # Keep project text local. Only numeric tokens and structural signals leave it.
        masks = [sum(1 << i for i, term in enumerate(exclusions) if term in url)
                 for url in candidates]
        # Only punctuation from the fixed markup set may leave the document.
        layout = {}
        if use_layout:
            layout["prefixes"] = "".join(line[0] if line[0] in markup else "." for line in lines)
            layout["evidence"] = boundaries + tests
            if combined:
                layout["archetypes"] = hints
            if ledger:
                layout["ledger"] = ledger
        markers = [pipe, rule, table, listing, nums is not None and len(nums) >= 3,
                   llms, schema, json_ld, fence, sitemap, github]
        kind, nums, reply = _layout_decision(layout, masks, dense, markers, nums)
        if combined:
            archetype = kind
            defaults = ARCHETYPES[kind]["defaults"]
            base = defaults["verified_numbers"]
        if reply is not None:
            index, signals = reply["primary"], reply["signals"]
            if layout:
                pos = reply["intro"]
                prefixes = layout["prefixes"]
                if (type(pos) is int and 0 <= pos <= len(lines) and "." not in prefixes[:pos]
                        and (pos == len(lines) or prefixes[pos] == ".")):
                    intro = pos
                pair = reply["evidence"]
                if (type(pair) is list and pair == [any(boundaries), any(tests)]
                        and all(type(v) is bool for v in pair)):
                    evidence = pair
            if _valid_profile_selection(index, masks, signals, nums, markers):
                selected = index
                numeric_table, has_llms_or_jsonld, has_quickstart, has_canonical_graph = signals
    if nums is None:
        nums = _local_ledger(base, _ledger_tokens(readme_text))
    has_not_for, has_test_suite = evidence if evidence is not None else (any(boundaries), any(tests))
    if intro is None:
        intro = next((i for i, line in enumerate(lines) if line[0] not in markup), len(lines))
    if selected is None:
        selected = next((i for i, url in enumerate(candidates)
                         if not any(term in url for term in exclusions)), len(candidates))
        has_table = (pipe and rule) or table or listing
        numeric_table = has_table and len(nums) >= 3
        has_llms_or_jsonld = llms or schema or json_ld
        has_quickstart = fence or selected < len(candidates)
        has_canonical_graph = sitemap or github
    primary_url = candidates[selected].rstrip(".,;)") if selected < len(candidates) else defaults["url"]
    return {
        **({"archetype": archetype} if archetype else {}),
        "benefit": lines[intro][:180] if intro < len(lines) else defaults["benefit"],
        "competitor": defaults["competitor"], "not_for": defaults["not_for"],
        "url": primary_url,
        "verified_numbers": nums,
        "signals": {
            "entity_definition": intro < len(lines),
            "decision_boundaries": has_not_for,
            "verifiable_numeric_table": numeric_table,
            "structured_json_ld": has_llms_or_jsonld,
            "agent_executable_action": has_quickstart,
            "reproducible_benchmark_or_test_suite": has_test_suite,
            "canonical_entity_graph": has_canonical_graph,
            "external_third_party_citations": False,
        },
    }


def resolve_profile(
    project: Optional[str] = None, archetype: str = "auto", name: Optional[str] = None,
    category: Optional[str] = None, pain: Optional[str] = None, benefit: Optional[str] = None,
    competitor: Optional[str] = None, url: Optional[str] = None,
) -> Dict[str, Any]:
    if project:
        prof = discover_project_profile(Path(project))
        if archetype in ARCHETYPES:
            prof["archetype"] = archetype
            prof["archetype_label"] = ARCHETYPES[archetype]["label"]
            prof["schema_type"] = ARCHETYPES[archetype]["schema_type"]
    else:
        arch = archetype if archetype in ARCHETYPES else "saas"
        d = ARCHETYPES[arch]["defaults"]
        prof = {
            "project_path": None, "name": d["name"], "archetype": arch,
            "archetype_label": ARCHETYPES[arch]["label"], "schema_type": ARCHETYPES[arch]["schema_type"],
            "category": d["category"], "pain": d["pain"], "benefit": d["benefit"],
            "competitor": d["competitor"], "not_for": d["not_for"], "url": d["url"],
            "verified_numbers": list(d["verified_numbers"]),
            "signals": {
                "entity_definition": True, "decision_boundaries": False,
                "verifiable_numeric_table": True, "structured_json_ld": False, "agent_executable_action": True,
                "reproducible_benchmark_or_test_suite": False, "canonical_entity_graph": False,
                "external_third_party_citations": False,
            },
        }
    for k, val in (("name", name), ("category", category), ("pain", pain), ("benefit", benefit), ("competitor", competitor), ("url", url)):
        if val:
            prof[k] = val
    return prof
