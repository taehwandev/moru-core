"""Finding identity, claim provenance, source bindings and observed closure."""
import unittest

from agent_review_findings import build_re_review_summary, normalize_findings

A, B = 'a' * 64, 'b' * 64
SNAPSHOTS = {'app.py': {'sha256': B, 'status': 'modified'}}


class ReviewFindingsTests(unittest.TestCase):
    def finding(self, **changes):
        return {'id': 'F-1', 'file': 'app.py', 'line': 1, 'severity': 'high',
                'claim': 'synthetic bug', 'state': 'fixed', 'original_sha256': A, **changes}

    def observed(self, **changes):
        return {'F-1': {'after_pass': {'ok': True, 'id': 'c' * 32,
                                     'successful': True, 'tests_run': 1, **changes}}}

    def test_stable_ids_preserve_explicit_identity_and_untruncated_claims(self):
        raw = [{'file': 'app.py', 'line': 1, 'claim': 'x' * 300 + suffix} for suffix in ('a', 'b')]
        first = normalize_findings(raw)
        self.assertEqual([r['id'] for r in first], [r['id'] for r in normalize_findings(raw)])
        self.assertNotEqual(first[0]['id'], first[1]['id'])
        self.assertEqual(first[0]['claim'], first[1]['claim'])
        self.assertEqual('explicit', normalize_findings([{'id': 'explicit', 'claim': 'x'}])[0]['id'])

    def test_duplicate_explicit_identity_is_not_silently_conflated(self):
        with self.assertRaises(ValueError):
            normalize_findings([self.finding(), self.finding(claim='different issue')])

    def test_bare_pass_and_caller_hashes_never_close_a_finding(self):
        for verification in ({'outcome': 'pass'}, {'outcome': 'pass', 'source_sha256': B},
                             {'receipt_ref': 'a' * 32, 'execution_id': 'c' * 32, 'outcome': 'pass'}):
            with self.subTest(verification=verification):
                result = normalize_findings([self.finding(verification=verification)], source_snapshots=SNAPSHOTS)
                self.assertEqual('reopened', result[0]['state'])
        claimed_binding = self.finding(source_binding={'current_sha256': B},
                                      verification={'outcome': 'pass'})
        self.assertEqual('reopened', normalize_findings([claimed_binding])[0]['state'])

    def test_only_separately_observed_current_evidence_can_close(self):
        result = normalize_findings([self.finding(verification={'execution_id': 'c' * 32})],
            source_snapshots=SNAPSHOTS, observations=self.observed())
        self.assertEqual('resolved', result[0]['state'])
        self.assertEqual('c' * 32, result[0]['resolution_evidence']['id'])
        changed_id = normalize_findings([self.finding(verification={'execution_id': 'd' * 32})],
            source_snapshots=SNAPSHOTS, observations=self.observed())
        self.assertEqual('reopened', changed_id[0]['state'])

    def test_wrong_file_finding_hash_or_zero_claim_remains_unresolved(self):
        refs = [{'file': 'other.py'}, {'finding_id': 'other'}, {'source_sha256': A},
                {'tests_run': 0}, {'outcome': 'fail'}]
        for ref in refs:
            with self.subTest(ref=ref):
                result = normalize_findings([self.finding(verification=ref)],
                    source_snapshots=SNAPSHOTS, observations=self.observed())
                self.assertEqual('reopened', result[0]['state'])

    def test_missing_source_does_not_close_even_with_observed_test_facts(self):
        result = normalize_findings([self.finding(verification={'source_sha256': B})],
            source_snapshots={'app.py': {'status': 'deleted'}}, observations=self.observed())
        self.assertEqual('reopened', result[0]['state'])

    def test_changed_low_impact_prose_still_requires_observed_review(self):
        raw = self.finding(severity='low', verification={'kind': 'source_review'})
        self.assertEqual('reopened', normalize_findings([raw], source_snapshots=SNAPSHOTS)[0]['state'])
        observations = self.observed(kind='source_review', successful=False)
        self.assertEqual('resolved', normalize_findings([raw], source_snapshots=SNAPSHOTS,
                                                     observations=observations)[0]['state'])
        reproducible = {**raw, 'reproducible': True}
        self.assertEqual('reopened', normalize_findings([reproducible], source_snapshots=SNAPSHOTS,
                                                      observations=observations)[0]['state'])

    def test_before_fail_must_be_an_observed_failure_when_supplied(self):
        raw = self.finding(verification={'before_fail': {}, 'after_pass': {}})
        self.assertEqual('reopened', normalize_findings([raw], source_snapshots=SNAPSHOTS,
                                                      observations=self.observed())[0]['state'])
        observed = self.observed()
        observed['F-1']['before_fail'] = {'ok': True, 'successful': False, 'id': 'd' * 32}
        result = normalize_findings([raw], source_snapshots=SNAPSHOTS, observations=observed)
        self.assertEqual('resolved', result[0]['state'])

    def test_open_finding_tracks_initial_and_changed_source_for_re_review(self):
        initial = normalize_findings([{'id': 'F-1', 'file': 'app.py', 'claim': 'check'}],
                                     source_snapshots={'app.py': {'sha256': A, 'status': 'modified'}})
        self.assertEqual(A, initial[0]['source_binding']['original_sha256'])
        changed = normalize_findings(initial, source_snapshots=SNAPSHOTS)
        summary = build_re_review_summary(changed, provenance='caller')
        self.assertEqual('stale', changed[0]['state'])
        self.assertEqual(['F-1'], summary['unresolved_ids'])
        self.assertEqual(['app.py'], summary['changed_paths'])


