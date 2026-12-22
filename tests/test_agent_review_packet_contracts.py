"""Static cross-file contracts and compact added-source representation."""
import json
import unittest
from unittest.mock import patch
import test_agent_review_packet as fixture
from agent_review_packet import ReviewPacket


class ContractTests(unittest.TestCase):
    setUp = fixture.ReviewPacketTest.setUp
    write = fixture.ReviewPacketTest.write

    def test_shared_imports_resolve_once_after_guarded_reads_in_packet_order(self):
        import agent_review_packet_contracts as contracts

        self.write('api.py', 'class Box:\n    def run(self): pass\nclass Box: pass\n'
                   'def valid(a="hidden"): pass\nA = 1\nA = 2\nB = 3\nif flag: B = 4\nC = 5\n')
        self.write('other.py', 'from fast import *\nD = 1\n')
        fixture.git(self.root, 'add', 'api.py', 'other.py')
        self.write('app.py', 'from api import A, B, C, valid\ndef run(): return A, B, C, valid\n')
        self.write('big.py', 'from api import Box, C\nfrom other import D\n'
                   'def run(): return Box.run, C, D\n')
        paths = ['app.py', 'big.py']
        with patch.object(fixture.NativeProbe, 'available', return_value=False):
            expected = ReviewPacket.build(self.root, paths)
        self.assertEqual({r['symbol'] for r in expected['contracts']}, {'C', 'valid'})
        self.assertNotIn('hidden', ReviewPacket.render(expected))
        self.assertIn('Box.run', [r.get('symbol') for r in expected['omissions']])

        def plan(names):
            return {'actions': [dict(kind='imported', path='other.py' if name == 'D' else 'api.py',
                                    symbol=name) for name in names], 'omissions': []}

        plans = {'plans': [plan(['A', 'B', 'C', 'valid']), plan(['Box.run', 'C', 'D', 'Box'])]}
        valid = {'positions': [[None, None, 0, 3, None, None]]}
        for first, second in ((plans, valid), (plans, None), (plans, {'resolved': [[True]]}),
                              (plans, {'positions': [[0, 0, 0, True, 4, 1]]}),
                              (plans, {'positions': [[0, 0, 0, 1, 4, 1]]}),
                              (None, None), ({'plans': [plans['plans'][0]]}, None)):
            calls = []

            def respond(_, op, payload):
                if op == 'review-packet-contracts-plan':
                    calls.append(payload)
                    return first if len(calls) == 1 else second

            with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', side_effect=respond),
                  patch.object(contracts, '_contract_facts', wraps=contracts._contract_facts) as facts,
                  patch.object(contracts, '_resolve_index', wraps=contracts._resolve_index) as fallback):
                self.assertEqual(ReviewPacket.build(self.root, paths), expected)
            self.assertEqual([r['rel'] for r in calls[0]['batch']], paths)
            self.assertEqual(len(calls), 2 if first is plans else 1)
            if first is plans:
                self.assertEqual(facts.call_count, 4)
                self.assertEqual(calls[1]['targets'][0]['symbols'], ['A', 'B', 'C', 'valid', 'Box.run', 'Box'])
                self.assertNotIn('hidden', json.dumps(calls))
                self.assertEqual(fallback.call_count, 0 if second is valid else 1)

    def test_single_source_reuses_combined_diff_for_guarded_resolution_or_falls_back(self):
        import agent_review_packet_contracts as contracts

        self.write('api.py', 'class Box:\n    def run(self, arg="hidden"): pass\nA = 7\n')
        fixture.git(self.root, 'add', 'api.py')
        self.write('selected.py', 'from api import Box, A\r\ndef use():\r    return Box.run, A\n')
        fixture.git(self.root, 'add', 'selected.py')
        with patch.object(fixture.NativeProbe, 'available', return_value=False):
            expected = ReviewPacket.build(self.root, ['selected.py'])
        self.assertEqual([row['symbol'] for row in expected['contracts']], ['Box.run', 'A'])
        self.assertNotIn('hidden', ReviewPacket.render(expected))
        ops = ['--- a/selected.py', '+++ b/selected.py', '@@ -0,0 +1,3 @@', ['+', 3]]
        joint = {'line_ops': ops, 'definitions': [0], 'unindexed': True}
        for change, positions in ((joint, [2, 0, 1]), (joint, [1, 0, 1]), (None, None),
                                  ({**joint, 'line_ops': ops[:-1]}, None), ({**joint, 'definitions': [True]}, None)):
            calls = []

            def respond(_, op, payload):
                if op == 'normalize-lines':
                    calls.append(op)
                    self.assertEqual(payload['change']['definition_spans'], [(2, 3)])
                    return {'lines': [[], ['from api import Box, A', 'def use():', '    return Box.run, A']],
                            'change': change}
                if op == 'unified-diff':
                    calls.append(op)
                if op == 'review-packet-contracts-plan':
                    if 'targets' in payload:
                        calls.append('targets')
                        self.assertEqual(payload['targets'][0]['symbols'], ['Box.run', 'A', 'Box'])
                        return {'positions': [positions]}
                    calls.append('plan')
                    return {'actions': [dict(kind='imported', path='api.py', symbol=name)
                                        for name in ('Box.run', 'A', 'Box')], 'omissions': []}

            with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', side_effect=respond),
                  patch.object(contracts, '_resolve_index', wraps=contracts._resolve_index) as fallback):
                self.assertEqual(ReviewPacket.build(self.root, ['selected.py']), expected)
            self.assertEqual(fallback.call_count, int(positions != [2, 0, 1]))
            self.assertEqual(calls, ['normalize-lines', 'plan', 'targets'] if change is joint
                             else ['normalize-lines', 'unified-diff', 'plan'])

    def test_combined_snapshot_resolves_imports_when_normalization_declines(self):
        import agent_review_packet_contracts as contracts

        self.write('app.py', 'from fixtures import Fixture\ndef run(): return Fixture.make\n')
        self.write('added.py', (self.root / 'app.py').read_text())
        fixture.git(self.root, 'add', 'added.py')
        packet = fixture.packet_module
        head = fixture.git(self.root, 'rev-parse', 'HEAD')
        for path in ('app.py', 'added.py'):
            with patch.object(fixture.NativeProbe, 'available', return_value=False):
                expected = ReviewPacket.build(self.root, [path])
                snapshot = packet._load(self.root, path, head)
            self.assertEqual([s['symbol'] for s in expected['contracts']], ['Fixture.make'])
            item = dict(zip(('entry', 'current', 'previous', 'reason'), snapshot))
            page = {'head': head, 'loaded': {path: item}}
            valid = {'positions': [[2, 1]]}
            for initial, positions in ((page, valid), (page, None), (page, {'positions': [[1, 2]]}),
                                       (None, valid)):
                calls = []

                def respond(_, operation, payload):
                    if operation == 'review-packet-guard-load' and 'related' not in payload:
                        return initial
                    if operation == 'review-packet-contracts-plan':
                        if 'targets' in payload:
                            calls.append('positions')
                            self.assertEqual(payload['targets'][0]['symbols'], ['Fixture.make', 'Fixture'])
                            self.assertNotIn('fixture-marker', json.dumps(payload))
                            return positions
                        calls.append('plan')
                        return {'actions': [dict(kind='imported', path='fixtures.py', symbol=name)
                                            for name in ('Fixture.make', 'Fixture')], 'omissions': []}

                with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                      patch.object(fixture.NativeProbe, 'request', side_effect=respond),
                      patch.object(contracts, '_target_fallback', wraps=contracts._target_fallback) as local):
                    self.assertEqual(ReviewPacket.build(self.root, [path]), expected)
                combined = initial is page and path == 'app.py'
                self.assertEqual(calls, ['plan', 'positions'] if combined else ['plan'])
                self.assertEqual(local.call_count, int(not combined or positions is not valid))

    def test_large_import_tree_keeps_parent_identity_without_qualified_expansion(self):
        import agent_review_packet_contracts as contracts

        parent = '한' * 128
        source = f'class {parent}:\n' + ''.join(f'    def f{i}(self): pass\n' for i in range(1600))
        self.assertLess(len(source.encode()), 256 * 1024)
        symbol = f'{parent}.f1599'
        sources = [(f'{i}.py', f'from api import {parent}\ndef use(): return {symbol}\n', ['use'])
                   for i in range(2)]
        self.write('api.py', source)
        with patch.object(fixture.NativeProbe, 'available', return_value=False):
            expected = contracts.ReviewContracts.collect_many(self.root, sources, lambda _: source)
        self.assertEqual([row['symbol'] for row in expected[0]], [symbol, symbol])
        actions = [dict(kind='imported', path='api.py', symbol=n) for n in (symbol, parent)]
        plan = {'plans': [{'actions': actions, 'omissions': []}] * 2}
        for position in (1601, 1602, 1600, False, -1):
            with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', side_effect=[
                      plan, {'positions': [[position, 1]]}]) as probe,
                  patch.object(contracts, '_resolve_index', wraps=contracts._resolve_index) as fallback):
                actual = contracts.ReviewContracts.collect_many(self.root, sources, lambda _: source)
            self.assertEqual(actual, expected)
            self.assertEqual(fallback.call_count, int(position != 1601))
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), contracts._PROBE_BYTES)
            self.assertEqual(payload['targets'][0]['bindings']['tree'][-1], (1, 'f1599'))

    def test_multiple_imports_over_budget_keep_original_slots_and_fall_back_together(self):
        import agent_review_packet_contracts as contracts

        padding = ''.join(f'def {"한" * 320}{i}(): pass\n' for i in range(200))
        body = padding + 'class Other:\n    def run(self): pass\nclass Box:\n    def run(self): pass\n'
        modules = {'a.py': body, 'b.py': body + 'class Box: pass\n', 'c.py': body + 'Box = 1\n'}
        for path, source in modules.items():
            self.assertLess(len(source.encode()), 256 * 1024)
            self.write(path, source)
        text = ('from a import Box as A\nfrom b import Box as B\nfrom c import Box as C\n'
                'def use(): return A.run, B.run, C.run\n')
        sources = [('app.py', text, ['use'])]
        with patch.object(fixture.NativeProbe, 'available', return_value=False):
            expected = contracts.ReviewContracts.collect_many(self.root, sources, modules.__getitem__)
        self.assertEqual([(r['path'], r['symbol']) for r in expected[0]], [('a.py', 'Box.run')])
        actions = [dict(kind='imported', path=path, symbol=symbol)
                   for symbol in ('Box.run', 'Box') for path in modules]
        plan = {'actions': actions, 'omissions': []}
        valid = {'positions': [[204, 202], [None, None], [None, None]]}
        for reply in (valid, None, {'positions': [[204, 202], [None, None], [203, None]]}):
            with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', side_effect=[plan, reply]) as probe,
                  patch.object(contracts, '_target_fallback', wraps=contracts._target_fallback) as fallback):
                actual = contracts.ReviewContracts.collect_many(
                    self.root, sources, modules.__getitem__, combined_diff=True)
            self.assertEqual(actual, expected)
            self.assertEqual(fallback.call_count, 0 if reply is valid else 3)
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), contracts._PROBE_BYTES)
            a, b, c = (row['bindings'] for row in payload['targets'])
            self.assertEqual(a['sparse_tree'], [(202, 0, 'Box'), (203, 201, 'run'), (204, 202, 'run')])
            self.assertEqual(b['sparse_tree'][:2], [(202, 0, 'Box'), (203, 0, 'Box')])
            self.assertEqual(c['assigned'], ['Box'])

    def test_repeated_import_bindings_still_resolve_one_position_batch_after_sparsifying(self):
        import agent_review_packet_contracts as contracts

        name = '한' * 320
        body = (f'def {name}(): pass\n{name} = 1\n' * 100 +
                'class Box:\n    def run(self): pass\n')
        self.assertLess(len(body.encode()), 256 * 1024)
        modules = {path: body for path in ('a.py', 'b.py', 'c.py')}
        for path, source in modules.items():
            self.write(path, source)
        text = (f'from a import {name} as X, Box\nfrom b import {name} as Y\n'
                f'from c import {name} as Z\ndef use(): return Box.run, X, Y, Z\n')
        sources = [('app.py', text, ['use'])]
        with patch.object(fixture.NativeProbe, 'available', return_value=False):
            expected = contracts.ReviewContracts.collect_many(self.root, sources, modules.__getitem__)
        self.assertEqual([row['symbol'] for row in expected[0]], ['Box.run'])
        actions = [dict(kind='imported', path=path, symbol=name) for path in modules]
        actions.insert(0, dict(kind='imported', path='a.py', symbol='Box.run'))
        actions.append(dict(kind='imported', path='a.py', symbol='Box'))
        valid = {'positions': [[102, None, 101], [None], [None]]}
        for reply in (valid, None, {'positions': [[101, None, 101], [None], [None]]}):
            with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', side_effect=[
                      {'actions': actions, 'omissions': []}, reply]) as probe,
                  patch.object(contracts, '_target_fallback', wraps=contracts._target_fallback) as fallback):
                actual = contracts.ReviewContracts.collect_many(
                    self.root, sources, modules.__getitem__, combined_diff=True)
            self.assertEqual(actual, expected)
            self.assertEqual(probe.call_count, 2)
            self.assertEqual(fallback.call_count, 0 if reply is valid else 3)
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), contracts._PROBE_BYTES)
            bindings = payload['targets'][0]['bindings']
            self.assertEqual(bindings['sparse_tree'], [
                [1, 0, name, 100], [101, 0, 'Box', 1], [102, 101, 'run', 1]])
            self.assertEqual(bindings['assigned'], {name: 100})

    def test_shared_method_spelling_retains_distinct_parents_across_oversized_targets(self):
        import agent_review_packet_contracts as contracts

        method = '한' * 320
        body = ''.join(f'class C{i}:\n    def {method}(self): pass\n' for i in range(200))
        self.assertLess(len(body.encode()), 256 * 1024)
        modules = {path: body for path in ('a.py', 'b.py', 'c.py')}
        for path, source in modules.items():
            self.write(path, source)
        text = ('from a import C199 as A\nfrom b import C199 as B\nfrom c import C199 as C\n'
                f'def use(): return A.{method}, B.{method}, C.{method}\n')
        sources = [('app.py', text, ['use'])]
        with patch.object(fixture.NativeProbe, 'available', return_value=False):
            expected = contracts.ReviewContracts.collect_many(self.root, sources, modules.__getitem__)
        self.assertEqual([(s['path'], s['start_line']) for s in expected[0]],
                         [(path, 400) for path in modules])
        actions = [dict(kind='imported', path=path, symbol=symbol)
                   for symbol in (f'C199.{method}', 'C199') for path in modules]
        for found in (400, 399):
            positions = [[400, 200], [found, 200], [400, 200]]
            with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', side_effect=[
                      {'actions': actions, 'omissions': []}, {'positions': positions}]) as probe,
                  patch.object(contracts, '_target_fallback', wraps=contracts._target_fallback) as fallback):
                actual = contracts.ReviewContracts.collect_many(
                    self.root, sources, modules.__getitem__, combined_diff=True)
            self.assertEqual(actual, expected)
            self.assertEqual(probe.call_count, 2)
            self.assertEqual(fallback.call_count, 0 if found == 400 else 3)
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), contracts._PROBE_BYTES)
            for row in payload['targets']:
                tree = row['bindings']['sparse_tree']
                self.assertEqual(tree[1], [201, 1, method, 1])
                self.assertEqual(tree[-1], [400, 200, 1, 1])

    def test_long_import_paths_share_prefixes_without_sharing_module_visibility(self):
        import agent_review_packet_contracts as contracts

        parent = '한' * 20000
        body = f'class {parent}:\n    def run(self): pass\n'
        modules = {'a.py': body, 'b.py': body + f'class {parent}: pass\n', 'c.py': body + 'X = 7\n'}
        for path, source in modules.items():
            self.write(path, source)
        text = (f'from a import {parent} as A\nfrom b import {parent} as B\n'
                f'from c import {parent} as C, X\ndef use(): return A.run, B.run, C.run, X\n')
        self.assertLess(len(text.encode()), 256 * 1024)
        args = self.root, [('app.py', text, ['use'])], modules.__getitem__
        with patch.object(fixture.NativeProbe, 'available', return_value=False):
            expected = contracts.ReviewContracts.collect_many(*args)
        self.assertEqual([(s['path'], s['start_line']) for s in expected[0]],
                         [('a.py', 2), ('c.py', 2), ('c.py', 3)])
        actions = [dict(kind='imported', path=p, symbol=parent + '.run') for p in modules]
        actions.append(dict(kind='imported', path='c.py', symbol='X'))
        actions.extend(dict(kind='imported', path=p, symbol=parent) for p in modules)
        plan = {'actions': actions, 'omissions': []}
        valid = {'positions': [[2, 1], [None, None], [2, 0, 1]]}
        for reply in (valid, None, {'positions': [[2, 1], [None, None], [1, 0, 1]]}):
            with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', side_effect=[plan, reply]) as probe,
                  patch.object(contracts, '_target_fallback', wraps=contracts._target_fallback) as fallback):
                result = contracts.ReviewContracts.collect_many(*args, combined_diff=True)
            self.assertEqual(result, expected)
            self.assertEqual(probe.call_count, 2)
            self.assertEqual(fallback.call_count, 0 if reply is valid else 3)
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), contracts._PROBE_BYTES)
            a, b, c = payload['targets']
            self.assertEqual(a['prefixes'], [(0, '0'), (1, '1')])
            self.assertEqual(b['bindings']['sparse_tree'], [[1, 0, '0', 2], [3, 1, '1', 1]])
            self.assertEqual(c['ends'], [2, 3, 1])
            self.assertEqual(c['bindings']['assigned'], {'2': 1})

    def test_local_collisions_are_planned_before_selecting_scopes_and_constants(self):
        import agent_review_packet_contracts as contracts

        source = ('A = 1\nA = 2\nB = 3\nB += 4\nC = 5\nif flag: import other as C\n'
                  'D, E = 6, 7\nF: int = 8\nif flag: E = 9\n'
                  'def duplicate(): return F\ndef duplicate(): return F\n'
                  'class Box:\n    def run(self): return A, B, C, D, E\n')
        args = (self.root, 'app.py', source, ['duplicate', 'Box.run'], None)
        with patch.object(fixture.NativeProbe, 'available', return_value=False):
            expected = contracts.ReviewContracts.collect(*args)
        self.assertEqual([row['symbol'] for row in expected[0]], ['D'])
        plan = {'actions': [dict(kind='local', path='app.py', symbol='D')], 'omissions': []}
        for reply in (plan, None, {'actions': [False], 'omissions': []}):
            with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', return_value=reply) as probe,
                  patch.object(contracts, '_resolve_index', wraps=contracts._resolve_index) as fallback):
                self.assertEqual(contracts.ReviewContracts.collect(*args), expected)
            self.assertEqual(fallback.call_count, int(reply is not plan))
            probe.assert_called_once()
            request = probe.call_args.args[2]
            self.assertNotIn('local_index', request)
            self.assertNotIn('local_consts', request)
            self.assertEqual(request['scope_names'], ['duplicate', 'Box.run'])
            self.assertEqual(request['local_bindings'], {
                'defined': ['duplicate', 'duplicate', 'Box', 'Box.run'],
                'assigned': ['A', 'A', 'B', 'C', 'D', 'E', 'F'],
                'stored': ['B', 'E'], 'imports': ['C'],
            })

    def test_import_alias_overwrites_are_planned_from_ordered_declarations(self):
        import agent_review_packet_contracts as contracts

        self.write('new.py', 'def fetch(): return 1\nLIMIT = 7\n')
        self.write('tools.py', 'def use(): return 2\n')
        fixture.git(self.root, 'add', 'new.py', 'tools.py')
        self.write('app.py', 'import old as call, pkg.core as api, pkg.ignored\n'
                   'from .new import fetch as call, LIMIT, other as api\n'
                   'import tools as api\nfrom . import call\n'
                   'def run(): return call(), api.use(), LIMIT\n')
        with patch.object(fixture.NativeProbe, 'available', return_value=False):
            expected = ReviewPacket.build(self.root, ['app.py'])
        self.assertCountEqual([row['symbol'] for row in expected['contracts']], ['fetch', 'use', 'LIMIT'])
        plan = {'actions': [dict(kind='imported', path=path, symbol=name) for path, name in
                            [('new.py', 'LIMIT'), ('new.py', 'fetch'), ('tools.py', 'use')]], 'omissions': []}
        for reply in (plan, None, {'actions': [False], 'omissions': []}):
            requests = []

            def respond(_, op, payload):
                if op == 'review-packet-contracts-plan':
                    self.assertNotIn('imports', payload)
                    requests.append(payload['import_declarations'])
                    return reply

            with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', side_effect=respond),
                  patch.object(contracts, '_local_imports', wraps=contracts._local_imports) as fallback):
                packet = ReviewPacket.build(self.root, ['app.py'])
            self.assertEqual(packet, expected)
            self.assertEqual(fallback.call_count, int(reply is not plan))
            self.assertEqual(requests, [[
                (None, 0, [('old', 'call'), ('pkg.core', 'api')]),
                ('new', 1, [('fetch', 'call'), ('LIMIT', None), ('other', 'api')]),
                (None, 0, [('tools', 'api')]),
            ]])

    def test_large_import_lists_keep_ordered_alias_slots_and_guarded_source_reads(self):
        import agent_review_packet_contracts as contracts

        modules = {'old.py': 'i5=0\ni6=1\n', 'new.py': 'def fetch(): pass\n'}
        for path, source in modules.items():
            self.write(path, source)
        text = ('from old import ' + ','.join(f'i{i}' for i in range(38600)) +
                '\nfrom .new import fetch as i5\nif flag: import private\n'
                'def use(): return i5, i6, private\n')
        self.assertLess(len(text.encode()), 256 * 1024)
        args = self.root, 'app.py', text, ['use']
        with patch.object(fixture.NativeProbe, 'available', return_value=False):
            expected = contracts.ReviewContracts.collect(*args, modules.__getitem__)
        self.assertEqual([r['symbol'] for r in expected[0]], ['fetch', 'i6'])
        plan = {'actions': [dict(kind='imported', path=path, symbol=symbol)
                            for path, symbol in [('new.py', 'fetch'), ('old.py', 'i6')]], 'omissions': []}
        for reply in (plan, None, {'actions': [False], 'omissions': []}):
            reads = []
            with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', return_value=reply) as probe,
                  patch.object(contracts, '_local_imports', wraps=contracts._local_imports) as fallback):
                actual = contracts.ReviewContracts.collect(*args, lambda rel: reads.append(rel) or modules[rel])
            self.assertEqual(actual, expected)
            self.assertEqual(reads, ['new.py', 'old.py'])
            probe.assert_called_once()
            self.assertEqual(fallback.call_count, int(reply is not plan))
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), contracts._PROBE_BYTES)
            self.assertNotIn('import_declarations', payload)
            names = payload['local_bindings']['imports']
            self.assertIn('private', names)
            old, new = payload['import_slots']
            self.assertEqual([names[i] for i in old[2]], [f'i{i}' for i in range(38600)])
            self.assertEqual(new, ('new', 1, [('fetch', old[2][5])]))

    def test_unsupported_only_imports_do_not_start_a_probe(self):
        import agent_review_packet_contracts as contracts

        text = 'import package.submodule\nfrom . import api\ndef run(): return api(), package.x\n'
        with patch.object(fixture.NativeProbe, 'available', return_value=True), \
                patch.object(fixture.NativeProbe, 'request', side_effect=AssertionError):
            self.assertEqual(contracts.ReviewContracts.collect(self.root, 'app.py', text, ['run'], None), ([], []))

    def test_conditional_owners_share_names_without_reading_hidden_imports(self):
        import agent_review_packet_contracts as contracts
        from agent_review_packet_context import ReviewContext

        modules = {'api.py': 'def fetch(): pass\n', 'hidden.py': 'def blocked(): pass\n'}
        for path, body in modules.items():
            self.write(path, body)
        names = ['한' * 350 + str(i) for i in range(200)]
        source = ('from api import fetch\nfrom hidden import blocked\nLIMIT=3\nif flag:\n'
                  + ''.join(f'    def {name}(): return blocked()\n' for name in names)
                  + 'def use(): return fetch()\nclass Box:\n    def run(self): return LIMIT\n')
        self.assertLess(len(source.encode()), 256 * 1024)
        selected = [*names, 'use', 'Box.run']
        self.assertTrue(set(selected).issubset(ReviewContext.index(source)))
        args = self.root, 'app.py', source, selected
        with patch.object(fixture.NativeProbe, 'available', return_value=False):
            expected = contracts.ReviewContracts.collect(*args, modules.__getitem__)
        self.assertEqual([row['symbol'] for row in expected[0]], ['fetch', 'LIMIT'])
        plan = {'actions': [dict(kind='imported', path='api.py', symbol='fetch'),
                            dict(kind='local', path='app.py', symbol='LIMIT')], 'omissions': []}
        for reply in (plan, None, {'actions': [False], 'omissions': []}):
            reads = []
            with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', return_value=reply) as probe,
                  patch.object(contracts.ReviewContracts, '_reference',
                               wraps=contracts.ReviewContracts._reference) as local):
                actual = contracts.ReviewContracts.collect(*args, lambda rel: reads.append(rel) or modules[rel])
            self.assertEqual(actual, expected)
            self.assertEqual(reads, ['api.py'])
            probe.assert_called_once()
            self.assertEqual(local.call_count, int(reply is not plan))
            request = probe.call_args.args[2]
            self.assertLess(len(json.dumps(request)), contracts._PROBE_BYTES)
            facts = request['local_bindings']
            self.assertEqual([facts['defined'][i] for i, in facts['stored']], names)
            owners = request.get('scope_names', request.get('scope_keys'))
            self.assertEqual(owners[:len(names)], facts['stored'])
            self.assertEqual(len(request['scopes']), len(selected))

    def test_large_qualified_owners_keep_duplicate_collision_and_method_identity(self):
        import agent_review_packet_contracts as contracts

        owner = '한' * 128
        source = ('A=1\nB=2\nC=3\nD=4\n'
                  f'class {owner}:\n    def use(self): return A\n    def use(self): return D\n'
                  + ''.join(f'    def f{i}(self): return B\n' for i in range(1500))
                  + 'class Other:\n    def use(self): return C\ndef top(): return B\n')
        names = [owner + '.use', 'Other.use', 'top', owner + '.f1499']
        args = (self.root, 'app.py', source, names, None)
        self.assertLess(len(source.encode()), 256 * 1024)
        with patch.object(fixture.NativeProbe, 'available', return_value=False):
            expected = contracts.ReviewContracts.collect(*args)
        self.assertEqual([row['symbol'] for row in expected[0]], ['C', 'B'])
        plan = {'actions': [dict(kind='local', path='app.py', symbol=name) for name in ('C', 'B')],
                'omissions': []}
        for reply in (plan, None, {'actions': [None], 'omissions': []}):
            with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', return_value=reply) as probe,
                  patch.object(contracts, '_resolve_index', wraps=contracts._resolve_index) as fallback):
                self.assertEqual(contracts.ReviewContracts.collect(*args), expected)
            probe.assert_called_once()
            self.assertEqual(fallback.call_count, int(reply is not plan))
            request = probe.call_args.args[2]
            self.assertLessEqual(len(json.dumps(request)), contracts._PROBE_BYTES)
            self.assertNotIn('scope_names', request)
            self.assertEqual(request['scope_keys'], [0, 1501, 'top', 1500])
            self.assertEqual(request['local_bindings']['defined'], [owner, 'Other', 'top'])
            self.assertEqual(request['local_bindings']['nested'], [0, *range(1502)])
            self.assertEqual(request['scopes'][0]['loads'], [('D', '')])

    def test_oversized_scopes_preserve_shadowing_and_order_in_one_bounded_request(self):
        import agent_review_packet_contracts as contracts

        source = ('𐐀 = 1\n상한 = 2\ndef hidden(𐐀): return [상한,' + '𐐀,' * 50000
                  + ']\ndef visible(): return 𐐀, 상한\n')
        self.assertLess(len(source.encode()), 256 * 1024)
        args = (self.root, 'app.py', source, ['hidden', 'visible'], None)
        with patch.object(fixture.NativeProbe, 'available', return_value=False):
            expected = contracts.ReviewContracts.collect(*args)
        self.assertEqual([row['symbol'] for row in expected[0]], ['상한', '𐐀'])
        plan = {'actions': [dict(kind='local', path='app.py', symbol=name) for name in ('상한', '𐐀')],
                'omissions': []}
        for reply in (plan, None, {'actions': [False], 'omissions': []}):
            with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', return_value=reply) as probe,
                  patch.object(contracts, '_local_references', wraps=contracts._local_references) as fallback):
                self.assertEqual(contracts.ReviewContracts.collect(*args), expected)
            self.assertEqual(fallback.call_count, int(reply is not plan))
            probe.assert_called_once()
            _, operation, request = probe.call_args.args
            self.assertEqual(operation, 'review-packet-contracts-plan')
            self.assertLessEqual(len(json.dumps(request)), 1024 * 1024)
            words = request['scope_words']
            decoded = [dict(bindings=[words[i] for i in scope['bindings']],
                            loads=[(words[i], words[j]) for i, j in scope['loads']])
                       for scope in request['scopes']]
            self.assertGreater(len(json.dumps(decoded)), 1024 * 1024)
            self.assertEqual(decoded, [
                dict(bindings=['𐐀'], loads=[('상한', '')] + [('𐐀', '')] * 50000),
                dict(bindings=[], loads=[('𐐀', ''), ('상한', '')]),
            ])

    def test_repeated_load_pairs_fit_one_packet_without_preselecting_visible_uses(self):
        import agent_review_packet_contracts as contracts

        text = ('X=1\nclass Api:\n def call(self):pass\ndef run(): return [' + 'X,api.call,' * 15000 + ']\n')
        sources = [(f'{i}.py', text, ['run']) for i in range(3)]
        plans = [{'actions': [dict(kind='local', path=rel, symbol='X')], 'omissions': []}
                 for rel, _, _ in sources]
        with patch.object(fixture.NativeProbe, 'available', return_value=False):
            expected = contracts.ReviewContracts.collect_many(self.root, sources, None)
        with (patch.object(fixture.NativeProbe, 'available', return_value=True),
              patch.object(fixture.NativeProbe, 'request', return_value={'plans': plans}) as probe,
              patch.object(contracts, '_local_references', side_effect=AssertionError)):
            self.assertEqual(contracts.ReviewContracts.collect_many(self.root, sources, None), expected)
        probe.assert_called_once()
        payload = probe.call_args.args[2]
        self.assertLessEqual(len(json.dumps(payload)), 1024 * 1024)
        for row in payload['batch']:
            pairs = row['scope_pairs']
            self.assertEqual(pairs, [('X', ''), ('api', 'call'), ('api', '')])
            self.assertEqual(row['scopes'][0]['loads'], [0, 1] * 15000 + [2] * 15000)

    def test_nested_scopes_share_loads_without_sharing_shadowed_names(self):
        import agent_review_packet_contracts as contracts
        from agent_review_packet_context import ReviewContext

        text = ('X=1\nY=2\ndef outer(X):\n def middle():\n  def inner(): return ['
                + 'X,Y,' * 59000 + ']\n')
        self.assertLess(len(text.encode()), 256 * 1024)
        names, _ = ReviewContext.changed_defs(ReviewContext.index(text), [], text.splitlines())
        self.assertEqual(names, ['outer', 'outer.middle', 'outer.middle.inner'])
        args = self.root, 'app.py', text, names, None
        with patch.object(fixture.NativeProbe, 'available', return_value=False):
            expected = contracts.ReviewContracts.collect(*args)
        self.assertEqual([row['symbol'] for row in expected[0]], ['Y', 'X'])
        plan = {'actions': [dict(kind='local', path='app.py', symbol=n) for n in ('Y', 'X')],
                'omissions': []}
        for response in (plan, {'actions': [None], 'omissions': []}):
            with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', return_value=response) as probe,
                  patch.object(contracts, '_local_references', wraps=contracts._local_references) as fallback):
                self.assertEqual(contracts.ReviewContracts.collect(*args), expected)
            probe.assert_called_once()
            self.assertEqual(fallback.call_count, int(response is not plan))
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), contracts._PROBE_BYTES)
            self.assertEqual([s['sequence'] for s in payload['scopes']], [0, 0, 0])
            self.assertEqual([list(seq) for seq in payload['scope_sequences']], [[0, 1] * 59000])
            words = payload['scope_words']
            self.assertEqual([[words[i] for i in s['bindings']] for s in payload['scopes']],
                             [['middle', 'X', 'inner'], ['inner'], []])

    def test_repeated_assignments_preserve_shadowing_across_nested_definitions(self):
        import agent_review_packet_contracts as contracts

        text = 'X=1\nY=2\nZ=3\n' + ''.join(
            ' ' * i + f'def f{i}(' + ('X' if i == 0 else '') + '):\n' for i in range(7))
        text += '       ' + 'Z,' * 51000 + '= data\n       return X, Y, Z\n'
        self.assertLess(len(text.encode()), 256 * 1024)
        names = ['.'.join(f'f{j}' for j in range(i + 1)) for i in range(7)]
        args = self.root, 'app.py', text, names, None
        with patch.object(fixture.NativeProbe, 'available', return_value=False):
            expected = contracts.ReviewContracts.collect(*args)
        self.assertEqual([s['symbol'] for s in expected[0]], ['Y', 'X'])
        plan = {'actions': [dict(kind='local', path='app.py', symbol=n) for n in 'YX'], 'omissions': []}
        for response in (plan, None, dict(plan, actions=[False])):
            with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', return_value=response) as probe,
                  patch.object(contracts, '_local_references', wraps=contracts._local_references) as fallback):
                self.assertEqual(contracts.ReviewContracts.collect(*args), expected)
            probe.assert_called_once()
            self.assertEqual(fallback.call_count, int(response is not plan))
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), contracts._PROBE_BYTES)
            words = payload['scope_words']
            self.assertEqual(len(payload['scopes']), len(names))
            for i, scope in enumerate(payload['scopes']):
                self.assertNotIn('bindings', scope)
                counts = {words[key]: count for key, count in scope['binding_counts']}
                self.assertEqual(counts['Z'], 51000)
                self.assertEqual('X' in counts, i == 0)
                self.assertNotIn('Y', counts)

    def test_distinct_nested_bindings_share_word_ranges_without_merging_visibility(self):
        import agent_review_packet_contracts as contracts

        names = ['.'.join(f'f{j}' for j in range(i + 1)) for i in range(12)]
        source = 'X=1\nY=2\nZ=3\n' + ''.join(
            ' ' * i + f'def f{i}(' + ('X' if i == 0 else '') + '):\n' for i in range(len(names)))
        indent = ' ' * len(names)
        source += indent + 'Z,' + ','.join(f'local_{i}' for i in range(18_000)) + '= data\n'
        source += indent + 'return X, Y, Z\n'
        self.assertLess(len(source.encode()), 256 * 1024)
        args = self.root, 'app.py', source, names, None
        with patch.object(fixture.NativeProbe, 'available', return_value=False):
            expected = contracts.ReviewContracts.collect(*args)
        self.assertEqual([row['symbol'] for row in expected[0]], ['Y', 'X'])
        plan = {'actions': [dict(kind='local', path='app.py', symbol=n) for n in 'YX'], 'omissions': []}
        for reply in (plan, None, dict(plan, actions=[False])):
            with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', return_value=reply) as probe,
                  patch.object(contracts, '_local_references', wraps=contracts._local_references) as fallback):
                self.assertEqual(contracts.ReviewContracts.collect(*args), expected)
            probe.assert_called_once()
            self.assertEqual(fallback.call_count, int(reply is not plan))
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), contracts._PROBE_BYTES)
            words = payload['scope_words']
            self.assertEqual(len(payload['scopes']), len(names))
            for i, scope in enumerate(payload['scopes']):
                self.assertNotIn('bindings', scope)
                bound = {words[j] for start, stop in scope['binding_ranges'] for j in range(start, stop)}
                self.assertEqual(len(bound), 18_001 + len(names) - i - 1 + int(i == 0))
                self.assertTrue({'Z', 'local_0', 'local_17999'} <= bound)
                self.assertEqual('X' in bound, i == 0)
                self.assertNotIn('Y', bound)

    def test_nested_walks_with_distinct_prefixes_share_fragments_and_recover_on_decline(self):
        import agent_review_packet_contracts as contracts

        text = ('X=1\nY=2\nA=3\nB=4\ndef outer(X):\n A\n def middle():\n  B\n  def inner(): return ['
                + 'X,Y,' * 59000 + ']\n')
        names = ['outer', 'outer.middle', 'outer.middle.inner']
        args = self.root, 'app.py', text, names, None
        with patch.object(fixture.NativeProbe, 'available', return_value=False):
            expected = contracts.ReviewContracts.collect(*args)
        self.assertEqual([row['symbol'] for row in expected[0]], ['A', 'B', 'Y', 'X'])
        plan = {'actions': [dict(kind='local', path='app.py', symbol=s) for s in 'ABYX'], 'omissions': []}
        for response in (plan, None, dict(plan, actions=[False])):
            with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', return_value=response) as probe,
                  patch.object(contracts, '_local_references', wraps=contracts._local_references) as fallback):
                self.assertEqual(contracts.ReviewContracts.collect(*args), expected)
            self.assertEqual(fallback.call_count, int(response is not plan))
            probe.assert_called_once()
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), contracts._PROBE_BYTES)
            words = payload['scope_words']
            pairs = [(words[i], words[j]) for i, j in payload['scope_pairs']]
            self.assertEqual(len(payload['scopes']), 3)
            for prefix, scope in zip(('AB', 'B', ''), payload['scopes']):
                restored = [pairs[i] for slot in scope['fragments'] for i in payload['scope_sequences'][slot]]
                self.assertEqual(restored, [(name, '') for name in prefix + 'XY' * 59000])

    def test_partition_keeps_independent_plans_in_order_and_rolls_back_on_late_failure(self):
        import agent_review_packet_contracts as contracts

        sources = [(f'{i}.py', f'LIMIT={i}\ndef run(): return LIMIT\n', ['run']) for i in range(5)]
        with patch.object(fixture.NativeProbe, 'available', return_value=False):
            expected = contracts.ReviewContracts.collect_many(self.root, sources, None)
        for bad in (False, True):
            paths = []

            def respond(_, op, payload):
                self.assertLessEqual(len(json.dumps(payload)), 700)
                batch = payload.get('batch', [payload])
                paths.extend(row['rel'] for row in batch)
                plans = [{'actions': [dict(kind='local', path=row['rel'], symbol='LIMIT')], 'omissions': []}
                         for row in batch]
                if bad and len(paths) == 5:
                    return {'plans': []}
                return {'plans': plans} if 'batch' in payload else plans[0]

            with (patch.object(contracts, '_PROBE_BYTES', 700),
                  patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', side_effect=respond) as probe,
                  patch.object(contracts, '_local_references', wraps=contracts._local_references) as fallback):
                self.assertEqual(contracts.ReviewContracts.collect_many(self.root, sources, None), expected)
            self.assertEqual(paths, [rel for rel, _, _ in sources])
            self.assertTrue(1 < probe.call_count <= len(paths))
            self.assertEqual(fallback.call_count, 5 if bad else 0)

    def test_shadowing_is_per_definition_before_contract_selection(self):
        import agent_review_packet_contracts as contracts

        self.write('api.py', 'def fetch(): return 1\n')
        fixture.git(self.root, 'add', 'api.py')
        self.write('app.py', 'import api\nLIMIT = 4\n'
                   'def hidden(api):\n    return api.fetch(), LIMIT\n'
                   'def visible():\n    LIMIT = 2\n    return api.fetch(), LIMIT\n')
        with patch.object(fixture.NativeProbe, 'available', return_value=False):
            expected = ReviewPacket.build(self.root, ['app.py'])
        self.assertEqual([row['symbol'] for row in expected['contracts']], ['LIMIT', 'fetch'])
        plan = {'actions': [{'kind': 'local', 'path': 'app.py', 'symbol': 'LIMIT'},
                            {'kind': 'imported', 'path': 'api.py', 'symbol': 'fetch'}], 'omissions': []}
        for reply in (plan, None, {'actions': [False], 'omissions': []}):
            requests = []

            def respond(protocol, operation, payload):
                if operation != 'review-packet-contracts-plan':
                    return None
                self.assertNotIn('references', payload)
                requests.append(payload['scopes'])
                return reply

            with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', side_effect=respond),
                  patch.object(contracts, '_local_references', wraps=contracts._local_references) as fallback):
                packet = ReviewPacket.build(self.root, ['app.py'])
            self.assertEqual(packet, expected)
            self.assertEqual(fallback.call_count, int(reply is not plan))
            self.assertEqual(len(requests), 1)
            self.assertEqual([scope['bindings'] for scope in requests[0]], [['api'], ['LIMIT']])
            for scope in requests[0]:
                self.assertIn(('api', 'fetch'), scope['loads'])
                self.assertIn(('LIMIT', ''), scope['loads'])

    def test_local_contract_bindings_apply_even_after_a_load(self):
        import agent_review_packet_contracts as contracts

        source = ('def run():\n'
                  '    global explicit\n'
                  '    print(alias, late, exc, inner, explicit)\n'
                  '    import other as alias\n'
                  '    late = 1\n'
                  '    try: pass\n'
                  '    except Exception as exc: pass\n'
                  '    def inner(): pass\n')
        scope = contracts._reference_scope(contracts.ast.parse(source).body[0])
        self.assertEqual(list(contracts._local_references([scope])), [('print', ''), ('Exception', '')])

    def test_imported_signature_and_referenced_constants_without_execution(self):
        self.write('api.py', 'from pathlib import Path\nPath(__file__).with_name("API_EXECUTED").touch()\n'
                   'LIMIT = 7\ndef fetch(key: str, timeout: int = 3) -> dict:\n    return {"body-must-stay-out": key}\n')
        fixture.git(self.root, 'add', 'api.py')
        fixture.git(self.root, 'commit', '-qm', 'local api')
        self.write('app.py', 'from api import fetch, LIMIT\nLOCAL = 2\ndef run():\n    return fetch("value", timeout=LIMIT + LOCAL)\n')
        packet = ReviewPacket.build(self.root, ['app.py'])
        contracts = {(c['path'], c['symbol']): c for c in packet['contracts']}
        self.assertIn(('api.py', 'fetch'), contracts)
        self.assertIn('timeout: int=3', contracts[('api.py', 'fetch')]['signature'])
        self.assertIn(('api.py', 'LIMIT'), contracts)
        self.assertIn(('app.py', 'LOCAL'), contracts)
        self.assertNotIn('body-must-stay-out', ReviewPacket.render(packet))
        self.assertFalse((self.root / 'API_EXECUTED').exists())
        self.assertEqual('contract', next(f['role'] for f in packet['files'] if f['path'] == 'api.py'))

    def test_packet_groups_admitted_contract_spans_with_native_plan_or_fallback(self):
        self.write('api.py', 'FIRST, SECOND = 3, 4\nTHIRD = 5\n')
        fixture.git(self.root, 'add', 'api.py')
        fixture.git(self.root, 'commit', '-qm', 'local constants')
        self.write('app.py', 'from api import FIRST, SECOND, THIRD\ndef run():\n    return FIRST + SECOND + THIRD\n')

        for reply in ({"groups": [[0], [1, 2]]}, {"groups": [[0, 2], [1]]}, None):
            with (self.subTest(reply=reply),
                  patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', side_effect=lambda _, op, payload:
                               reply if op == 'contract-groups' else None) as request):
                packet = ReviewPacket.build(self.root, ['app.py'])
                self.assertEqual([['THIRD'], ['FIRST', 'SECOND']], [row['symbols'] for row in packet['contracts']])
                request.assert_any_call('--review-packet-probe', 'contract-groups', {'rows': [
                    [0, 2, 2, 'constant_declaration'], [0, 1, 1, 'constant_declaration'],
                    [0, 1, 1, 'constant_declaration'],
                ]})

    def test_assembly_receives_duplicate_excerpts_before_symbol_merging(self):
        self.write('api.py', 'FIRST, SECOND = 3, 4\n')
        fixture.git(self.root, 'add', 'api.py')
        self.write('app.py', 'from api import FIRST, SECOND\ndef run(): return SECOND, FIRST\n')
        self.write('big.py', 'from api import SECOND\ndef run(): return SECOND\n')
        with patch.object(fixture.NativeProbe, 'request', return_value=None):
            expected = ReviewPacket.build(self.root, ['app.py', 'big.py'])
        self.assertEqual([row['symbols'] for row in expected['contracts']], [['SECOND', 'FIRST']])

        for reply in ({"packet": expected}, None, {"packet": {}}):
            def respond(_, operation, payload):
                if operation == 'assemble':
                    self.assertNotIn('contracts', payload['groups'])
                    rows = payload['groups']['contract_excerpts']
                    self.assertEqual([row['symbol'] for row in rows], ['SECOND', 'FIRST', 'SECOND'])
                    self.assertTrue(all('symbols' not in row for row in rows))
                    return reply
                return None

            with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', side_effect=respond) as request):
                actual = ReviewPacket.build(self.root, ['app.py', 'big.py'])
            self.assertEqual(actual, expected)
            ops = [call.args[1] for call in request.call_args_list]
            self.assertEqual(ops.count('assemble'), 1)
            self.assertEqual(ops.count('contract-groups'), int(reply != {"packet": expected}))

    def test_shared_contract_bodies_replay_every_mention_across_changed_files(self):
        constants = [f'ITEM{i}' for i in range(31)]
        self.write('api.py', ', '.join(constants) + ' = ' + ', '.join(map(str, range(31))) +
                   '\ndef run(): pass\n')
        paths = [f'client{i}.py' for i in range(17)]
        for i, path in enumerate(paths):
            names = ', '.join(constants[i:] + constants[:i])
            self.write(path, f'from api import run, {names}\ndef use(): return run(), {names}\n')
        fixture.git(self.root, 'add', 'api.py', *paths)
        with patch.object(fixture.NativeProbe, 'available', return_value=False), \
                patch.object(fixture.NativeProbe, 'request', return_value=None):
            expected = ReviewPacket.build(self.root, paths, max_bytes=500000)
        self.assertEqual(len(expected['contracts']), 2)
        self.assertEqual(sorted(len(row['symbols']) for row in expected['contracts']), [1, 31])

        for reply in ({"packet": expected}, None, {"packet": {}}):
            tables = []
            def respond(_, operation, payload):
                if operation == 'assemble':
                    tables.append(payload['groups']['contract_excerpts'])
                    return reply
                return None

            with (patch.object(fixture.NativeProbe, 'available', return_value=True),
                  patch.object(fixture.NativeProbe, 'request', side_effect=respond)):
                actual = ReviewPacket.build(self.root, paths, max_bytes=500000)
            self.assertEqual(actual, expected)
            self.assertEqual(len(tables), 1)
            self.assertEqual(len(tables[0]), 2)
            for row, body in zip(tables[0], expected['contracts']):
                self.assertNotIn('symbol', row)
                self.assertEqual(list(dict.fromkeys(s for _, s in row['occurrences'])), body['symbols'])
            slots = sorted(i for row in tables[0] for i, _ in row['occurrences'])
            self.assertEqual(slots, list(range(17 * 32)))

    def test_untracked_and_symlink_import_sources_are_omitted_not_read(self):
        self.write('unsafe.py', 'LIMIT = "hidden-contract-marker"\n')
        self.write('app.py', 'from unsafe import LIMIT\ndef run():\n    return LIMIT\n')
        packet = ReviewPacket.build(self.root, ['app.py'])
        self.assertNotIn('hidden-contract-marker', ReviewPacket.render(packet))
        self.assertTrue(any(o['reason'] == 'guarded_source_unavailable' for o in packet['omissions']))

    def test_shadowed_imports_and_duplicate_definitions_are_not_claimed_as_contracts(self):
        self.write('api.py', 'def fetch(value):\n    return value\ndef twice(value):\n    return value\ndef twice(other):\n    return other\n')
        fixture.git(self.root, 'add', 'api.py')
        fixture.git(self.root, 'commit', '-qm', 'api ambiguity')
        self.write('app.py', 'from api import fetch, twice\ndef run(fetch):\n    return fetch(twice(1))\n')
        packet = ReviewPacket.build(self.root, ['app.py'])
        self.assertFalse(any(c['symbol'] == 'fetch' for c in packet['contracts']))

        self.assertTrue(any(o.get('symbol') == 'twice' and o['reason'] == 'explicit_context_required' for o in packet['omissions']))
        self.write('app.py', 'from api import fetch\ndef run():\n    from elsewhere import fetch\n    return fetch(1)\n')
        packet = ReviewPacket.build(self.root, ['app.py'])
        self.assertFalse(any(c['symbol'] == 'fetch' for c in packet['contracts']))


    def test_automatic_literals_are_redacted_and_sensitive_constants_omitted(self):
        self.write('settings.py', 'API_TOKEN = "secret-auto-marker"\nLABEL = "label-auto-marker"\ndef connect(password="password-auto-marker"):\n    return password\n')
        fixture.git(self.root, 'add', 'settings.py')
        fixture.git(self.root, 'commit', '-qm', 'settings contract')
        self.write('app.py', 'from settings import API_TOKEN, LABEL, connect\ndef run():\n    return connect(), API_TOKEN, LABEL\n')
        packet = ReviewPacket.build(self.root, ['app.py'])
        text = ReviewPacket.render(packet)
        for marker in ('secret-auto-marker', 'label-auto-marker', 'password-auto-marker'):
            self.assertNotIn(marker, text)
        self.assertIn('<redacted literal>', text)
        self.assertTrue(any(o.get('symbol') == 'API_TOKEN' and o['reason'] == 'explicit_context_required' for o in packet['omissions']))

    def test_duplicate_augmented_and_conditional_constants_are_not_claimed(self):
        self.write('config.py', 'A = 1\nA = 2\nB = 1\nB += 1\nC = 1\nif True:\n    C = 2\nX, Y = 3, 4\n')
        fixture.git(self.root, 'add', 'config.py')
        fixture.git(self.root, 'commit', '-qm', 'constant bindings')
        self.write('app.py', 'from config import A, B, C, X, Y\ndef run():\n    return A, B, C, X, Y\n')
        packet = ReviewPacket.build(self.root, ['app.py'])
        self.assertFalse(any(c['symbol'] in ('A', 'B', 'C') for c in packet['contracts']))
        tuples = [c for c in packet['contracts'] if c['path'] == 'config.py']
        self.assertEqual(1, len(tuples))
        self.assertEqual({'X', 'Y'}, set(tuples[0]['symbols']))

    def test_import_rebinding_and_wildcards_do_not_claim_stale_signatures(self):
        for body in ('def fetch(x):\n    return x\nfrom _fast import fetch\n',
                     'def fetch(x):\n    return x\ntry:\n    from _fast import fetch\nexcept ImportError:\n    pass\n',
                     'def fetch(x):\n    return x\nfrom _fast import *\n'):
            with self.subTest(body=body):
                self.write('api.py', body)
                fixture.git(self.root, 'add', 'api.py')
                self.write('app.py', 'from api import fetch\ndef run():\n    return fetch(1)\n')
                packet = ReviewPacket.build(self.root, ['app.py'])
                self.assertFalse(any(c['symbol'] == 'fetch' for c in packet['contracts']))
                self.assertTrue(any(o.get('symbol') == 'fetch' and o['reason'] == 'explicit_context_required' for o in packet['omissions']))

    def test_deep_signature_projection_is_reported_as_missing_context(self):
        self.write('api.py', 'def fetch(value):\n    return value\n')
        fixture.git(self.root, 'add', 'api.py')
        self.write('app.py', 'from api import fetch\ndef run():\n    return fetch(1)\n')
        with patch('agent_review_packet_contracts.ast.unparse', side_effect=RecursionError):
            packet = ReviewPacket.build(self.root, ['app.py'])
        self.assertTrue(any(o['reason'] == 'explicit_context_required' for o in packet['omissions']))

    def test_native_contracts_plan_handoff_and_fallback(self):
        self.write('api.py', 'LIMIT = 7\n')
        fixture.git(self.root, 'add', 'api.py')
        fixture.git(self.root, 'commit', '-qm', 'local api')
        self.write('app.py', 'from api import LIMIT\ndef run():\n    return LIMIT\n')
        plan_reply = {
            'actions': [{'kind': 'imported', 'path': 'api.py', 'symbol': 'LIMIT'}],
            'omissions': [],
            'sensitive': {},
        }
        with (
            patch.object(fixture.NativeProbe, 'available', return_value=True),
            patch.object(
                fixture.NativeProbe,
                'request',
                side_effect=lambda _, op, payload: plan_reply if op == 'review-packet-contracts-plan' else None,
            ) as request,
        ):
            packet = ReviewPacket.build(self.root, ['app.py'])
        self.assertTrue(any(c['symbol'] == 'LIMIT' and c['path'] == 'api.py' for c in packet['contracts']))
        self.assertTrue(any(call.args[:2] == ('--completion-probe', 'review-packet-contracts-plan') for call in request.call_args_list))


if __name__ == '__main__':
    unittest.main()
