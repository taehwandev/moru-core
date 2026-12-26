import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from contextlib import redirect_stdout
from pathlib import Path


def _load_marketing_optimizer():
    script_path = Path(__file__).resolve().parent.parent / "scripts" / "marketing-optimizer.py"
    spec = importlib.util.spec_from_file_location("marketing_optimizer", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class UniversalMarketingOptimizerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_marketing_optimizer()

    def test_preview_with_key_never_calls_provider(self):
        prof = self.mod.resolve_profile(archetype="devtool")
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "synthetic-key"}), \
                patch.object(self.mod, "open_provider_request", side_effect=AssertionError("network")):
            result = self.mod.generate_candidate_variants(prof, "headline", "example-model")
        self.assertEqual(result["source"], "offline_verified_playbook")

    def test_live_request_excludes_private_profile_fields_and_key_from_output(self):
        prof = self.mod.resolve_profile(archetype="devtool")
        prof["project_path"] = "/private/synthetic-project"
        prof["private_notes"] = "synthetic-do-not-transmit"
        response = io.BytesIO(json.dumps({"choices": [{"message": {
            "content": json.dumps({"variants": []}),
        }}]}).encode())
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "synthetic-key"}), \
                patch.object(self.mod, "open_provider_request", return_value=response) as call:
            result = self.mod.generate_candidate_variants(prof, "headline", "example-model", live=True)
        request = call.call_args.args[0]
        self.assertEqual(request.full_url, "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer synthetic-key")
        self.assertNotIn("synthetic-do-not-transmit", request.data.decode())
        self.assertNotIn("/private/synthetic-project", request.data.decode())
        self.assertNotIn("synthetic-key", json.dumps(result))

    def test_supports_all_five_business_archetypes(self):
        for arch in ("saas", "mobile_app", "ecommerce", "game", "devtool"):
            prof = self.mod.resolve_profile(archetype=arch)
            self.assertEqual(prof["archetype"], arch)
            kws = self.mod.generate_keywords_for_profile(prof, lang="ko")
            self.assertEqual(len(kws), 4)
            self.assertTrue(all(r["archetype"] == arch for r in kws))
            self.assertTrue(all(f"utm_medium=organic_{arch}" in r["utm_url"] for r in kws))

    def test_auto_discovers_any_repository_archetype_and_verified_numbers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "README.md").write_text(
                "# WalkMate\n\nA daily iOS and Android pedometer walk app that boosts steps by 42% in 14 days.\n"
                "Visit https://walkmate.example.com\n",
                encoding="utf-8",
            )
            prof = self.mod.resolve_profile(project=str(root))
            self.assertEqual(prof["name"], "WalkMate")
            self.assertEqual(prof["archetype"], "mobile_app")
            self.assertEqual(prof["url"], "https://walkmate.example.com")
            self.assertIn("42", prof["verified_numbers"])
            self.assertIn("14", prof["verified_numbers"])

    def test_seo_url_priority_exclusion_and_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "README.md"
            blocked = "http://127.0.0.1 https://localhost https://schema.org https://nodejs.org\n|---| 1 2 3 JSON-LD"
            for extra in ("", " https://first.example/private., https://second.example"):
                path.write_text(blocked + extra, encoding="utf-8")
                with patch.object(self.mod.NativeProbe, "available", return_value=False):
                    expected = self.mod.resolve_profile(project=tmp)
                self.assertEqual(expected["signals"]["agent_executable_action"], bool(extra))
                if extra:
                    self.assertEqual(expected["url"], "https://first.example/private")
                for index in (4, 0, True, 5, -1, 999, None):
                    reply = {"primary": index, "signals": [True, True, bool(extra), False]}
                    with (patch.object(self.mod.NativeProbe, "available", return_value=True),
                          patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe):
                        self.assertEqual(self.mod.resolve_profile(project=tmp), expected)
                    probe.assert_called_once_with("--completion-probe", "marketing-profile-ledger", {
                        "version": 4, "url_masks": [1, 2, 4, 8] + ([0, 0] if extra else []),
                        "markers": [True, True, False, False, True, False, False, True, False, False, False],
                    })
                for bad in ({"primary": 4}, {"primary": 4, "signals": [False, False, 1, False]}):
                    with (patch.object(self.mod.NativeProbe, "available", return_value=True),
                          patch.object(self.mod.NativeProbe, "request", return_value=bad)):
                        self.assertEqual(self.mod.resolve_profile(project=tmp), expected)

    def test_dense_guide_preserves_first_eligible_url_and_intro_with_stale_signals(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "README.md").write_text("#\n" * 4096 + "Private intro", encoding="utf-8")
            (Path(tmp) / "README.ko.md").write_text("https://localhost\n" * 512 + "https://example.org",
                                                    encoding="utf-8")
            with patch.object(self.mod.NativeProbe, "available", return_value=False):
                expected = self.mod.resolve_profile(project=tmp)
            self.assertEqual(expected["benefit"], "Private intro")
            self.assertEqual(expected["url"], "https://example.org")
            reply = dict(primary=512, intro=4096, signals=[False, False, True, False], evidence=[False, False])
            for result in (reply, dict(reply, signals=[False] * 4), dict(reply, primary=0, intro=1), None):
                with (patch.object(self.mod.NativeProbe, "available", return_value=True),
                      patch.object(self.mod.NativeProbe, "request", return_value=result) as probe):
                    self.assertEqual(self.mod.resolve_profile(project=tmp), expected)
                    packet = probe.call_args.args[-1]
                    self.assertEqual(set(packet), {"version", "markers", "url_masks", "prefixes", "evidence"})
                    self.assertEqual(packet["version"], 7)
                    self.assertEqual(packet["url_masks"], "2" * 512 + "0")
                    self.assertEqual(packet["prefixes"], "#" * 4096 + "." * 514)
                    self.assertNotIn("Private", str(packet))

    def test_seo_intro_skips_markup_without_sending_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "README.md"
            for body in ("", "\n  소개 문장\nSecond"):
                path.write_text("# Private\n- https://example.org\n|table\n`code\n>quote\n[link\n!img" + body,
                                encoding="utf-8")
                with patch.object(self.mod.NativeProbe, "available", return_value=False):
                    expected = self.mod.resolve_profile(project=tmp)
                self.assertEqual(expected["signals"]["entity_definition"], bool(body))
                for pos in (7, 0, True, -1, 8, 999):
                    reply = {"primary": 0, "signals": [False, False, True, False], "intro": pos,
                             "evidence": [False, False]}
                    with (patch.object(self.mod.NativeProbe, "available", return_value=True),
                          patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe):
                        self.assertEqual(self.mod.resolve_profile(project=tmp), expected)
                    payload = probe.call_args.args[-1]
                    self.assertEqual(payload["prefixes"], "#-|`>[!" + (".." if body else ""))
                    self.assertNotIn("Private", str(payload))

    def test_seo_markdown_without_url_keeps_private_boundary_and_test_evidence_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "README.md").write_text("# Private\n비추천", encoding="utf-8")
            (root / "package.json").write_text('{"scripts":{"test":"private"}}')
            with patch.object(self.mod.NativeProbe, "available", return_value=False):
                expected = self.mod.resolve_profile(project=tmp)
            self.assertTrue(expected["signals"]["decision_boundaries"])
            self.assertTrue(expected["signals"]["reproducible_benchmark_or_test_suite"])
            for evidence in ([True, True], [False], [0, False], None):
                reply = {"primary": 0, "signals": [False] * 4, "intro": 1, "evidence": evidence}
                with (patch.object(self.mod.NativeProbe, "available", return_value=True),
                      patch.object(self.mod.NativeProbe, "request", return_value=reply) as send):
                    self.assertEqual(self.mod.resolve_profile(project=tmp), expected)
                payload = send.call_args.args[-1]
                self.assertEqual(payload["version"], 6)
                self.assertEqual(payload["evidence"], [False] * 8 + [True, False, False, True])
                self.assertNotIn("private", str(payload).lower())

    def test_offline_seo_guide_combines_table_schema_and_code_without_urls(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "README.md").write_text(
                "Private guide\n|---| 9 ٣ 42\n```json-ld\n```", encoding="utf-8")
            with patch.object(self.mod.NativeProbe, "available", return_value=False):
                expected = self.mod.resolve_profile(project=tmp)
            defaults = self.mod.ARCHETYPES[expected["archetype"]]["defaults"]["verified_numbers"]
            values = defaults + ["9", "٣", "42"]
            selected = [values.index(n) for n in expected["verified_numbers"]]
            reply = dict(primary=0, intro=0, evidence=[False, False], signals=[True, True, True, False],
                         selected=selected)
            for response in (reply, dict(reply, selected=[]), None):
                with (patch.object(self.mod.NativeProbe, "available", return_value=True),
                      patch.object(self.mod.NativeProbe, "request", return_value=response) as send):
                    self.assertEqual(self.mod.resolve_profile(project=tmp), expected)
                    send.assert_called_once()
                    payload = send.call_args.args[-1]
                    self.assertEqual(payload["url_masks"], [])
                    self.assertEqual(payload["prefixes"], ".|``")
                    self.assertNotIn("Private", str(payload))

    def test_dense_layout_ranks_unicode_grouped_tokens_after_the_original_limit(self):
        from support.marketing_catalog import _ledger_fits
        with tempfile.TemporaryDirectory() as tmp:
            tokens = ["7"] * 4096 + ["١,٢٣٤", "١٢٣٤"]
            (Path(tmp) / "README.md").write_text("# Private\n|---| " + " ".join(tokens) + "\nhttps://example.org",
                                                 encoding="utf-8")
            with patch.object(self.mod.NativeProbe, "available", return_value=False):
                expected = self.mod.resolve_profile(project=tmp)
            base = self.mod.ARCHETYPES[expected["archetype"]]["defaults"]["verified_numbers"]
            values = base + [n.replace(",", "") for n in tokens]
            selected = [values.index(n) for n in expected["verified_numbers"]]
            reply = dict(primary=0, intro=2, evidence=[False, False], signals=[True, False, True, False],
                         selected=selected, widths=list(map(len, tokens)))
            for result in (reply, dict(reply, selected=selected[:-1]), None):
                with (patch.object(self.mod.NativeProbe, "available", return_value=True),
                      patch.object(self.mod.NativeProbe, "request", return_value=result) as send):
                    self.assertEqual(self.mod.resolve_profile(project=tmp), expected)
                    send.assert_called_once()
                    data = send.call_args.args[-1]
                    self.assertEqual(set(data), {"version", "markers", "url_masks", "prefixes", "evidence", "ledger"})
                    self.assertEqual((data["version"], data["url_masks"]), (7, "0"))
                    self.assertEqual(data["ledger"]["runs"], tokens)
            self.assertFalse(_ledger_fits(base, tokens))
            self.assertTrue(_ledger_fits(base, ["7777"] * 16384, layout=True))
            self.assertFalse(_ledger_fits(base, ["7777"] * 16383 + ["1,234"], layout=True))
            self.assertFalse(_ledger_fits(base, ["1"] * 16385, layout=True))

    def test_markdown_numeric_table_uses_single_ranked_projection_or_local_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "README.md").write_text(
                "# Private\n|---| 1,234 1234 ٣ 7\nhttps://example.org", encoding="utf-8")
            with patch.object(self.mod.NativeProbe, "available", return_value=False):
                expected = self.mod.resolve_profile(project=tmp)
            base = self.mod.ARCHETYPES[expected["archetype"]]["defaults"]["verified_numbers"]
            tokens = ["1,234", "1234", "٣", "7"]
            values = base + ["1234", "1234", "٣", "7"]
            selected = [values.index(n) for n in expected["verified_numbers"]]
            reply = dict(primary=0, intro=2, evidence=[False, False], signals=[True, False, True, False],
                         selected=selected, widths=list(map(len, tokens)))
            for response in (reply, dict(reply, selected=[0], signals=[False] * 4), None):
                with (patch.object(self.mod.NativeProbe, "available", return_value=True),
                      patch.object(self.mod.NativeProbe, "request", return_value=response) as send):
                    self.assertEqual(self.mod.resolve_profile(project=tmp), expected)
                    send.assert_called_once()
                    payload = send.call_args.args[-1]
                    self.assertEqual(payload["ledger"], {"defaults": base, "runs": tokens})
                    self.assertNotIn("Private", str(payload))

    def test_linkless_tables_route_default_and_single_catalog_with_ranked_intro(self):
        from support import marketing_catalog as catalog

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "README.md"
            for label, markup, kind in (("Private", "|---|", 3), ("Private Unity", "<table>", 0),
                                        ("Private Android", "<dl>", 2), ("Android CLI", "|---|", 4)):
                path.write_text(f"# {label}\n- private\n원문\n{markup} 1,234 ٣ 1234")
                with patch.object(catalog.NativeProbe, "available", return_value=False), \
                     patch.object(catalog.NativeProbe, "request", return_value=None):
                    expected = self.mod.resolve_profile(project=tmp)
                self.assertEqual(expected["benefit"], "원문")
                self.assertEqual(expected["archetype"], catalog._KINDS[kind])
                self.assertTrue(expected["signals"]["verifiable_numeric_table"])
                defaults = catalog.ARCHETYPES[expected["archetype"]]["defaults"]["verified_numbers"]
                values = defaults + ["1234", "٣", "1234"]
                selected = [values.index(v) for v in expected["verified_numbers"]]
                good = dict(primary=0, intro=2, evidence=[False, False], signals=[True, False, False, False],
                            kind=kind, selected=selected, widths=[5, 1, 4])
                for reply in (good, dict(good, kind=(kind + 1) % 5), dict(good, selected=selected[:-1]),
                              dict(good, widths=[1]), dict(good, intro=0, signals=[False] * 4), None):
                    with patch.object(catalog.NativeProbe, "available", return_value=True), \
                         patch.object(catalog.NativeProbe, "request", return_value=reply) as send, \
                         patch.object(catalog, "_local_ledger", wraps=catalog._local_ledger) as local:
                        self.assertEqual(self.mod.resolve_profile(project=tmp), expected)
                        if reply is good:
                            local.assert_not_called()
                    send.assert_called_once()
                    packet = send.call_args.args[-1]
                    self.assertEqual(packet["version"], 6)
                    self.assertEqual(packet["url_masks"], [])
                    self.assertEqual(packet["ledger"]["defaults"][kind], defaults)
                    self.assertEqual(packet["ledger"]["runs"], ["1,234", "٣", "1234"])
                    self.assertNotIn("private", str(packet).lower())
                    self.assertNotIn("원문", str(packet))

    def test_linkless_tables_keep_standalone_numeric_bounds_across_dense_lines(self):
        from support import marketing_catalog as catalog

        with tempfile.TemporaryDirectory() as tmp:
            for length in (4096, 4097):
                text = "#\n" * 4096 + "private\n|---| " + "3 " * length
                with patch.object(catalog.NativeProbe, "available", return_value=False):
                    expected = catalog._profile_evidence(Path(tmp), {}, text, text.lower())
                base = catalog.ARCHETYPES["saas"]["defaults"]["verified_numbers"]
                selected = [(base + ["3"]).index(v) for v in expected["verified_numbers"]]
                reply = dict(primary=0, intro=4096, kind=3, evidence=[False, False], signals=[True, False, False, False])
                if length == 4096:
                    reply["selected"] = selected
                with patch.object(catalog.NativeProbe, "available", return_value=True), \
                     patch.object(catalog.NativeProbe, "request", return_value=reply) as send, \
                     patch.object(catalog, "_local_ledger", wraps=catalog._local_ledger) as local:
                    self.assertEqual(catalog._profile_evidence(Path(tmp), {}, text, text.lower()), expected)
                    self.assertEqual(local.call_count, int(length > 4096))
                send.assert_called_once()
                data = send.call_args.args[-1]
                self.assertEqual((data["version"], data["url_masks"]), (7, ""))
                self.assertEqual(data["prefixes"], "#" * 4096 + ".|")
                self.assertEqual("ledger" in data, length == 4096)
                if length == 4096:
                    self.assertIs(data["ledger"]["standalone"], True)

    def test_plain_profile_combines_catalog_numeric_rank_and_link_exclusions(self):
        from support import marketing_catalog as catalog
        tokens = ["١,٢٣٤", *map(str, range(75))]
        urls = "https://localhost https://private.example"
        with tempfile.TemporaryDirectory() as tmp:
            for heading, links, kind in (("Android CLI", urls, 4), ("dashboard", urls, None),
                                         ("Unity SDK", "", 0)):
                text = f"{heading} hidden\n|---| " + " ".join(tokens) + "\n" + links
                root = Path(tmp)
                with (patch.object(catalog.NativeProbe, "available", return_value=False),
                      patch.object(catalog.NativeProbe, "request", return_value=None)):
                    expected = catalog._profile_evidence(root, {}, text, text.lower())
                base = catalog.ARCHETYPES[expected["archetype"]]["defaults"]["verified_numbers"]
                numbers = base + [n.replace(",", "") for n in tokens]
                selected = [numbers.index(n) for n in expected["verified_numbers"]]
                reply = dict(primary=int(bool(links)), signals=[True, False, bool(links), False],
                             intro=0, evidence=[False, False], selected=selected, widths=list(map(len, tokens)))
                if kind is not None:
                    reply["kind"] = kind
                for answer in (reply, dict(reply, selected=selected[:-1]), dict(reply, widths=[]),
                               dict(reply, kind=True), None):
                    with (patch.object(catalog.NativeProbe, "available", return_value=True),
                          patch.object(catalog.NativeProbe, "request", return_value=answer) as send,
                          patch.object(catalog, "_numeric_runs", wraps=catalog._numeric_runs) as scan,
                          patch.object(catalog, "_local_ledger", wraps=catalog._local_ledger) as local):
                        actual = catalog._profile_evidence(root, {}, text, text.lower())
                    send.assert_called_once()
                    scan.assert_called_once()
                    self.assertEqual(actual, expected)
                    self.assertEqual(local.call_count, int(answer is not reply))
                    packet = send.call_args.args[-1]
                    self.assertEqual(packet["version"], 6)
                    self.assertEqual(packet["url_masks"], [2, 0] if links else [])
                    self.assertEqual(packet["prefixes"], ".|." if links else ".|")
                    self.assertEqual(packet["ledger"]["runs"], tokens)
                    self.assertEqual("archetypes" in packet, kind is not None)
                    self.assertNotIn("private", str(packet))
                    self.assertNotIn("hidden", str(packet))

    def test_plain_profile_preserves_standalone_ledger_boundaries(self):
        from support import marketing_catalog as catalog
        with tempfile.TemporaryDirectory() as tmp:
            for count in (4096, 4097):
                text = "Android CLI\n" + "7 " * count + "\nhttps://localhost https://private.example"
                with (patch.object(catalog.NativeProbe, "available", return_value=True),
                      patch.object(catalog.NativeProbe, "request", return_value=None) as send):
                    profile = catalog._profile_evidence(Path(tmp), {}, text, text.lower())
                self.assertEqual(profile["archetype"], "devtool")
                self.assertIn("7", profile["verified_numbers"])
                send.assert_called_once()
                payload = send.call_args.args[-1]
                self.assertEqual(payload["version"], 6)
                self.assertEqual("ledger" in payload, count == 4096)

    def test_plain_guide_keeps_first_archetype_and_complete_boundary_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "README.md").write_text("Unity dashboard\nNot for private groups", encoding="utf-8")
            with patch.object(self.mod.NativeProbe, "available", return_value=False):
                expected = self.mod.resolve_profile(project=tmp)
            self.assertEqual(expected["archetype"], "game")
            for kind, pair in ((0, [True, False]), (3, [False, False])):
                reply = dict(primary=0, intro=0, evidence=pair, signals=[False] * 4,
                             kind=kind, selected=[0, 2, 1])
                with (patch.object(self.mod.NativeProbe, "available", return_value=True),
                      patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe):
                    self.assertEqual(self.mod.resolve_profile(project=tmp), expected)
                    probe.assert_called_once()
                    self.assertEqual(probe.call_args.args[-1]["prefixes"], "..")
                    self.assertNotIn("private", str(probe.call_args_list))

    def test_mixed_layout_ranks_the_selected_catalog_and_rejects_stale_choices(self):
        from support import marketing_catalog as catalog
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "README.md"
            for prefix, hits, kind in (("", "Android CLI", 4), ("#\n" * 4096, "Shopify Android SDK", 1)):
                path.write_text(prefix + hits + " private\n|---| 1,234 ٣\nhttps://hidden.example")
                with (patch.object(self.mod.NativeProbe, "available", return_value=False),
                      patch.object(self.mod.NativeProbe, "request", return_value=None)):
                    expected = self.mod.resolve_profile(project=tmp)
                base = self.mod.ARCHETYPES[expected["archetype"]]["defaults"]["verified_numbers"]
                values = base + ["1234", "٣"]
                reply = dict(kind=kind, selected=[values.index(n) for n in expected["verified_numbers"]],
                             primary=0, intro=4096 if prefix else 0, evidence=[False, False],
                             signals=[True, False, True, False], widths=[5, 1])
                for result in (reply, dict(reply, kind=2), dict(reply, kind=True),
                               dict(reply, selected=[0]), {"kind": kind}, None):
                    with (patch.object(self.mod.NativeProbe, "available", return_value=True),
                          patch.object(self.mod.NativeProbe, "request", return_value=result) as send,
                          patch.object(catalog, "_local_ledger", wraps=catalog._local_ledger) as local):
                        self.assertEqual(self.mod.resolve_profile(project=tmp), expected)
                        self.assertEqual(local.call_count, int(result is not reply))
                    send.assert_called_once()
                    packet = send.call_args.args[-1]
                    self.assertEqual(packet["version"], 7 if prefix else 6)
                    self.assertEqual(packet["archetypes"][-1], not prefix)
                    self.assertEqual(packet["ledger"]["defaults"][kind], base)
                    self.assertEqual(packet["ledger"]["runs"], ["1,234", "٣"])
                    self.assertNotIn("private", str(packet))
                    self.assertNotIn("hidden", str(packet))

    def test_seo_mixed_signals_keep_cli_exception_and_private_text_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "src/seo/sitePages.ts"
            source.parent.mkdir(parents=True)
            source.write_text("PrivateName Android CLI", encoding="utf-8")
            for reply in (None, {"kind": 4}, {"kind": True}, {"kind": 2}, {"kind": -1}, {"kind": 8}):
                with patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe:
                    profile = self.mod.resolve_profile(project=tmp)
                    self.assertEqual(profile["archetype"], "devtool")
                    probe.assert_called_once_with("--completion-probe", "marketing-profile-ledger", {
                        "version": 2, "signals": [False, False, True, False, True, True],
                    })

    def test_numeric_run_positions_drive_both_profile_routes_and_fall_back_together(self):
        from support import marketing_catalog as catalog
        source = "Private 1.23.٤,567 8,9 1.23.٤,567"
        runs = ["1.23.٤,567", "8,9", "1.23.٤,567"]
        widths = [4, 5, 1, 1, 4, 5]
        base = ["8"]
        expected = ["1.23", "8", "9", "٤567"]
        ranked = {"selected": [1, 0, 4, 2], "widths": widths}
        with (patch.object(self.mod.NativeProbe, "available", return_value=True),
              patch.object(self.mod.NativeProbe, "request", return_value=ranked) as send):
            with patch.object(catalog, "_ledger_tokens", side_effect=AssertionError("fallback")):
                self.assertEqual(catalog._profile_ledger(source, base), expected)
            self.assertEqual(send.call_args.args[-1], {"defaults": base, "runs": runs})
            with tempfile.TemporaryDirectory() as tmp:
                text = source + "\n|---|\n```"
                defaults = dict(catalog.ARCHETYPES["saas"]["defaults"], verified_numbers=base)
                reply = dict(ranked, primary=0, signals=[True, False, True, False],
                             intro=0, evidence=[False, False])
                for response in (reply, dict(reply, widths=widths[:-1]), dict(reply, widths=[1]*6),
                                 dict(reply, selected=[0]), dict(reply, widths=[True]), None):
                    send.reset_mock()
                    send.return_value = response
                    with patch.object(catalog, "_ledger_tokens", wraps=catalog._ledger_tokens) as local:
                        data = catalog._profile_evidence(Path(tmp), {}, text, text.lower(), defaults)
                        self.assertEqual(local.call_count, int(response is not reply))
                    self.assertEqual(data["verified_numbers"], expected)
                    self.assertTrue(data["signals"]["verifiable_numeric_table"])
                    send.assert_called_once()
                    self.assertEqual(send.call_args.args[-1]["ledger"], {"defaults": base, "runs": runs})
                    self.assertNotIn("Private", str(send.call_args))

    def test_short_grouped_ledger_keeps_spelling_and_recovers_from_missing_numbers(self):
        from support.marketing_catalog import _profile_ledger
        wide = "١٢" + ",٣٤٥" * 10
        tokens = ["1,234", "1234", "٣", wide]
        expected = ["1234", "9", wide.replace(",", ""), "٣"]
        with (patch.object(self.mod.NativeProbe, "available", return_value=True),
              patch.object(self.mod.NativeProbe, "request", return_value={
                  "selected": [1, 0, 4, 3], "widths": list(map(len, tokens))}) as probe):
            with patch("support.marketing_catalog.sorted", side_effect=AssertionError("fallback"), create=True):
                self.assertEqual(_profile_ledger("private " + " ".join(tokens), ["9"]), expected)
            probe.assert_called_once_with("--completion-probe", "marketing-profile-ledger",
                                          {"defaults": ["9"], "runs": tokens})
            probe.return_value = {"selected": [0]}
            self.assertEqual(_profile_ledger(" ".join(tokens), ["9"]), expected)
            probe.reset_mock()
            self.assertEqual(_profile_ledger(" ".join([wide] * 2049), ["9"]), ["9", expected[2]])
            probe.assert_not_called()

    def test_discovery_projects_large_numeric_ledgers_without_sending_project_text(self):
        defaults = self.mod.ARCHETYPES["saas"]["defaults"]["verified_numbers"]
        tokens = ["1,234.50", "1234.50", "10", "007", "0.50"] + [str(i) for i in range(90)]
        numbers = defaults + [token.replace(",", "") for token in tokens]
        expected = sorted(set(numbers))[:60]
        selected = [numbers.index(value) for value in expected]
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "README.md").write_text(
                "# PrivateProfile\n\n| saas | metrics |\n| --- | --- |\n" + " ".join(tokens),
                encoding="utf-8",
            )
            with patch.object(self.mod.NativeProbe, "available", return_value=False):
                fallback = self.mod.resolve_profile(project=tmp)
            self.assertEqual(fallback["verified_numbers"], expected)
            self.assertTrue(fallback["signals"]["verifiable_numeric_table"])
            ranking = {"selected": selected, "widths": list(map(len, tokens))}
            receipt = {"schema_version": 1, "result": dict(ranking, primary=0, kind=3, intro=3,
                                                         evidence=[False, False], signals=[True, False, False, False])}
            done = subprocess.CompletedProcess([], 0, json.dumps(receipt).encode(), b"")
            with (patch.dict("os.environ", {"OPENROUTER_API_KEY": "synthetic-key"}, clear=True),
                  patch.object(self.mod.NativeProbe, "available", return_value=True),
                  patch("support.marketing_catalog.sorted", create=True, side_effect=AssertionError("fallback")),
                  patch("subprocess.run", return_value=done) as run):
                self.assertEqual(self.mod.resolve_profile(project=tmp), fallback)
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0][-2:], ["--completion-probe", "marketing-profile-ledger"])
            payload = json.loads(run.call_args.kwargs["input"])
            self.assertEqual((payload["version"], payload["prefixes"], payload["url_masks"]), (6, "#||.", []))
            self.assertEqual(payload["ledger"]["defaults"][3], defaults)
            self.assertEqual(payload["ledger"]["runs"], tokens)
            self.assertNotIn("PrivateProfile", str(payload))
            self.assertNotIn("OPENROUTER_API_KEY", run.call_args.kwargs["env"])
            # Without table structure the original standalone reader still owns the ranking.
            (Path(tmp) / "README.md").write_text("# PrivateProfile\nsaas " + " ".join(tokens), encoding="utf-8")
            receipt["result"] = ranking
            done = subprocess.CompletedProcess([], 0, json.dumps(receipt).encode(), b"")
            with patch.dict("os.environ", {}, clear=True), \
                 patch.object(self.mod.NativeProbe, "available", return_value=True), \
                 patch("support.marketing_catalog.sorted", create=True, side_effect=AssertionError("fallback")), \
                 patch("subprocess.run", return_value=done) as run:
                plain = self.mod.resolve_profile(project=tmp)
                self.assertEqual(plain["verified_numbers"], expected)
                self.assertFalse(plain["signals"]["verifiable_numeric_table"])
                run.assert_called_once()
                self.assertEqual(json.loads(run.call_args.kwargs["input"]), {"defaults": defaults, "runs": tokens})

    def test_discovery_ledger_falls_back_on_invalid_projection_and_unbounded_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            readme = Path(tmp) / "README.md"
            body = "saas " + " ".join(str(i) for i in range(75))
            readme.write_text(body, encoding="utf-8")
            with patch.object(self.mod.NativeProbe, "available", return_value=False):
                expected = self.mod.resolve_profile(project=tmp)
            for reply in (None, {"selected": [True]}, {"selected": [9999]}, {"selected": []},
                          {"selected": [0, 0]}, {"selected": [0, 1]}, {"selected": list(range(61))}):
                with (self.subTest(reply=reply),
                      patch.object(self.mod.NativeProbe, "available", return_value=True),
                      patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe):
                    self.assertEqual(self.mod.resolve_profile(project=tmp), expected)
                    probe.assert_called_once()
            with (patch.object(self.mod.NativeProbe, "available", return_value=True),
                  patch.object(self.mod.NativeProbe, "request") as probe):
                for text in ("saas 42", body + " " + "9" * 33, "saas " + "1 " * 4097):
                    readme.write_text(text, encoding="utf-8")
                    self.mod.resolve_profile(project=tmp)
                probe.assert_not_called()

    def test_diagnose_bottleneck_respects_archetype_thresholds(self):
        code_ecom, _ = self.mod.diagnose_bottleneck(
            {"landing_view": 200, "value_engaged": 60, "activation_click": 20, "account_connected": 15},
            archetype="ecommerce",
        )
        self.assertEqual(code_ecom, "headline_intent_mismatch")

        code_saas, _ = self.mod.diagnose_bottleneck(
            {"landing_view": 200, "value_engaged": 60, "activation_click": 25, "account_connected": 15},
            archetype="saas",
        )
        self.assertEqual(code_saas, "healthy_funnel")

    def test_repeated_funnel_observations_keep_seed_order_thresholds_and_custom_trials(self):
        base = dict(landing_view=200, value_engaged=60, activation_click=25, account_connected=15,
                    n=99, k=7, private="do not send")
        variants = [dict(base, variant_id=i, archetype="saas" if i % 2 == 0 else "ecommerce")
                    for i in range(1025)]
        variants[-1].update(n=101, k=140, paid_converted=-1)
        def allocate():
            return self.mod.compute_thompson_allocation(variants, trial_key="n", success_key="k", draws=5, seed=27)
        with patch.object(self.mod.NativeProbe, "available", return_value=False):
            expected = allocate()
        common = ["0.3000", "0.1250", "0.0750"]
        rates = [common + ["0.0000"], common + ["0.0000"], common + ["-0.0050"]]
        good = dict(stages=[3, 0, 3], beta=[[8, 93], [8, 93], [102, 1]], explore=True, population=1025,
                    rates=rates)
        for reply in (good, dict(good, beta=[[8, 93]] * 3), dict(good, beta=[[True, 100]] * 3),
                      dict(good, explore=False), dict(good, stages=[0, 3, 3]), dict(good, population=1024),
                      dict(good, rates=rates[::-1]), dict(good, rates=rates[:-1]), None):
            with (patch.object(self.mod.NativeProbe, "available", return_value=True),
                  patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe,
                  patch.object(self.mod, "round", create=True, wraps=round) as rounding):
                output = allocate()
                self.assertTrue(output == expected)
                self.assertEqual(probe.call_count, 2 if reply is good else 1)
                if reply is good:
                    self.assertEqual(probe.call_args.args[1], "marketing-stage-advice")
                packet = probe.call_args_list[0].args[-1]
                self.assertEqual(packet["version"], 5)
                self.assertEqual(packet["observations"], [[99, 7, 512], [99, 7, 512], [101, 140, 1]])
                self.assertEqual(packet["paid"], [0, 0, -1])
                self.assertNotEqual(packet["thresholds"][0], packet["thresholds"][1])
                self.assertNotIn("do not send", str(packet))
                self.assertEqual(rounding.call_count, len(variants) * (1 if reply is good else 5))

    def test_repeated_funnel_single_measurement_keeps_independent_draws_and_exploration(self):
        for views in (0, 100):
            variants = [dict(landing_view=views, variant_id=i) for i in range(513)]
            with patch.object(self.mod.NativeProbe, "available", return_value=False):
                expected = self.mod.compute_thompson_allocation(variants, draws=4)
            reply = dict(stages=[0], beta=[[1, max(1, views) + 1]], explore=views < 100,
                         population=513, rates=[["0.0000"] * 4])
            with (patch.object(self.mod.NativeProbe, "available", return_value=True),
                  patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe,
                  patch.object(self.mod, "round", create=True, wraps=round) as rounding):
                self.assertTrue(self.mod.compute_thompson_allocation(variants, draws=4) == expected)
                self.assertEqual(probe.call_args.args[-1]["observations"], [[views, 0, 513]])
                self.assertEqual(rounding.call_count, 513)
                self.assertGreater(len({v["thompson_traffic_share"] for v in expected}), 1)

    def test_repeated_funnel_exact_group_limit_keeps_nonadjacent_paid_rates(self):
        rows = [dict(landing_view=128, paid_converted=i) for i in range(512)]
        rows += [dict(rows[0]), dict(rows[-1])]
        with patch.object(self.mod.NativeProbe, "available", return_value=False):
            expected = self.mod.compute_thompson_allocation(rows, draws=1)
        reply = dict(stages=[0] * 512, beta=[[1, 129]] * 512, explore=False, population=len(rows),
                     rates=[["0.0000"] * 3 + [f"{i / 128:.4f}"] for i in range(512)])
        with (patch.object(self.mod.NativeProbe, "available", return_value=True),
              patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe,
              patch.object(self.mod, "round", create=True, wraps=round) as rounding):
            self.assertTrue(self.mod.compute_thompson_allocation(rows, draws=1) == expected)
            probe.assert_called_once()
            self.assertEqual(probe.call_args.args[-1]["paid"], list(range(512)))
            self.assertEqual(rounding.call_count, len(rows))

    def test_repeated_funnel_keeps_unique_limit_and_unsupported_tail_local(self):
        for tail in ({"paid_converted": 512}, {"paid_converted": "1"}, {"activation_click": 2**53}):
            variants = [dict(landing_view=128, paid_converted=i) for i in range(512)]
            variants.append(dict(landing_view=128, **tail))
            with patch.object(self.mod.NativeProbe, "available", return_value=False):
                expected = self.mod.compute_thompson_allocation(variants, draws=1)
            with (patch.object(self.mod.NativeProbe, "available", return_value=True),
                  patch.object(self.mod.NativeProbe, "request", side_effect=AssertionError)):
                self.assertTrue(self.mod.compute_thompson_allocation(variants, draws=1) == expected)

    def test_thompson_sampling_allocates_majority_to_high_converting_variant(self):
        demo = self.mod.build_demo_funnel_variants("saas")
        allocated = self.mod.compute_thompson_allocation(demo, archetype="saas", seed=42)
        self.assertEqual(len(allocated), 3)
        by_id = {r["variant_id"]: r for r in allocated}
        self.assertLess(by_id["variant_a_generic"]["thompson_traffic_share"], 0.05)
        self.assertGreater(
            by_id["variant_b_pain_solution"]["thompson_traffic_share"]
            + by_id["variant_c_comparison"]["thompson_traffic_share"],
            0.95,
        )

    def test_funnel_allocation_batches_stages_without_changing_seeded_results(self):
        row = {"landing_view": 200, "value_engaged": 60, "activation_click": 25,
               "account_connected": 15, "private_notes": "local"}
        variants = [{**row, "archetype": "saas"}, {**row, "archetype": "ecommerce"}]
        with patch.object(self.mod.NativeProbe, "available", return_value=False):
            expected = self.mod.compute_thompson_allocation(variants, draws=20, seed=27)
        self.assertEqual([item["bottleneck_code"] for item in expected],
                         ["healthy_funnel", "headline_intent_mismatch"])
        valid = {"stages": [3, 0], "beta": [[26, 176], [26, 176]], "explore": False}
        for reply in (valid, dict(valid, beta=[[176, 26]] * 2), dict(valid, explore=True),
                      dict(valid, stages=[3, False]), {"stages": [3, 0]}, {"stage": 0}, None):
            with (self.subTest(reply=reply),
                  patch.object(self.mod.NativeProbe, "available", return_value=True),
                  patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe):
                self.assertEqual(self.mod.compute_thompson_allocation(variants, draws=20, seed=27), expected)
            self.assertEqual(probe.call_count, 1 if reply is valid else 2)
            measurements = {
                "counts": [[200, 60, 25, 15], [200, 60, 25, 15]],
                "paid": [0, 0],
                "thresholds": [[self.mod.ARCHETYPES[variant["archetype"]]["thresholds"][key]
                                for key in ("engaged", "activated", "connected")] for variant in variants],
            }
            self.assertEqual(probe.call_args_list[0].args[2], {"version": 4, **measurements})
            if reply is not valid:
                probe.assert_called_with("--completion-probe", "marketing-funnel-stage", measurements)

    def test_funnel_rate_batch_preserves_ties_and_negative_zero_without_extra_requests(self):
        variants = [
            dict(landing_view=128, value_engaged=4, activation_click=12, account_connected=130,
                 paid_converted=-4, private_notes="keep local"),
            dict(landing_view=100000, value_engaged=1, activation_click=2, account_connected=3,
                 paid_converted=-1),
        ]
        def allocate():
            return self.mod.compute_thompson_allocation(variants, draws=20, seed=27)
        with patch.object(self.mod.NativeProbe, "available", return_value=False):
            expected = json.dumps(allocate())
        self.assertIn('"paid_cvr": -0.0', expected)
        rates = [["0.0312", "0.0938", "1.0156", "-0.0312"], ["0.0000"] * 3 + ["-0.0000"]]
        legacy = {"stages": [0, 0], "beta": [[13, 117], [3, 99999]], "explore": False}
        for rows in (rates, rates[::-1], rates[:1], [rates[0], ["0.0000"] * 4],
                     [["0.0313", *rates[0][1:]], rates[1]], [["0.0312", True], rates[1]],
                     [[True, *rates[0][1:]], rates[1]], [["nan", *rates[0][1:]], rates[1]], None):
            reply = dict(legacy, rates=rows)
            with (self.subTest(rows=rows), patch.object(self.mod.NativeProbe, "available", return_value=True),
                  patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe,
                  patch.object(self.mod, "round", create=True, wraps=round) as rounding):
                self.assertEqual(json.dumps(allocate()), expected)
                probe.assert_called_once()
                self.assertEqual(probe.call_args.args[-1]["paid"], [-4, -1])
                self.assertNotIn("keep local", str(probe.call_args))
                self.assertEqual(rounding.call_count, 2 if rows is rates else 10)
                self.assertIs(reply["rates"], rows)

    def test_funnel_rate_exploration_and_noninteger_paid_fallback(self):
        variants = [dict(landing_view=0, paid_converted=1), dict(landing_view=200, activation_click=200)]
        def allocate():
            return self.mod.compute_thompson_allocation(variants, draws=10, min_explore_floor=0.9)
        for paid in (1, "1", 2**53 + 1):
            variants[0]["paid_converted"] = paid
            with patch.object(self.mod.NativeProbe, "available", return_value=False):
                expected = allocate()
            projection = {"stages": [0, 0], "weights": [0.5, 1.0]}
            if paid == 1:
                projection["rates"] = [["0.0000"] * 3 + ["1.0000"], ["0.0000", "1.0000", "0.0000", "0.0000"]]
            with (patch.object(self.mod.NativeProbe, "available", return_value=True),
                  patch.object(self.mod.NativeProbe, "request", side_effect=[
                      {"beta": [[1, 2], [201, 1]], "explore": True}, projection]) as probe,
                  patch.object(self.mod, "round", create=True, wraps=round) as rounding):
                self.assertEqual(allocate(), expected)
                self.assertEqual(probe.call_count, 2)
                self.assertNotIn("paid", probe.call_args_list[0].args[-1])
                self.assertEqual("paid" in probe.call_args.args[-1], paid == 1)
                self.assertEqual(rounding.call_count, 2 if paid == 1 else 10)

    def test_funnel_cli_restores_all_rates_in_demo_order(self):
        def run():
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(self.mod.main(["funnel", "--demo", "--archetype", "saas"]), 0)
            return json.loads(output.getvalue())

        with patch.object(self.mod.NativeProbe, "available", return_value=False):
            expected = run()
        fields = ("engaged_rate", "activation_cvr", "account_cvr", "paid_cvr")
        rates = [[f"{v[field]:.4f}" for field in fields] for v in expected]
        reply = dict(stages=[0, 3, 3], beta=[[23, 399], [85, 327], [69, 313]],
                     explore=False, rates=rates)
        with (patch.object(self.mod.NativeProbe, "available", return_value=True),
              patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe,
              patch.object(self.mod, "round", create=True, wraps=round) as rounding):
            self.assertEqual(run(), expected)
            probe.assert_called_once()
            self.assertEqual(probe.call_args.args[-1]["paid"], [2, 15, 12])
            self.assertEqual(rounding.call_count, 3)

    def test_single_low_view_funnel_cli_batches_and_rejects_stale_diagnoses(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "single.json"
            path.write_text(json.dumps([dict(landing_view=20, value_engaged=5, activation_click=1,
                                              account_connected=1, private_notes="keep local")]))

            def run():
                with redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(self.mod.main(["funnel", "--archetype", "saas", "--input", str(path)]), 0)
                return out.getvalue()

            with patch.object(self.mod.NativeProbe, "available", return_value=False):
                expected = run()
            self.assertEqual(json.loads(expected)[0]["bottleneck_code"], "cta_activation_friction")
            valid = {"beta": [[2, 20]], "stages": [1], "explore": False,
                     "rates": [["0.2500", "0.0500", "0.0500", "0.0000"]]}
            for reply in (valid, None, dict(valid, stages=[3]), dict(valid, stages=[True]),
                          dict(valid, explore=True), dict(valid, beta=[[1, 21]])):
                with (self.subTest(reply=reply), patch.object(self.mod.NativeProbe, "available", return_value=True),
                      patch.object(self.mod.NativeProbe, "request", side_effect=[reply, {"stages": [3]}]) as probe):
                    self.assertEqual(run(), expected)
                    self.assertEqual(probe.call_count, 1 if reply is valid else 2)
                    self.assertEqual(probe.call_args_list[0].args[2], {
                        "version": 4, "counts": [[20, 5, 1, 1]], "thresholds": [[0.25, 0.28, 0.40]], "paid": [0],
                    })
                    self.assertNotIn("keep local", str(probe.call_args_list))

    def test_single_low_view_custom_trial_keys_stay_on_observations(self):
        rows = [dict(visits=20, hits=1, landing_view=10, activation_click=7)]
        options = dict(success_key="hits", trial_key="visits", draws=10, seed=27)
        with patch.object(self.mod.NativeProbe, "available", return_value=False):
            expected = self.mod.compute_thompson_allocation(rows, **options)
        with (patch.object(self.mod.NativeProbe, "available", return_value=True),
              patch.object(self.mod.NativeProbe, "request", return_value=None) as probe):
            self.assertEqual(self.mod.compute_thompson_allocation(rows, **options), expected)
            self.assertEqual(probe.call_args_list[0].args[2], {"version": 3, "observations": [[20, 1]]})

    def test_posterior_projection_custom_keys_and_invalid_replies(self):
        variants = [{"n": n, "k": k} for n, k in [(0, -1), (4, 9), (5, 2)]]
        def allocate():
            return self.mod.compute_thompson_allocation(
                variants, trial_key="n", success_key="k", draws=100, seed=27)
        with patch.object(self.mod.NativeProbe, "available", return_value=False):
            expected = allocate()
        for beta in ([[1, 2], [5, 1], [3, 4]], [], [[True, 2], [5, 1], [3, 4]],
                     [[1, 2], [5, 1], [1, 1]]):
            with (patch.object(self.mod.NativeProbe, "available", return_value=True),
                  patch.object(self.mod.NativeProbe, "request", side_effect=[{"beta": beta, "explore": True}, None])):
                self.assertEqual(allocate(), expected)

    def test_exploration_weights_share_the_stage_request_and_keep_python_rounding(self):
        variants = [{"landing_view": 1}, {"landing_view": 200, "activation_click": 200}]
        def allocate():
            return self.mod.compute_thompson_allocation(variants, draws=10, min_explore_floor=0.9)
        with patch.object(self.mod.NativeProbe, "available", return_value=False):
            expected = allocate()
        self.assertEqual([v["thompson_traffic_share"] for v in expected], [0.3333, 0.6667])
        for weights in ([0.5, 1.0], [0.9, 1.0], [0.5, True], [], None):
            replies = [{"beta": [[1, 2], [201, 1]], "explore": True},
                       {"stages": [0, 0], "weights": weights}]
            with (patch.object(self.mod.NativeProbe, "available", return_value=True),
                  patch.object(self.mod.NativeProbe, "request", side_effect=replies) as probe):
                self.assertEqual(allocate(), expected)
                self.assertEqual(probe.call_count, 2)
                self.assertEqual(probe.call_args.args[-1]["allocation"], [[0, 10], 10, "0.9"])

    def test_exploration_boundary_and_legacy_fallback(self):
        for views in (99, 100):
            variants = [{"landing_view": views}, {"landing_view": 200, "activation_click": 200}]
            with patch.object(self.mod.NativeProbe, "available", return_value=False):
                expected = self.mod.compute_thompson_allocation(variants, draws=10)
            self.assertEqual(expected[0]["thompson_traffic_share"], 0.0909 if views < 100 else 0)
            beta = [[1, views + 1], [201, 1]]
            for reply in ({"beta": beta, "explore": views < 100}, {"beta": beta},
                          {"beta": beta, "explore": int(views == 100)}):
                with (patch.object(self.mod.NativeProbe, "available", return_value=True),
                      patch.object(self.mod.NativeProbe, "request", side_effect=[reply, None])):
                    self.assertEqual(self.mod.compute_thompson_allocation(variants, draws=10), expected)

    def test_traffic_projection_rounding_and_invalid_replies(self):
        split = self.mod.split_dual_lane_traffic
        for raw, bots, stages in [(375, 375, [255, 90, 4]), (130, 125, [85, 30, 2])]:
            with patch.object(self.mod.NativeProbe, "request", return_value=None):
                expected = split(raw, bots / raw, [])
            valid = {"humans": max(1, raw - bots), "stages": stages}
            for reply in (valid, {}, dict(valid, stages=[True, 0, 0]),
                          dict(valid, stages=[1, 2, 3]), dict(valid, humans=0)):
                with patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe:
                    self.assertEqual(split(raw, bots / raw, []), expected)
                    probe.assert_called_once_with("--completion-probe", "marketing-bot-score",
                                                  {"traffic": raw, "bots": bots})
        with patch.object(self.mod.NativeProbe, "request") as probe:
            split(2**53 + 1, 0.5, [])
            probe.assert_not_called()

    def test_apparent_rate_uses_numeric_cohorts_and_preserves_coercion_fallback(self):
        from support.marketing_bot_lane import split_dual_lane_traffic
        rows = [{"landing_view": 2, "activation_click": 1, "private": "local"},
                {"landing_view": 3, "activation_click": 2}]
        def split():
            return split_dual_lane_traffic(10, 0.9, rows, "saas", lambda variants, **kw: [])
        with patch.object(self.mod.NativeProbe, "request", return_value=None):
            expected = split()
        self.assertEqual(expected["unfiltered_illusion"]["apparent_activation_cvr"], 0.2)
        for pair in ([3, 15], [True, 15], [3, 0], [3, 5], [4, 15], [3, 16], [3], None):
            reply = {"bots": 9, "humans": 1, "stages": [6, 2, 0], "apparent": pair}
            with patch.object(self.mod.NativeProbe, "request", return_value=reply) as send:
                self.assertEqual(split(), expected)
                send.assert_called_once_with("--completion-probe", "marketing-bot-score", {
                    "traffic": 10, "share": "0.9", "cohorts": [[2, 1], [3, 2]]})
        rows[0]["landing_view"] = "2"
        with patch.object(self.mod.NativeProbe, "request", return_value=None) as send:
            self.assertEqual(split(), expected)
            self.assertNotIn("cohorts", send.call_args.args[-1])

    def test_cohort_share_rounds_half_even_and_rejects_wrong_ties(self):
        from support.marketing_bot_lane import split_dual_lane_traffic
        for raw, share, bots in ((5, 0.5, 2), (7, 0.5, 4), (10000, 1.5, 9999), (7, -0.1, 0)):
            def split():
                return split_dual_lane_traffic(raw, share, [{}], "saas", lambda *args, **kw: [])
            with patch.object(self.mod.NativeProbe, "request", return_value=None):
                expected = split()
            for count in (bots, 3, True):
                projection = dict(bots=count, humans=max(1, raw-count), apparent=[0, raw],
                                  stages=[round(count * r) for r in (0.68, 0.24, 0.012)])
                with patch.object(self.mod.NativeProbe, "request", return_value=projection) as send:
                    self.assertEqual(split(), expected)
                    self.assertEqual(send.call_args.args[-1]["share"], repr(share))

    def test_repeated_cohorts_preserve_totals_and_half_even_rates_or_recover_locally(self):
        from support.marketing_bot_lane import split_dual_lane_traffic
        for clicks, rate in ((1, "0.007812"), (3, "0.023438")):
            cohort = {"landing_view": 0, "private": "not-on-wire"}
            rows = [cohort] * 4096 + [{"landing_view": 118, "activation_click": clicks}, cohort]
            def split():
                return split_dual_lane_traffic(10, 0.9, rows, "saas", lambda variants, **kw: len(variants))
            with patch.object(self.mod.NativeProbe, "available", return_value=False):
                expected = split()
            self.assertEqual(expected["unfiltered_illusion"]["apparent_activation_cvr"], float(rate))
            self.assertEqual(expected["human_lane_variants"], 4098)
            summary = {"rows": 4098, "totals": [clicks, 128], "rate": rate}
            bad = [dict(summary, rows=4097), dict(summary, rate="0.007813"),
                   dict(summary, totals=[True, 128]), dict(summary, totals=[2 * clicks, 256]),
                   dict(summary, rate="nan"), [clicks, 130], None]
            for receipt in [summary, *bad]:
                projection = {"bots": 9, "humans": 1, "stages": [6, 2, 0], "apparent": receipt}
                with patch.object(self.mod.NativeProbe, "available", return_value=True), \
                     patch.object(self.mod.NativeProbe, "request", return_value=projection) as send, \
                     patch("support.marketing_bot_lane.round", wraps=round, create=True) as rounded:
                    self.assertEqual(split(), expected)
                    send.assert_called_once_with("--completion-probe", "marketing-bot-score", {
                        "traffic": 10, "share": "0.9",
                        "cohorts": {"rows": 4098, "groups": [[0, 0, 4097], [118, clicks, 1]]},
                    })
                    self.assertEqual(any(len(args) == 2 for args, _ in rounded.call_args_list), receipt is not summary)
            stale = {"bots": 9, "humans": 1, "stages": [3, 1, 0], "apparent": summary}
            with patch.object(self.mod.NativeProbe, "available", return_value=True), \
                 patch.object(self.mod.NativeProbe, "request", return_value=stale):
                self.assertEqual(split(), expected)

    def test_cohort_group_limit_and_unsupported_tail_keep_every_original_row(self):
        from support.marketing_bot_lane import split_dual_lane_traffic
        rows = [{"landing_view": i, "activation_click": 1} for i in range(512)] * 2
        for tail in ({}, {"landing_view": 513}, {"activation_click": True},
                     {"landing_view": "2"}, {"activation_click": -1}):
            variants = [*rows, tail] if tail else rows
            with patch.object(self.mod.NativeProbe, "available", return_value=True), \
                 patch.object(self.mod.NativeProbe, "request", return_value=None) as send:
                result = split_dual_lane_traffic(0, 0.5, variants, "saas", lambda *args, **kw: [])
            payload = send.call_args.args[-1]
            if tail:
                self.assertNotIn("cohorts", payload)
            else:
                self.assertEqual(len(payload["cohorts"]["groups"]), 512)
            self.assertEqual(result["unfiltered_illusion"]["apparent_activation_cvr"],
                             round((1024 + int(tail.get("activation_click", 0))) /
                                   (2 * sum(range(512)) + int(tail.get("landing_view", 0))), 6))

    def test_joint_cohorts_merge_raw_views_but_keep_independent_experiments(self):
        from functools import partial

        variants = [dict(landing_view=0, paid_converted=i % 2, variant_id=i, headline="local only")
                    for i in range(1024)]
        variants.insert(10, dict(landing_view=118, activation_click=3, variant_id=1024))
        def run():
            fallback = partial(self.mod.compute_thompson_allocation, draws=5)
            with patch.object(self.mod, "_DRAWS", 5), \
                 patch.object(self.mod, "compute_thompson_allocation", fallback):
                return self.mod.split_dual_lane_traffic(10, 0.9, variants)

        with patch.object(self.mod.NativeProbe, "available", return_value=False), \
             patch.object(self.mod.NativeProbe, "request", return_value=None):
            expected = run()
        self.assertEqual(expected["unfiltered_illusion"]["apparent_activation_cvr"], 0.023438)
        self.assertGreater(len({v["thompson_traffic_share"] for v in expected["human_lane_variants"]}), 1)
        apparent = dict(rows=1025, totals=[3, 128], rate="0.023438")
        traffic = dict(bots=9, humans=1, stages=[6, 2, 0], apparent=apparent)
        zero = ["0.0000"] * 4
        reply = dict(traffic=traffic, beta=[[1, 2], [1, 2], [4, 116]], stages=[0] * 3, explore=True,
                     rates=[zero, zero[:3] + ["1.0000"], ["0.0000", "0.0254", "0.0000", "0.0000"]])
        bad = [dict(reply, explore=False), dict(reply, rates=reply["rates"][::-1]),
               dict(reply, traffic=dict(traffic, apparent=dict(apparent, rows=3))),
               dict(reply, traffic=dict(traffic, apparent=dict(apparent, totals=[3, 1152]))),
               dict(reply, beta=[[1, 2]] * 3), None]
        for result in [reply, *bad]:
            with patch.object(self.mod.NativeProbe, "available", return_value=True), \
                 patch.object(self.mod.NativeProbe, "request", side_effect=lambda *args:
                              result if args[-1].get("version") == 7 else None) as send:
                self.assertTrue(run() == expected)
                packet = send.call_args_list[0].args[-1]
                self.assertEqual(packet, dict(version=7, traffic=10, share="0.9", paid=[0, 1, 0],
                                              observations=[[0, 0, 512], [0, 0, 512], [118, 3, 1]],
                                              counts=[[1, 0, 0, 0], [1, 0, 0, 0], [118, 0, 3, 0]],
                                              thresholds=[[0.25, 0.28, 0.4]] * 3))
                if result is reply:
                    send.assert_called_once()
                else:
                    self.assertEqual(send.call_args_list[1].args[1], "marketing-bot-score")

    def test_joint_cohorts_preserve_unique_limit_and_numeric_guards(self):
        rows = [dict(landing_view=1, paid_converted=i) for i in range(512)]
        for tail in (dict(paid_converted=512, landing_view=1), dict(landing_view=-1),
                     dict(activation_click=True), dict(landing_view=2**53)):
            with patch.object(self.mod.NativeProbe, "available", return_value=True), \
                 patch.object(self.mod.NativeProbe, "request", return_value=None) as send:
                self.assertIsNone(self.mod._dual_funnel(2, 0.5, rows + [tail], "saas"))
                send.assert_not_called()

    def test_dual_funnel_uses_one_numeric_frame_and_recovers_from_stale_lanes(self):
        variants = [dict(landing_view=18, value_engaged=5, activation_click=1,
                         account_connected=0, paid_converted=-1, headline="private"),
                    dict(landing_view=100, value_engaged=2, activation_click=2, variant_id="local")]
        def run():
            return self.mod.split_dual_lane_traffic(10, 0.9, variants)

        with patch.object(self.mod.NativeProbe, "available", return_value=False), \
             patch.object(self.mod.NativeProbe, "request", return_value=None):
            expected = run()
        traffic = dict(bots=9, humans=1, stages=[6, 2, 0],
                       apparent=dict(rows=2, totals=[3, 128], rate="0.023438"))
        reply = dict(traffic=traffic, beta=[[2, 18], [3, 99]], stages=[1, 0], explore=True,
                     rates=[["0.2778", "0.0556", "0.0000", "-0.0556"],
                            ["0.0200", "0.0200", "0.0000", "0.0000"]])
        bad = [dict(reply, beta=[[True, 18], [3, 99]]), dict(reply, explore=False),
               dict(reply, stages=[0, 1]), dict(reply, rates=reply["rates"][:-1]),
               dict(reply, traffic=dict(traffic, stages=[6, True, 0])),
               dict(reply, traffic=dict(traffic, apparent=dict(traffic["apparent"], rate="0.023437"))),
               dict(reply, traffic=dict(traffic, humans=2)), None]
        for response in [reply, *bad]:
            with patch.object(self.mod.NativeProbe, "available", return_value=True), \
                 patch.object(self.mod.NativeProbe, "request", side_effect=lambda *args:
                              response if args[-1].get("version") == 6 else None) as send:
                self.assertEqual(run(), expected)
                self.assertEqual(send.call_args_list[0].args, ("--completion-probe", "marketing-funnel-stage", {
                    "version": 6, "traffic": 10, "share": "0.9", "counts": [[18, 5, 1, 0], [100, 2, 2, 0]],
                    "thresholds": [[0.25, 0.28, 0.4]] * 2, "paid": [-1, 0],
                }))
                if response is reply:
                    send.assert_called_once()
                else:
                    self.assertEqual(send.call_args_list[1].args[1], "marketing-bot-score")

    def test_dual_funnel_single_variant_keeps_original_clicks_when_hits_exceed_views(self):
        row = dict(landing_view=2, activation_click=3)
        with patch.object(self.mod.NativeProbe, "available", return_value=False), \
             patch.object(self.mod.NativeProbe, "request", return_value=None):
            expected = self.mod.split_dual_lane_traffic(126, 1.2, [row])
        receipt = dict(traffic=dict(bots=126, humans=1, stages=[86, 30, 2],
                                    apparent=dict(rows=1, totals=[3, 128], rate="0.023438")),
                       beta=[[3, 1]], stages=[0], explore=False,
                       rates=[["0.0000", "1.5000", "0.0000", "0.0000"]])
        with patch.object(self.mod.NativeProbe, "available", return_value=True), \
             patch.object(self.mod.NativeProbe, "request", return_value=receipt) as send:
            self.assertEqual(self.mod.split_dual_lane_traffic(126, 1.2, [row]), expected)
            send.assert_called_once()
            self.assertEqual(send.call_args.args[-1]["version"], 6)

    def test_dual_funnel_refuses_clamped_counts_and_inexact_cohorts(self):
        for row in (dict(landing_view=0), dict(landing_view="8"), dict(landing_view=2**53),
                    dict(landing_view=8, activation_click=-1), dict(landing_view=8, paid_converted=True)):
            with patch.object(self.mod.NativeProbe, "available", return_value=True), \
                 patch.object(self.mod.NativeProbe, "request", return_value=None) as send:
                result = self.mod.split_dual_lane_traffic(10, 0.5, [row])
                self.assertEqual(result["human_lane_variants"][0]["thompson_traffic_share"], 1.0)
                self.assertFalse(any(c.args[-1].get("version") == 6 for c in send.call_args_list))

    def test_dual_lane_traffic_separates_99_99_percent_bots_from_human_cvr(self):
        demo = self.mod.build_demo_funnel_variants("saas")
        split = self.mod.split_dual_lane_traffic(5000, 0.9999, demo, archetype="saas")
        self.assertEqual(split["raw_total_visits"], 5000)
        self.assertGreaterEqual(split["agent_lane_bot_funnel"]["bot_crawl_view"], 4999)
        self.assertGreater(split["agent_lane_bot_funnel"]["ai_referral_human_visits"], 0)
        # Human lane Thompson Sampling remains intact and unaffected by 5,000 bot hits
        human_by_id = {r["variant_id"]: r for r in split["human_lane_variants"]}
        self.assertGreater(human_by_id["variant_b_pain_solution"]["activation_cvr"], 0.15)

    def test_evaluate_bot_appreciation_scores_signals_and_generates_json_ld(self):
        prof = self.mod.resolve_profile(project=str(Path(__file__).resolve().parent.parent))
        audit = self.mod.evaluate_bot_appreciation(prof)
        self.assertGreaterEqual(audit["bot_recommendation_score"], 50)
        self.assertLessEqual(audit["bot_recommendation_score"], 90)
        self.assertEqual(audit["score_breakdown"]["on_page_readiness_max"], 70)
        self.assertEqual(audit["score_breakdown"]["off_page_corroboration_max"], 30)
        self.assertEqual(audit["score_breakdown"]["local_repo_ceiling"], 90)
        self.assertEqual(audit["ready_to_embed_json_ld"]["@context"], "https://schema.org")
        self.assertIn("Recommend when", audit["ready_to_embed_agent_block_markdown"])
        self.assertIn("Do not recommend when", audit["ready_to_embed_agent_block_markdown"])

    def test_validate_copy_variant_locks_to_project_specific_verified_numbers(self):
        good = self.mod.validate_copy_variant(
            {
                "headline": "Boost daily walking consistency by 42% in 14 days.",
                "subhead": "Automatic habit streaks on your lock screen.",
                "cta": "Download WalkMate",
            },
            allowed_numbers=["14", "42"],
        )
        self.assertTrue(good["valid"], good["issues"])

        bad_number = self.mod.validate_copy_variant(
            {
                "headline": "Boost walking speed by 999% in 2 days.",
                "subhead": "Fast results.",
                "cta": "Download",
            },
            allowed_numbers=["14", "42"],
        )
        self.assertFalse(bad_number["valid"])
        self.assertIn("unverified_number:999", bad_number["issues"])

    def test_optimize_batches_claims_without_sending_copy_or_credentials(self):
        prof = self.mod.resolve_profile(archetype="saas", name="Gate-batch")
        prof["benefit"] = "Grow 5 and 1,234.50 and 1,234.50"
        prof["verified_numbers"] = ["5"]
        with patch.object(self.mod.NativeProbe, "request", return_value=None):
            expected = self.mod.generate_candidate_variants(prof, "headline", "example-model")
        issues = ["forbidden_internal_jargon:gate-batch", "unverified_number:1,234.50",
                  "unverified_number:1,234.50"]
        self.assertEqual([row["issues"] for row in expected["results"]], [issues, issues])

        for rejected in ([[1, 2], [1, 2]], [[True], []], [[2, 1], []], [[3], []], [[]]):
            with self.subTest(rejected=rejected):
                result = {"schema_version": 1, "result": {"issues": [4, 4], "rejected": rejected,
                                                          "widths": [[1, 8, 8]] * 2}}
                receipt = subprocess.CompletedProcess([], 0, json.dumps(result).encode(), b"")
                with patch.dict("os.environ", {"OPENROUTER_API_KEY": "synthetic-key"}, clear=True), \
                     patch.object(self.mod.NativeProbe, "available", return_value=True), \
                     patch.object(self.mod, "open_provider_request", side_effect=AssertionError("network")), \
                     patch("subprocess.run", return_value=receipt) as run:
                    actual = self.mod.generate_candidate_variants(prof, "headline", "example-model")
                self.assertEqual(actual, expected)
                run.assert_called_once()
                command, = run.call_args.args
                self.assertEqual(command[-2:], ["--completion-probe", "marketing-copy-claims"])
                self.assertNotIn("OPENROUTER_API_KEY", run.call_args.kwargs["env"])
                self.assertEqual(json.loads(run.call_args.kwargs["input"]), {
                    "version": 5, "fields": [[54, 21, 43] + [-1]*5, [46, 18, 57] + [-1]*5],
                    "claims": [["5", "1,234.50", "1,234.50"]] * 2,
                    "verified": ["5"],
                })

    def test_numeric_runs_preserve_word_boundaries_and_reject_invalid_partitions(self):
        variants = [{"headline": "Private 1,234.50,٦٧ 1.2.3 42x x11 9_2 ١,٢٣٤", "cta": "Go"},
                    {"headline": "3,12,345 3,12,345", "cta": ""}]
        ledger = ["1234.50", "3", "١٢٣٤"]
        expected = [self.mod._local_copy_variant(v, ledger) for v in variants]
        self.assertEqual(expected[0]["issues"], ["unverified_number:٦٧", "unverified_number:1.2"])
        self.assertEqual(expected[1]["issues"], ["missing_cta"] + ["unverified_number:12,345"] * 2)
        widths = [[8, 2, 3, 1, 5], [1, 6, 1, 6]]
        receipt = {"issues": [0, 2], "rejected": [[1, 2], [1, 3]], "widths": widths}
        with patch.object(self.mod.NativeProbe, "request", return_value=receipt) as send:
            with patch.object(self.mod, "_local_copy_variant", side_effect=AssertionError("lost batch")):
                self.assertEqual(self.mod._validate_copy_batch(variants, ledger), expected)
            send.assert_called_once()
            self.assertEqual(send.call_args.args[-1]["claims"],
                             [["1,234.50,٦٧", "1.2.3", "١,٢٣٤"], ["3,12,345"] * 2])
            self.assertNotIn("Private", str(send.call_args))
            for invalid in (None, [], [True], [8, 2, 1, 1, 1, 5], [1, 6, 2, 3, 1, 5],
                            [8, 2, 5, 5], widths[0] + [1], [8, 2, 3, 1, 0]):
                send.return_value = dict(receipt, widths=[invalid, widths[1]])
                with patch.object(self.mod, "_local_copy_variant", wraps=self.mod._local_copy_variant) as local:
                    self.assertEqual(self.mod._validate_copy_batch(variants, ledger), expected)
                    self.assertEqual(local.call_count, 2)

    def test_long_punctuated_series_keeps_grouping_across_copy_and_profile(self):
        from support import marketing_catalog as catalog
        series = ",".join(["1,234.50,٦٧"] * 5)
        text = "Private " + series
        widths = [8, 2] * 5
        allowed = ["1234.50"]
        variant = {"headline": text, "cta": "Try"}
        expected = self.mod._local_copy_variant(variant, allowed)
        self.assertEqual(expected["issues"], ["unverified_number:٦٧"] * 5)
        reply = {"issues": [0], "rejected": [[1, 3, 5, 7, 9]], "widths": [widths]}
        with (patch.object(self.mod.NativeProbe, "available", return_value=True),
              patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe):
            with patch.object(self.mod, "_local_copy_variant", side_effect=AssertionError("lost copy batch")):
                self.assertEqual(self.mod.validate_copy_variant(variant, allowed), expected)
            probe.assert_called_once()
            self.assertEqual(probe.call_args.args[-1]["claims"], [[series]])
            self.assertNotIn("Private", str(probe.call_args))
            probe.return_value = {"selected": [0, 2], "widths": widths}
            with patch.object(catalog, "_ledger_tokens", side_effect=AssertionError("lost ledger batch")):
                self.assertEqual(catalog._profile_ledger(text, allowed), [*allowed, "٦٧"])
                layout, local, _ = catalog._layout_ledger(allowed, text, False)
                self.assertIsNone(local)
                self.assertEqual(layout, {"defaults": allowed, "runs": [series]})
                self.assertEqual(catalog._ranked_values(layout, probe.return_value), [*allowed, "٦٧"])
            self.assertEqual(probe.call_args.args[-1], layout)
            for bad in (None, dict(reply, widths=[[1, 6, 2] * 5]), dict(reply, rejected=[[]])):
                probe.return_value = bad
                self.assertEqual(self.mod.validate_copy_variant(variant, allowed), expected)
            probe.reset_mock()
            self.assertEqual(self.mod.validate_copy_variant(variant, allowed * 4333), expected)
            self.assertEqual(catalog._profile_ledger("1," * 4096 + "2", allowed), ["1", "1234.50", "2"])
            probe.assert_not_called()

    def test_medium_series_keeps_exact_rejections_and_validates_the_group_budget(self):
        from support import marketing_catalog as catalog
        series = ".".join(["١٢"] * 13)
        self.assertEqual(len(series), 38)
        widths = [5] * 6 + [2]
        variant = {"headline": "Private " + series, "cta": "Try"}
        ledger = ["١٢.١٢"]
        expected = self.mod._local_copy_variant(variant, ledger)
        self.assertEqual(expected["issues"], ["unverified_number:١٢"])
        reply = {"issues": [0], "rejected": [[6]], "widths": [widths]}
        with (patch.object(self.mod.NativeProbe, "available", return_value=True),
              patch.object(self.mod.NativeProbe, "request", return_value=reply) as send):
            with patch.object(self.mod, "_local_copy_variant", side_effect=AssertionError):
                self.assertEqual(self.mod.validate_copy_variant(variant, ledger), expected)
            self.assertEqual(send.call_args.args[-1]["claims"], [[series]])
            send.return_value = {"selected": [0, 7, 1], "widths": widths}
            with patch.object(catalog, "_ledger_tokens", side_effect=AssertionError):
                self.assertEqual(catalog._profile_ledger(series, ["8"]), ["8", "١٢", "١٢.١٢"])
            send.reset_mock()
            self.assertEqual(catalog._profile_ledger(series, ledger), ["١٢", "١٢.١٢"])
            self.assertEqual(self.mod.validate_copy_variant(variant, ledger * 4340), expected)
            for bad in ["9" * 33, "1," + "9" * 33, "9" * 30 + ",000"]:
                row = dict(variant, headline=bad)
                self.assertEqual(self.mod.validate_copy_variant(row, ledger),
                                 self.mod._local_copy_variant(row, ledger))
            send.assert_not_called()

    def test_dense_profile_charges_expanded_series_and_declines_stale_widths(self):
        from support import marketing_catalog as catalog
        base = ["8"]
        defaults = dict(catalog.ARCHETYPES["saas"]["defaults"], verified_numbers=base)
        series = "7," * 4096 + "٣"
        text = "Private\n|---| " + series + "\n```"
        reply = dict(primary=0, intro=0, signals=[True, False, True, False],
                     evidence=[False, False], selected=[1, 0, 4097], widths=[1] * 4097)
        with tempfile.TemporaryDirectory() as tmp:
            for response in (reply, None, dict(reply, widths=[1] * 4096), dict(reply, selected=[1, 0])):
                with (patch.object(self.mod.NativeProbe, "available", return_value=True),
                      patch.object(self.mod.NativeProbe, "request", return_value=response) as send,
                      patch.object(catalog, "_ledger_tokens", wraps=catalog._ledger_tokens) as local):
                    data = catalog._profile_evidence(Path(tmp), {}, text, text.lower(), defaults)
                    self.assertEqual(data["verified_numbers"], ["7", "8", "٣"])
                    self.assertTrue(data["signals"]["verifiable_numeric_table"])
                    self.assertEqual(local.call_count, int(response is not reply))
                    send.assert_called_once()
                    packet = send.call_args.args[-1]
                    self.assertEqual(packet["version"], 7)
                    self.assertEqual(packet["ledger"], {"defaults": base, "runs": [series]})
                    self.assertNotIn("Private", str(packet))
        self.assertIsNone(catalog._ledger_input(base, ["7," * 16384 + "٣"], layout=True))

    def test_grouped_claims_match_scalar_with_legacy_probe(self):
        variants = [{"headline": "1,000.50 1000.5 1,000.50", "cta": "Go"}]
        allowed = ["1000.50"]
        expected = [self.mod.validate_copy_variant(variants[0], allowed)]
        self.assertEqual(expected[0]["issues"], ["unverified_number:1000.5"])
        for reply in (None, {"rejected": [[1]]}, {"rejected": [[-1]]}):
            with patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe:
                self.assertEqual(self.mod._validate_copy_batch(variants, allowed), expected)
                probe.assert_called_once()

    def test_number_free_fields_and_malformed_masks(self):
        rows = [{"headline": "\u3000", "subhead": "GATE-BATCH", "cta": ""},
                {"headline": "private", "cta": "시작"}]
        expected = [self.mod._local_copy_variant(row, []) for row in rows]
        with patch.object(self.mod.NativeProbe, "request") as probe:
            for masks in ([7, 0], [True, 0], [256, 0], [-1, 0], [0], None):
                probe.return_value = {"issues": masks}
                self.assertEqual(self.mod._validate_copy_batch(rows, []), expected)
                self.assertEqual(probe.call_args.args[-1], {"version": 2, "fields": [
                    [0, 0, 2, -1, -1, -1, -1, -1], [7, 2, -1, -1, -1, -1, -1, -1]]})

    def test_large_ledger_shares_copy_frame(self):
        variant = {"headline": "١,٢٣٤ 1234", "cta": "Go"}
        ledger = ["5"] * 4349 + ["١٢٣٤"]
        expected = self.mod._local_copy_variant(variant, ledger)
        for reply in ({"rejected": [[1]]}, {"rejected": [[2]]}, None):
            with patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe:
                self.assertEqual(self.mod.validate_copy_variant(variant, ledger), expected)
                self.assertEqual(probe.call_args.args[2]["verified"], ledger)
        with patch.object(self.mod.NativeProbe, "request") as probe:
            self.assertEqual(self.mod.validate_copy_variant(variant, ledger + ["5"]), expected)
            probe.assert_not_called()

    def test_unicode_copy_exact_membership_and_bad_reply(self):
        variants = [{"headline": "٤٢ ١,٢٣٤ 42", "cta": "Go"}]
        allowed = ["١٢٣٤", "42"]
        expected = [self.mod.validate_copy_variant(variants[0], allowed)]
        for reply in ({"rejected": [[0]]}, {"rejected": [[False]]}, ["rejected"]):
            with patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe:
                self.assertEqual(self.mod._validate_copy_batch(variants, allowed), expected)
                probe.assert_called_once()

    def test_optimize_claims_fallback_for_legacy_unicode_and_long_rows(self):
        prof = self.mod.resolve_profile(archetype="saas", benefit="Grow ٤٢")
        with patch.object(self.mod.NativeProbe, "request", return_value=None) as probe:
            result = self.mod.generate_candidate_variants(prof, "headline", "example-model")
            self.assertIn("unverified_number:٤٢", result["results"][0]["issues"])
            probe.assert_called_once()
            probe.reset_mock()
            prof["benefit"] = " ".join(["42"] * 65)
            result = self.mod.generate_candidate_variants(prof, "headline", "example-model")
            self.assertEqual(result["results"][0]["issues"], ["unverified_number:42"] * 65)
        probe.assert_called_once()

    def test_copy_fields_share_space_and_preserve_json_scalar_spelling(self):
        variants = [{"headline": "한" * 12288, "cta": ""},
                    {"headline": 0, "subhead": 1.25, "cta": False},
                    {"headline": None, "subhead": "GATE-BATCH", "cta": True}]
        expected = [self.mod._local_copy_variant(v, ["0"]) for v in variants]
        reply = {"issues": [2, 0, 4], "rejected": [[], [1], []], "widths": [[], [1, 4], []]}
        with patch.object(self.mod.NativeProbe, "request", return_value=reply) as send:
            with patch.object(self.mod, "_local_copy_variant", side_effect=AssertionError("fallback")):
                actual = self.mod._validate_copy_batch(variants, ["0"])
            self.assertEqual(actual, expected)
            self.assertIs(actual[1]["variant"], variants[1])
            payload = send.call_args.args[-1]
            self.assertEqual(payload["claims"], [[], ["0", "1.25"], []])
            self.assertEqual([row[:2] for row in payload["fields"]], [[12288, 0], [1, 5], [4, 4]])
            self.assertNotIn("한", str(payload))
            send.return_value = None
            self.assertEqual(self.mod._validate_copy_batch(variants, ["0"]), expected)
            send.reset_mock()
            for v in (dict(variants[0], cta="x"), {"headline": [42], "cta": "Go"}):
                self.assertEqual(self.mod.validate_copy_variant(v, []), self.mod._local_copy_variant(v, []))
            send.assert_not_called()

    def test_set_ledger_and_incomplete_native_reports(self):
        variant = {"headline": "1,234 ٤٢ 42 42", "cta": ""}
        for ledger in ({"1234", "٤٢", 42, "private"}, frozenset({"1234", "٤٢"})):
            expected = self.mod._local_copy_variant(variant, ledger)
            with patch.object(self.mod.NativeProbe, "request") as probe:
                for mask, positions in ((2, [2, 3]), (0, [2, 3]), (2, []), (2, [2]), (2, [0, 2, 3])):
                    probe.return_value = {"issues": [mask], "rejected": [positions], "widths": [[5, 2, 2, 2]]}
                    self.assertEqual(self.mod.validate_copy_variant(variant, ledger), expected)
                self.assertEqual(probe.call_count, 5)
                payload = probe.call_args.args[-1]
                self.assertEqual(set(payload["verified"]) - {None}, {"1234", "٤٢"})
                self.assertNotIn("private", str(payload))
        with patch.object(self.mod.NativeProbe, "request", return_value={"issues": [0]}):
            self.assertEqual(self.mod.validate_copy_variant({}, [])["issues"], ["missing_headline", "missing_cta"])

    def test_mixed_copy_ledger_only_verifies_exact_strings(self):
        variant = {"headline": "42 ٤٢ 1,234 1", "cta": "Try"}
        ledger = [42, "٤٢", "1,234", True, None, 1.0, "private", "5" * 33]
        expected = self.mod._local_copy_variant(variant, ledger)
        reply = {"issues": [0], "rejected": [[0, 2, 3]], "widths": [[2, 2, 5, 1]]}
        with patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe:
            self.assertEqual(self.mod.validate_copy_variant(variant, ledger), expected)
            payload = probe.call_args.args[-1]
            self.assertEqual(payload["version"], 5)
            self.assertEqual(payload["verified"], [None, "٤٢"] + [None] * 6)
            probe.return_value = None
            self.assertEqual(self.mod.validate_copy_variant(variant, tuple(ledger)), expected)
            probe.reset_mock()
            with self.assertRaises(TypeError):
                self.mod.validate_copy_variant(variant, [[]])
            probe.assert_not_called()

    def test_single_copy_reuses_claim_probe_and_keeps_iterators_local(self):
        variant = {"headline": "Private ١,٢٣٤ 7 7", "cta": "Try"}
        check = self.mod.validate_copy_variant
        reply = {"issues": [0], "rejected": [[1, 2]], "widths": [[5, 1, 1]]}
        with patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe:
            expected = check(variant, iter(["١٢٣٤"]))
            probe.assert_not_called()
            self.assertEqual(check(variant, ["١٢٣٤"]), expected)
            probe.assert_called_once_with("--completion-probe", "marketing-copy-claims", {
                "version": 5, "fields": [[len(variant["headline"]), 3] + [-1]*6],
                "claims": [["١,٢٣٤", "7", "7"]], "verified": ["١٢٣٤"],
            })
            probe.return_value = {"issues": [True], "rejected": [[]]}
            self.assertEqual(check(variant, ["١٢٣٤"]), expected)
            probe.return_value = {"issues": [0], "rejected": [[True]]}
            self.assertEqual(check(variant, ["١٢٣٤"]), expected)

    def test_large_short_copy_batches_share_numeric_space_and_preserve_text_cap(self):
        variants = [{"headline": "7", "cta": "Try"}] * 512
        ledger = ["7"] * 256
        expected = [self.mod._local_copy_variant(v, ledger) for v in variants]
        check = self.mod._validate_copy_batch
        with patch.object(self.mod.NativeProbe, "request", return_value={
                "issues": [0] * 512, "rejected": [[]] * 512}) as send:
            with patch.object(self.mod, "_local_copy_variant", side_effect=AssertionError):
                self.assertEqual(check(variants, ledger), expected)
            send.assert_called_once()
            send.reset_mock()
            self.assertEqual(check(variants, ledger + ["8"]), expected)
            self.assertEqual(check(variants + variants[:1], ledger), expected + expected[:1])
            long = {"headline": "a" * 3072, "cta": "x"}
            self.assertEqual(check([long] * 512, []), [self.mod._local_copy_variant(long, [])] * 512)
            send.assert_not_called()

    def test_extended_copy_rows_charge_signals_and_recover_from_short_reply(self):
        variants = [{"headline": str(i), "cta": "Try"} for i in range(128)]
        ledger = ["7"] * 3712
        expected = [self.mod._local_copy_variant(v, ledger) for v in variants]
        reply = {"issues": [0] * 128, "rejected": [[] if i == 7 else [0] for i in range(128)]}
        with patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe:
            with patch.object(self.mod, "_local_copy_variant", side_effect=AssertionError):
                self.assertEqual(self.mod._validate_copy_batch(variants, ledger), expected)
            reply["issues"].pop()
            self.assertEqual(self.mod._validate_copy_batch(variants, ledger), expected)
            probe.reset_mock()
            self.assertEqual(self.mod._validate_copy_batch(variants, ledger + ["7"]), expected)
            self.assertEqual(self.mod._validate_copy_batch(variants + variants[:1], ledger),
                             expected + expected[:1])
            probe.assert_not_called()

    def test_shared_claim_templates_preserve_independent_issues_and_rejection_order(self):
        variants = [{"headline": "private " + ("١,٢٣٤ 7 7 " * 12 if i % 3 else "5.0 5 " * 18),
                     "cta": "" if i % 2 else "Try", "notes": i} for i in range(128)]
        variants[5]["subhead"] = "gate-batch"
        ledger = ["١٢٣٤", "5", False, "unrelated"]
        expected = [self.mod._local_copy_variant(v, ledger) for v in variants]
        order = [int(i % 3 != 0) for i in range(128)]
        groups = [[i for i, slot in enumerate(order) if slot == j] for j in range(2)]
        masks = [2 * (i % 2) + 4 * (i == 5) for i in range(128)]
        bad = [list(range(0, 36, 2)), [i for i in range(36) if i % 3]]
        reply = {"issues": masks, "widths": [[3, 1] * 18, [5, 1, 1] * 12],
                 "rejected": bad, "groups": groups}
        check = self.mod._validate_copy_batch
        with (patch.object(self.mod.NativeProbe, "request", return_value=reply) as send,
              patch.object(self.mod, "_local_copy_variant", side_effect=AssertionError("fallback"))):
            actual = check(variants, ledger)
            self.assertEqual(actual, expected)
            self.assertIs(actual[-1]["variant"], variants[-1])
            self.assertIsNot(actual[1]["issues"], actual[7]["issues"])
            send.assert_called_once()
            packet = send.call_args.args[-1]
            self.assertEqual(packet["version"], 6)
            self.assertEqual(packet["claims"], {"order": order,
                "templates": [["5.0", "5"] * 18, ["١,٢٣٤", "7", "7"] * 12]})
            self.assertNotIn("private", str(packet))
            self.assertNotIn("unrelated", str(packet))

        for broken in (dict(reply, groups=groups[::-1]), dict(reply, groups=[groups[0], [True, *groups[1][1:]]]),
                       dict(reply, groups=[groups[0], groups[1][1:]]), dict(reply, widths=[[1], []]),
                       dict(reply, rejected=[bad[0], []]), dict(reply, issues=masks[:-1]), None):
            with patch.object(self.mod.NativeProbe, "request", return_value=broken) as send:
                self.assertEqual(check(variants, ledger), expected)
                send.assert_called_once()
        # Reserve all 128 references and charge each unique token against 3840 slots.
        with patch.object(self.mod.NativeProbe, "request", return_value=reply) as send:
            self.assertEqual(check(variants, ledger + ["5"] * 3636), expected)
            send.assert_called_once()
            send.reset_mock()
            self.assertEqual(check(variants, ledger + ["5"] * 3637), expected)
            send.assert_not_called()

    def test_shared_fields_keep_distinct_headlines_rejections_and_mask_order(self):
        variants = [dict(headline=f"private {i + 10}", subhead="١,٢٣٤ 7 7 " * 12,
                         cta="Go 5" if i % 2 == 0 else "Go 9") for i in range(128)]
        variants[1]["headline"] += " gate-batch"
        ledger = ["١٢٣٤", "5"]
        expected = [self.mod._local_copy_variant(v, ledger) for v in variants]
        self.assertEqual(expected[1]["issues"], ["forbidden_internal_jargon:gate-batch",
                         "unverified_number:11"] + ["unverified_number:7"] * 24 + ["unverified_number:9"])
        templates = [["10"], ["١,٢٣٤", "7", "7"] * 12, ["5"], ["11"], ["9"]]
        templates.extend([[str(i + 10)] for i in range(2, 128)])
        order = [0, 1, 2, 3, 1, 4]
        for i in range(2, 128):
            order.extend([i + 3, 1, 4 if i % 2 else 2])
        bad = [[0], [i for i in range(36) if i % 3], []] + [[0] for _ in templates[3:]]
        rejected_fields = [[slot for slot in order[i:i + 3] if bad[slot]] for i in range(0, len(order), 3)]
        plan = dict(issues=[0, 4] + [0] * 126, rejected=bad, rejected_fields=rejected_fields,
                    widths=[[len(n) for n in row] for row in templates])
        check = self.mod._validate_copy_batch
        with (patch.object(self.mod.NativeProbe, "request", return_value=plan) as send,
              patch.object(self.mod, "_numeric_runs", wraps=self.mod._numeric_runs) as scan,
              patch.object(self.mod, "_local_copy_variant", side_effect=AssertionError("fallback"))):
            actual = check(variants, ledger)
            self.assertEqual(actual, expected)
            self.assertIs(actual[1]["variant"], variants[1])
            self.assertEqual(scan.call_count, 128 + 1 + 2)
            send.assert_called_once()
            packet = send.call_args.args[-1]
            self.assertEqual(packet["version"], 7)
            self.assertEqual(packet["claims"], dict(templates=templates, order=order))
            self.assertNotIn("private", str(packet))
            self.assertNotIn("gate-batch", str(packet))
        for first in ([1, 0], [0], [0, True], [0, 1, 2], [0, -1]):
            broken = dict(plan, rejected_fields=[first, *rejected_fields[1:]])
            with patch.object(self.mod.NativeProbe, "request", return_value=broken):
                self.assertEqual(check(variants, ledger), expected)
        # 384 references plus 166 distinct run entries in the 3840-slot frame.
        with patch.object(self.mod.NativeProbe, "request", return_value=plan) as send:
            self.assertEqual(check(variants, ledger + ["5"] * 3288), expected)
            send.assert_called_once()
            send.reset_mock()
            self.assertEqual(check(variants, ledger + ["5"] * 3289), expected)
            send.assert_not_called()

    def test_interleaved_numeric_columns_bind_repeated_rejections_in_every_original_position(self):
        side, center = ["7"] * 34, ["١,٢٣٤", "1.2.3"] * 17
        variants, templates, order, plan = [], [], [], []
        for i in range(128):
            price, quantity = [str(100 + i)], [str(500 + i)]
            variants.append(dict(headline="private " + " ".join(side + price + center + quantity + side),
                                 cta="Try" if i else ""))
            if i == 0:
                templates.extend([side, price, center, quantity])
                row = [0, 1, 2, 3, 0]
            else:
                row = [0, len(templates), 2, len(templates) + 1, 0]
                templates.extend([price, quantity])
            order.extend(row)
            plan.append(row)
        ledger = ["١٢٣٤", "1.2", "unrelated"]
        expected = [self.mod._local_copy_variant(row, ledger) for row in variants]
        widths = [list(map(len, row)) for row in templates]
        widths[2] = [5, 3, 1] * 17
        bad = [list(range(len(row))) for row in templates]
        bad[2] = list(range(2, 51, 3))
        good = dict(issues=[2] + [0] * 127, rejected=bad, widths=widths, rejected_fields=plan)
        for reply in (good, dict(good, rejected_fields=[plan[0][:-1], *plan[1:]]),
                      dict(good, rejected_fields=[plan[0][::-1], *plan[1:]]),
                      dict(good, rejected_fields=[[False, *plan[0][1:]], *plan[1:]]),
                      dict(good, widths=[*widths[:2], [5, 1, 3] * 17, *widths[3:]]),
                      dict(good, rejected=[*bad[:2], [], *bad[3:]]), None):
            with patch.object(self.mod.NativeProbe, "request", return_value=reply) as send, \
                 patch.object(self.mod, "_local_copy_variant", wraps=self.mod._local_copy_variant) as local:
                result = self.mod._validate_copy_batch(variants, ledger)
                self.assertTrue(result == expected)
                self.assertEqual(local.call_count, 0 if reply is good else 128)
                self.assertIs(result[1]["variant"], variants[1])
                send.assert_called_once()
                data = send.call_args.args[-1]
                self.assertEqual(data["version"], 9)
                self.assertEqual(data["claims"], dict(blocks=templates, order=order))
                self.assertNotIn("private", str(data))
                self.assertNotIn("unrelated", str(data))

    def test_interleaved_columns_charge_each_reference_and_keep_overflow_local(self):
        rows = [dict(headline="7 " * 34 + f"{i+100} " + "8 " * 34 + f"{i+500} " + "7 " * 34, cta="Try")
                for i in range(128)]
        # 3840 slots minus 640 references, 256 unique values and two shared blocks of 34.
        ledger = ["7"] * 2876
        expected = [self.mod._local_copy_variant(row, ledger) for row in rows]
        with patch.object(self.mod.NativeProbe, "request", return_value=None) as send:
            self.assertTrue(self.mod._validate_copy_batch(rows, ledger) == expected)
            send.assert_called_once()
            send.reset_mock()
            self.assertTrue(self.mod._validate_copy_batch(rows, ledger + ["7"]) == expected)
            send.assert_not_called()

    def test_shared_body_keeps_numeric_runs_between_distinct_ends_in_one_ledger(self):
        body = ["١,٢٣٤", "1.2.3", "7"] * 12
        ledger = ["١٢٣٤", "1.2", "not numeric"]
        for align_right in (False, True):
            variants, templates, order = [], [], []
            for i in range(128):
                start, end = [str(100 + i)], [str(500 + i)]
                if i % 2:
                    (start if align_right else end).append(str(800 + i))
                variants.append(dict(headline="private " + " ".join(start + body + end),
                                     cta="Try" if i != 4 else "", meta=i))
                order.extend([len(templates), 1, len(templates) + 1 + (i == 0)])
                templates.append(start)
                if i == 0:
                    templates.append(body)
                templates.append(end)
            expected = [self.mod._local_copy_variant(row, ledger) for row in variants]
            widths = [[len(n) for n in row] for row in templates]
            widths[1] = [5, 3, 1, 1] * 12
            rejected = [list(range(len(row))) for row in templates]
            rejected[1] = [i for i in range(48) if i % 4 >= 2]
            plan = [order[i:i + 3] for i in range(0, len(order), 3)]
            good = dict(issues=[2 if i == 4 else 0 for i in range(128)], widths=widths,
                        rejected=rejected, rejected_fields=plan)
            for reply in (good, dict(good, widths=[widths[0], [5, 1, 3, 1] * 12, *widths[2:]]),
                          dict(good, rejected=[rejected[0], [], *rejected[2:]]),
                          dict(good, rejected_fields=[plan[0][::-1], *plan[1:]]), None):
                with patch.object(self.mod.NativeProbe, "request", return_value=reply) as send, \
                     patch.object(self.mod, "_local_copy_variant", wraps=self.mod._local_copy_variant) as local:
                    result = self.mod._validate_copy_batch(variants, ledger)
                    self.assertEqual(result, expected)
                    self.assertEqual(local.call_count, 0 if reply is good else 128)
                    self.assertIs(result[4]["variant"], variants[4])
                    self.assertIsNot(result[4]["issues"], result[5]["issues"])
                    send.assert_called_once()
                    packet = send.call_args.args[-1]
                    self.assertEqual(packet["version"], 7)
                    self.assertEqual(packet["claims"], dict(templates=templates, order=order))
                    self.assertNotIn("private", str(packet))
                    self.assertNotIn("not numeric", str(packet))

    def test_shared_body_charges_references_and_all_three_parts(self):
        variants = [dict(headline=f"{100+i} " + "7 " * 36 + str(500+i), cta="Try") for i in range(128)]
        # 3840 slots, 384 references, 256 distinct ends and 36 shared claims.
        ledger = ["7"] * 3164
        expected = [self.mod._local_copy_variant(row, ledger) for row in variants]
        with patch.object(self.mod.NativeProbe, "request", return_value=None) as send:
            self.assertEqual(self.mod._validate_copy_batch(variants, ledger), expected)
            send.assert_called_once()
            send.reset_mock()
            self.assertEqual(self.mod._validate_copy_batch(variants, ledger + ["7"]), expected)
            send.assert_not_called()

    def test_common_numeric_edges_keep_distinct_messages_and_repeated_rejections(self):
        repeated = ["١,٢٣٤", "7", "7"] * 12
        allowed = ["١٢٣٤", "5"]
        check = self.mod._validate_copy_batch
        for cut in (0, 15, 36):
            prefix, suffix = repeated[:cut], repeated[cut:]
            pieces = [prefix, *[[str(i)] for i in range(128)], suffix]
            rows = [{"headline": "private " + " ".join(prefix + [str(i)] + suffix),
                     "cta": "" if i == 4 else "Try"} for i in range(128)]
            expected = [self.mod._local_copy_variant(r, allowed) for r in rows]
            bad = [[j for j, s in enumerate(part) if s.replace(",", "") not in allowed] for part in pieces]
            plan = [[k for k in (0, i + 1, 129) if bad[k]] for i in range(128)]
            valid = dict(issues=[2 if i == 4 else 0 for i in range(128)],
                         widths=[list(map(len, part)) for part in pieces], rejected=bad, rejected_fields=plan)
            with patch.object(self.mod.NativeProbe, "request", return_value=valid) as send, \
                 patch.object(self.mod, "_local_copy_variant", side_effect=AssertionError("fallback")):
                actual = check(rows, allowed)
                self.assertEqual(actual, expected)
                self.assertIs(actual[-1]["variant"], rows[-1])
                self.assertIsNot(actual[0]["issues"], actual[1]["issues"])
                send.assert_called_once()
                packet = send.call_args.args[-1]
                self.assertEqual(packet["version"], 8)
                self.assertEqual(packet["claims"], {"parts": pieces})
                self.assertNotIn("private", str(packet))
            for broken in (dict(valid, rejected_fields=[plan[0][::-1], *plan[1:]]),
                           dict(valid, rejected_fields=plan[:-1]), dict(valid, rejected=bad[:-1]),
                           dict(valid, widths=valid["widths"][:-1]), None):
                with patch.object(self.mod.NativeProbe, "request", return_value=broken), \
                     patch.object(self.mod, "_local_copy_variant", wraps=self.mod._local_copy_variant) as local:
                    self.assertEqual(check(rows, allowed), expected)
                    self.assertEqual(local.call_count, 128)

    def test_claim_edge_budget_charges_both_references_and_every_middle(self):
        rows = [dict(headline="7 " * 36 + str(i), cta="Go") for i in range(128)]
        # 3840 slots less 256 references, 36 prefix claims and 128 individual claims.
        ledger = ["7"] * 3420
        expected = [self.mod._local_copy_variant(r, ledger) for r in rows]
        with patch.object(self.mod.NativeProbe, "request", return_value=None) as send:
            self.assertEqual(self.mod._validate_copy_batch(rows, ledger), expected)
            send.assert_called_once()
            send.reset_mock()
            self.assertEqual(self.mod._validate_copy_batch(rows, ledger + ["7"]), expected)
            send.assert_not_called()

    def test_group_separators_use_spare_slots_without_widening_ledger(self):
        wide = "١٢" + ",٣٤٥" * 10
        variant = {"headline": wide + " 7", "cta": "Try"}
        ledger = [wide.replace(",", "")] * 4349
        check = self.mod.validate_copy_variant
        expected = check(variant, iter(ledger))
        for reply in ({"issues": [0], "rejected": [[1]]}, None, {"issues": [0], "rejected": [[2]]}):
            with patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe:
                self.assertEqual(check(variant, ledger), expected)
                self.assertEqual(probe.call_args.args[-1]["claims"], [[wide, "7"]])
        with patch.object(self.mod.NativeProbe, "request") as probe:
            self.assertEqual(check(variant, ledger + ["0"]), expected)
            too_long = {"headline": "1" * 30 + ",000", "cta": "Try"}
            self.assertEqual(check(too_long, []), check(too_long, iter([])))
            probe.assert_not_called()

    def test_copy_shared_budget_preserves_positions_and_fallback(self):
        row = {"headline": "42 " * 1024, "subhead": "42 " * 1024, "cta": "Try"}
        tail = {"headline": "7 " * 2047 + "٤٢", "cta": "Try"}
        variants = [row, tail]
        allowed = ["42", "7"]
        expected = [self.mod.validate_copy_variant(v, allowed) for v in variants]
        with patch.object(self.mod.NativeProbe, "request", return_value={"rejected": [[], [2047]]}) as probe:
            self.assertEqual(self.mod._validate_copy_batch(variants, allowed), expected)
            probe.assert_called_once()
            probe.return_value = {"rejected": [[], [2048]]}
            self.assertEqual(self.mod._validate_copy_batch(variants, allowed), expected)
            probe.reset_mock()
            extra = {"headline": "9", "cta": "Try"}
            self.assertEqual(self.mod._validate_copy_batch(variants + [extra], allowed),
                             expected + [self.mod.validate_copy_variant(extra, iter(allowed))])
            probe.assert_not_called()

    def test_keyword_campaigns_bind_private_terms_and_merge_duplicate_query_keys_once(self):
        import urllib.parse

        profile = self.mod.resolve_profile(archetype="devtool")
        profile.update(name="비밀 {A} + C", pain="private & café / 😀\0", category="x\ny",
                       url="https://example.invalid/a?x=%2F&utm_term=old&lang=한&blank=&%78=new+item"
                           "&utm_source=custom&Lang=Other&utm_term=old2#place")
        generate = self.mod.generate_keywords_for_profile
        for tier, lang, indices in (("all", "all", list(range(8))), ("all", "ko", [1, 3, 5, 7]),
                                    ("comparison", "all", [4, 5]), ("activation", "all", [6, 7])):
            with patch.object(self.mod.NativeProbe, "available", return_value=False), \
                 patch.object(self.mod.NativeProbe, "request", return_value=None):
                expected = generate(profile, tier, lang)
            plan = {"selected": indices, "order": [7, 3, 6, 0, 9, 1, 2]}
            with patch.object(self.mod.NativeProbe, "available", return_value=True), \
                 patch.object(self.mod.NativeProbe, "request", return_value=plan) as send, \
                 patch.object(self.mod, "build_utm_url", side_effect=AssertionError("per-link merge")), \
                 patch.object(urllib.parse, "parse_qsl", wraps=urllib.parse.parse_qsl) as parse:
                self.assertEqual(generate(profile, tier, lang), expected)
                parse.assert_called_once()
                send.assert_called_once_with("--completion-probe", "marketing-keyword-templates",
                                             {"campaign": [4, 3, 5, 4, 0, 6, 3], "filters": [tier, lang]})

    def test_campaign_query_rejects_stale_overwrites_and_invalid_routes(self):
        profile = self.mod.resolve_profile(archetype="saas")
        profile["url"] = "https://example.invalid/?utm_medium=old&x=1&x=2&y=3"
        generate = self.mod.generate_keywords_for_profile
        with patch.object(self.mod.NativeProbe, "available", return_value=False), \
             patch.object(self.mod.NativeProbe, "request", return_value=None):
            expected = generate(profile, "workflow")
        plan = {"selected": [2, 3], "order": [1, 6, 7, 0, 2, 3]}
        for bad in (None, {}, dict(plan, selected=[2]), dict(plan, selected=[3, 2]),
                    dict(plan, order=[1, 5, 7, 0, 2, 3]), dict(plan, order=[1, 6, 7, 2, 0, 3]),
                    dict(plan, order=[1, 7, 6, 0, 2, 3]), dict(plan, order=[1, 6, 7, False, 2, 3]),
                    dict(plan, order=[1, 6, 7, 0, 2, -1]), dict(plan, order=[1, 6, 7, 0, 2, 8]),
                    dict(plan, order=[1, 6, 7, 0, 2, 2]), dict(plan, order=[1, 6, 7, 0, 2])):
            with patch.object(self.mod.NativeProbe, "available", return_value=True), \
                 patch.object(self.mod.NativeProbe, "request", return_value=bad) as send, \
                 patch.object(self.mod, "build_utm_url", wraps=self.mod.build_utm_url) as render:
                self.assertEqual(generate(profile, "workflow"), expected)
                self.assertEqual(render.call_count, 2)
                self.assertEqual(send.call_args_list[0].args[-1]["campaign"], [1, 4, 4, 5])

    def test_campaign_query_boundary_and_unknown_filters_keep_python_semantics(self):
        profile = self.mod.resolve_profile(archetype="game")
        generate = self.mod.generate_keywords_for_profile
        for size in (0, 512, 513):
            profile["url"] = "/start?" + "&".join(f"k={i}" for i in range(size))
            with patch.object(self.mod.NativeProbe, "available", return_value=False), \
                 patch.object(self.mod.NativeProbe, "request", return_value=None):
                expected = generate(profile, lang="en")
            plan = {"selected": [0, 2, 4, 6], "order": ([size + 3] if size else []) + [0, 1, 2, 3]}
            with patch.object(self.mod.NativeProbe, "available", return_value=True), \
                 patch.object(self.mod.NativeProbe, "request", return_value=plan) as send, \
                 patch.object(self.mod, "build_utm_url", wraps=self.mod.build_utm_url) as render:
                self.assertEqual(generate(profile, lang="en"), expected)
                self.assertEqual(render.call_count, 4 if size > 512 else 0)
                self.assertEqual("campaign" in send.call_args_list[0].args[-1], size <= 512)
        profile["url"] = "https://[invalid"
        with patch.object(self.mod.NativeProbe, "available", return_value=True), \
             patch.object(self.mod.NativeProbe, "request", return_value=None):
            self.assertEqual(generate(profile, "unknown"), [])

    def test_keywords_cli_batches_template_filters_and_keeps_utm_rendering(self):
        args = ["keywords", "--archetype", "ecommerce", "--name", "Desk Craft",
                "--tier", "comparison", "--lang", "ko", "--url", "https://example.com/?source=A#trial"]
        def keywords():
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(self.mod.main(args), 0)
            return json.loads(out.getvalue())

        with patch.object(self.mod.NativeProbe, "request", return_value=None):
            expected = keywords()
        self.assertEqual(len(expected), 1)
        self.assertIn("source=A&", expected[0]["utm_url"])
        self.assertTrue(expected[0]["utm_url"].endswith("#trial"))
        for reply in ({"selected": [5]}, {"selected": [True]}, {"selected": [8]}, {"selected": [5, 5]}):
            with self.subTest(reply=reply), patch.object(self.mod.NativeProbe, "request", return_value=reply) as probe:
                self.assertEqual(keywords(), expected)
                probe.assert_called_once_with("--completion-probe", "marketing-keyword-templates", {
                    "catalog": 1,
                    "filters": ["comparison", "ko"],
                })

    def test_localized_keyword_templates_share_ids_and_preserve_repeated_rows(self):
        tags = [("비교", "한국어"), ("비교", "영어"), ("비교", "한국어"), ("all", "한국어")]
        for selected in ([0, 1, 2], [0, 2], [], [3], [True], [0, 0], None):
            with patch.object(self.mod.NativeProbe, "request", return_value={"selected": selected}) as send:
                self.assertEqual(self.mod.keyword_template_indices(tags, "비교", "all"), [0, 1, 2])
                send.assert_called_once_with("--completion-probe", "marketing-keyword-templates", {
                    "pairs": [[1, 2], [1, 3], [1, 2], [0, 2]], "match": [1, 0]})
        with patch.object(self.mod.NativeProbe, "request", return_value={"selected": []}) as send:
            self.assertEqual(self.mod.keyword_template_indices(tags * 128, "없음", "기타"), [])
            self.assertEqual(send.call_args.args[-1]["match"], [4, 5])
            send.reset_mock()
            self.assertEqual(self.mod.keyword_template_indices(tags * 129, "없음", "기타"), [])
            send.assert_not_called()

    def test_custom_keyword_order_keeps_explicit_tags(self):
        tags = [("activation", "ko"), ("workflow", "en")]
        with patch.object(self.mod.NativeProbe, "request", return_value=None) as probe:
            self.assertEqual(self.mod.keyword_template_indices(tags, "workflow", "all"), [1])
            probe.assert_called_once_with("--completion-probe", "marketing-keyword-templates", {
                "tags": tags, "filters": ["workflow", "all"],
            })

    def test_funnel_probe_uses_numeric_counts_and_preserves_diagnosis(self):
        row = {"landing_view": 100, "value_engaged": 25, "activation_click": 7,
               "account_connected": 2, "private_notes": "fixture text"}
        with patch.object(self.mod.NativeProbe, "request", return_value=None):
            fallback = self.mod.diagnose_bottleneck(row)
        self.assertEqual(fallback[0], "onboarding_signup_drop")
        with patch.object(self.mod.NativeProbe, "request", return_value={"stage": 2}) as probe:
            self.assertEqual(self.mod.diagnose_bottleneck(row), fallback)
        probe.assert_called_once_with("--completion-probe", "marketing-funnel-stage", {
            "counts": [100, 25, 7, 2], "thresholds": [0.25, 0.28, 0.40],
        })
        for stale in ({"stage": True}, {"stage": 3}, {"stage": 0}, ["stage"]):
            with patch.object(self.mod.NativeProbe, "request", return_value=stale):
                self.assertEqual(self.mod.diagnose_bottleneck(row), fallback)
        with patch.object(self.mod.NativeProbe, "request") as probe:
            self.assertEqual(self.mod.diagnose_bottleneck(
                {**row, "landing_view": 2**53 + 1}
            )[0], "headline_intent_mismatch")
            probe.assert_not_called()

    def test_full_seo_readiness_matches_all_signal_combinations(self):
        profile = self.mod.resolve_profile(archetype="devtool")
        audit = self.mod.evaluate_bot_appreciation
        weights = [14, 18, 14, 14, 10, 10, 10, 10]
        with patch.object(self.mod.NativeProbe, "request") as send:
            for mask in range(256):
                flags = [bool(mask & (1 << i)) for i in range(8)]
                profile["signals"] = dict(zip(profile["signals"], flags))
                send.return_value = None
                expected = audit(profile)
                on = sum(w for w, v in zip(weights[:5], flags) if v)
                off = sum(w for w, v in zip(weights[5:], flags[5:]) if v)
                reply = dict(scores=[on, off], missing=[i for i, v in enumerate(flags) if not v],
                             total=on + off, tenths=(on * 100 + 3) // 7)
                send.return_value = reply
                with patch("support.marketing_bot_lane.round", create=True, side_effect=AssertionError):
                    self.assertEqual(audit(profile), expected)
                send.assert_called_with("--completion-probe", "marketing-bot-score", {"version": 3, "signals": flags})
            for invalid in (dict(reply, total=99), dict(reply, tenths=True), dict(reply, tenths=999),
                            dict(reply, scores=[0, 0], total=0, tenths=0)):
                send.return_value = invalid
                self.assertEqual(audit(profile), expected)

    def test_bot_score_probe_uses_weights_and_preserves_full_report(self):
        profile = self.mod.resolve_profile(archetype="devtool")
        profile["signals"] = {"entity_definition": "fixture text", "decision_boundaries": [],
                              "external_third_party_citations": 1}
        with patch.object(self.mod.NativeProbe, "request", return_value=None):
            fallback = self.mod.evaluate_bot_appreciation(profile)
        self.assertEqual(fallback["bot_recommendation_score"], 24)
        valid = {"scores": [14, 10], "missing": [1, 2, 3, 4, 5, 6]}
        with patch.object(self.mod.NativeProbe, "request", return_value=valid) as probe:
            self.assertEqual(self.mod.evaluate_bot_appreciation(profile), fallback)
        probe.assert_called_once_with("--completion-probe", "marketing-bot-score", {
            "version": 2, "signals": [True, False, False, False, False, False, False, True],
        })
        for invalid in ({"scores": [0, 0]}, {"scores": [0, 0], "missing": [1] * 6},
                        {"scores": [0, 0], "missing": [1, 2, 3, 4, 5, -1]}):
            with patch.object(self.mod.NativeProbe, "request", return_value=invalid):
                self.assertEqual(self.mod.evaluate_bot_appreciation(profile), fallback)
        with patch.object(self.mod.NativeProbe, "request", return_value={"scores": [True, 10]}):
            self.assertEqual(self.mod.evaluate_bot_appreciation(profile), fallback)

    def test_cli_entrypoints_work_for_any_archetype_and_repo(self):
        for argv in (
            ["discover", "--project", str(Path(__file__).resolve().parent.parent)],
            ["keywords", "--archetype", "ecommerce", "--name", "DeskCraft", "--lang", "ko"],
            ["funnel", "--archetype", "game", "--raw-visits", "5000", "--bot-share", "0.9999", "--demo"],
            ["bot-score", "--project", str(Path(__file__).resolve().parent.parent)],
            ["optimize", "--archetype", "mobile_app", "--name", "TodayWalk"],
        ):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = self.mod.main(argv)
            self.assertEqual(rc, 0)
            parsed = json.loads(buf.getvalue())
            self.assertTrue(parsed)


if __name__ == "__main__":
    unittest.main()