class PacketProjectionTests(unittest.TestCase):
    def test_utf8_batch_keeps_whole_claim_id_and_declines_invalid_bindings(self):
        import base64
        import json
        from unittest.mock import patch
        import agent_review_findings as subject

        raw = [dict(file="app.py", line=7, claim="한😀" * 3000 + str(i)) for i in range(29)]
        raw.append("한😀" * 3000 + "plain")
        self.assertGreater(len(json.dumps(raw)), 1024 * 1024)
        args = dict(claim_bytes=8, source_snapshots=SNAPSHOTS)
        with patch.object(subject.NativeProbe, "available", return_value=False):
            expected = subject.normalize_findings(raw, **args)
        self.assertEqual({entry["claim"] for entry in expected}, {"한😀"})
        self.assertEqual(len({entry["id"] for entry in expected}), len(raw))
        altered = [dict(expected[0], file="wrong.py"), *expected[1:]]
        for reply in (expected, altered, expected[:-1], None):
            with (patch.object(subject.NativeProbe, "available", return_value=True),
                  patch.object(subject.NativeProbe, "request", return_value={"findings": reply}) as probe,
                  patch.object(subject, "_normalize", wraps=subject._normalize) as local):
                self.assertEqual(subject.normalize_findings(raw, **args), expected)
            self.assertEqual(local.call_count, 0 if reply is expected else len(raw))
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), 1024 * 1024)
            self.assertNotIn("raw_findings", payload)
            self.assertEqual(json.loads(base64.b64decode(payload["raw_findings_b64"] + "==")), raw)
        with (patch.object(subject.NativeProbe, "available", return_value=True),
              patch.object(subject.NativeProbe, "request", return_value=None) as probe):
            oversized = ["한😀" * 120000]
            self.assertEqual(subject.normalize_findings(oversized, **args)[0]["claim"], "한😀")
            self.assertEqual(probe.call_args.args[2]["raw_findings"], oversized)

    def test_large_finding_metadata_preserves_full_claim_ids_and_nested_references(self):
        import json
        from unittest.mock import patch
        import agent_review_findings as subject

        opaque = "한" * 70000
        before = dict(kind="test", outcome="fail", file="app.py", finding_id="F",
                      source_sha256=A, selector="test_x", receipt_ref="before",
                      execution_id="c" * 32, exit_code=1, tests_run=1, executed=1)
        after = dict(before, source_sha256=B, outcome="pass", receipt_ref="after",
                     execution_id="d" * 32, exit_code=0)
        raw = [dict(claim="한글" + suffix, file="app.py", line=9, symbol="f", extra=opaque)
               for suffix in ("first", "second")]
        raw.append(dict(finding_id="F", resolution="fixed", requires_verification=True,
                        severity="high", file="app.py", source_binding=dict(original_sha256=A, extra=opaque),
                        verification=dict(before_fail=dict(before, log=opaque), after_pass=dict(after, log=opaque))))
        observed = {"F": {"before_fail": dict(ok=True, successful=False, id="c" * 32),
                          "after_pass": dict(ok=True, successful=True, id="d" * 32, tests_run=1)}}
        self.assertGreater(len(json.dumps(raw)), 1024 * 1024)
        args = dict(claim_bytes=6, source_snapshots=SNAPSHOTS, observations=observed, compact=True)
        with patch.object(subject.NativeProbe, "available", return_value=False):
            expected = subject.normalize_findings(raw, **args)
        self.assertEqual(expected[0]["claim"], expected[1]["claim"])
        self.assertNotEqual(expected[0]["id"], expected[1]["id"])
        self.assertEqual(expected[-1]["state"], "resolved")
        false = [*expected[:2], dict(expected[-1], verification={"after_pass": {}})]
        for rows in (expected, false, None):
            with (patch.object(subject.NativeProbe, "available", return_value=True),
                  patch.object(subject.NativeProbe, "request", return_value={"findings": rows}) as probe,
                  patch.object(subject, "_normalize", wraps=subject._normalize) as local):
                self.assertEqual(subject.normalize_findings(raw, **args), expected)
            self.assertEqual(local.call_count, 1 if rows is expected else 4 if rows is false else 3)
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), 1024 * 1024)
            first, second, closed = payload["raw_findings"]
            self.assertEqual((first["claim"], second["claim"]), ("한글first", "한글second"))
            self.assertEqual(closed["verification"], {"before_fail": before, "after_pass": after})
            self.assertEqual(closed["source_binding"], {"original_sha256": A})
            self.assertEqual(payload["observations"], observed)
        self.assertIs(raw[-1]["verification"]["after_pass"]["log"], opaque)

    def test_observed_packet_binds_full_local_facts_without_transferring_test_lists(self):
        import json
        from unittest.mock import patch
        import agent_review_findings as subject

        ref = {"execution_id": "c" * 32, "selector": "test.case"}
        raw = [{"id": f"F{i}", "file": "app.py", "state": "fixed", "claim": "local",
                "verification": {"before_fail": {}, "after_pass": dict(ref, tests_run=int(i != 1))}}
               for i in range(20)]
        names = ["test.case." + "검" * 40 + str(i) for i in range(380)]
        after = dict(ok=True, successful=True, id="c" * 32, inputs_sha256=B, tests_run=len(names),
                     passed_ids=names, pattern="local pattern", test_directory="local directory")
        before = dict(ok=True, successful=False, id="d" * 32, failed_ids=names)
        self.assertGreater(len(json.dumps([before, after] * len(raw))), 1024 * 1024)

        def observe(*args, **kwargs):
            return before if kwargs.get("before") else after

        with (patch.object(subject.NativeProbe, "available", return_value=True),
              patch.object(subject.NativeProbe, "request", side_effect=AssertionError),
              patch.object(subject, "_observe", side_effect=observe) as reader):
            findings, summary = subject.collect_packet_findings(".", raw, SNAPSHOTS.get)
        self.assertEqual(reader.call_count, 40)
        self.assertEqual(summary["counts"]["resolved"], 19)
        self.assertEqual(findings[1]["reopen_reason"], "skip_only_or_zero_executed")
        self.assertEqual(findings[0]["resolution_evidence"]["tests_run"], len(names))
        self.assertIs(after["passed_ids"], names)

    def test_open_packet_batches_grouping_without_sending_unrelated_paths(self):
        from unittest.mock import patch
        import agent_review_findings as subject

        raw = [{"id": "F1", "file": "app.py"}, {"id": "F2", "file": "app.py"},
               {"id": "F3", "file": "gone.py"}]
        args = (".", raw, lambda path: SNAPSHOTS.get(path, {"status": "deleted"}))
        kwargs = {"changed_repo_paths": {"app.py", "unrelated.py"}}
        with patch.object(subject.NativeProbe, "available", return_value=False), patch.object(
                subject.NativeProbe, "request", return_value=None):
            expected = subject.collect_packet_findings(*args, **kwargs)
        entries, summary = expected
        self.assertEqual(summary["changed_paths"], ["app.py", "gone.py"])
        self.assertEqual(summary["stale_ids"], ["F3"])
        with (patch.object(subject.NativeProbe, "available", return_value=True),
              patch.object(subject.NativeProbe, "request", return_value={"findings": entries}) as probe,
              patch.object(subject, "_normalize", side_effect=AssertionError)):
            self.assertEqual(subject.collect_packet_findings(*args, **kwargs), expected)
        self.assertEqual(probe.call_count, 1)
        self.assertNotIn("unrelated.py", str(probe.call_args))

    def test_failed_receipts_keep_observation_order(self):
        from unittest.mock import patch
        import agent_review_findings as subject

        raw = [{"id": "F1", "file": "app.py", "state": "fixed",
                "verification": {"before_fail": {}, "after_pass": {}}},
               {"id": "F2", "file": "app.py"},
               {"id": "F3", "file": "gone.py", "state": "closed"}]
        args = (".", raw, SNAPSHOTS.get)
        options = {"changed_repo_paths": {"app.py"}}
        with (patch.object(subject.NativeProbe, "available", return_value=False),
              patch.object(subject.NativeProbe, "request", return_value=None)):
            entries, summary = subject.collect_packet_findings(*args, **options)
        self.assertEqual(summary["reopened_ids"], ["F1", "F3"])
        self.assertEqual(summary["changed_paths"], ["app.py"])
        self.assertEqual(entries[0]["reopen_reason"], "unobserved_verification")
        self.assertEqual(entries[2]["reopen_reason"], "missing_source_binding")
        reply = {"findings": entries}
        with (patch.object(subject.NativeProbe, "available", return_value=True),
              patch.object(subject.NativeProbe, "request", side_effect=[reply]) as probe,
              patch.object(subject, "_observe", wraps=subject._observe) as observe):
            self.assertEqual(subject.collect_packet_findings(*args, **options), (entries, summary))
        self.assertEqual([(call.args[2]["id"], call.kwargs.get("before", False))
                          for call in observe.call_args_list], [("F1", False), ("F1", True), ("F3", False)])
        self.assertEqual(probe.call_count, 1)
        self.assertEqual(probe.call_args.args[1], "review-findings-normalize")

    def test_before_failure_and_successful_after_pass_are_both_required(self):
        from unittest.mock import patch
        import agent_review_findings as subject

        raw = [{"id": "F", "file": "app.py", "state": "fixed",
                "verification": {"before_fail": {}, "after_pass": {}}}]
        passed = {"ok": True, "successful": True}
        failed = {"ok": True, "successful": False}
        for after, before, state in ((passed, failed, "resolved"), (passed, passed, "reopened"),
                                     (passed, {}, "reopened"), ({"ok": 0}, failed, "reopened"),
                                     ({}, failed, "reopened"), (failed, failed, "reopened")):
            with (self.subTest(after=after, before=before),
                  patch.object(subject.NativeProbe, "request", side_effect=AssertionError),
                  patch.object(subject, "_observe", side_effect=[after, before]) as observe):
                items, summary = subject.collect_packet_findings(".", raw, SNAPSHOTS.get)
            self.assertEqual(observe.call_count, 2)
            self.assertEqual(items[0]["state"], state)
            self.assertEqual(summary["counts"][state], 1)
            self.assertEqual("reopen_reason" in items[0], state == "reopened")
            self.assertEqual("resolution_evidence" in items[0], state == "resolved")

    def test_unobserved_packet_rejects_missing_fields_and_false_closure(self):
        from unittest.mock import patch
        from agent_review_findings import NativeProbe, collect_packet_findings

        args = (".", [{"id": "F", "file": "a", "claim": "open"}], lambda _: {})
        with patch.object(NativeProbe, "available", return_value=False), patch.object(
            NativeProbe, "request", return_value=None
        ):
            expected = collect_packet_findings(*args)
        row = expected[0][0]
        for bad in (dict(row, state="resolved"), dict(row, state=[]),
                    {k: v for k, v in row.items() if k != "file"},
                    {k: v for k, v in row.items() if k != "claimed_state"}):
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value={"findings": [bad]}
            ):
                self.assertEqual(expected, collect_packet_findings(*args))

    def test_summary_preserves_overlapping_groups_and_unresolved_order(self):
        from unittest.mock import patch
        import agent_review_findings as subject

        findings = [{"state": "resolved", "id": "hidden", "file": "private"},
                    {"state": "reopened", "id": "retry", "file": "private",
                     "source_binding": {"status": "missing_source"}},
                    {"state": "open", "id": "todo", "file": "elsewhere"}]
        with patch.object(subject.NativeProbe, "request", side_effect=AssertionError):
            result = build_re_review_summary(findings, provenance="review", changed_repo_paths={"private"})
        self.assertEqual(result["counts"], {"resolved": 1, "open": 1, "stale": 0, "reopened": 1})
        self.assertEqual(result["unresolved_ids"], ["retry", "todo"])
        self.assertEqual(result["stale_ids"], ["retry"])
        self.assertEqual(result["reopened_ids"], ["retry"])
        self.assertEqual(result["changed_paths"], ["private"])


if __name__ == '__main__':
    unittest.main()
