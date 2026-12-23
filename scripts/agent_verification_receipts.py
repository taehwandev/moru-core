"""Read-only execution facts from a registered verification run.

Owner: ExecutionReceipts; allowed imports: stdlib, canonical registry/ledger and
input-snapshot readers; forbidden: test/provider execution, writes, settlement.
Callers/tests: dispatch completion, review packets and next advice;
test_agent_verification_receipts exercises actual verification and bad bindings.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
from pathlib import Path

from agent_gate_evidence import gate_evidence_path_for_preflight, ledger_matches_snapshot
from agent_gate_reuse import GateEvidenceReuse
from agent_registry_read import active_run_bindings
from agent_route_state import route_fingerprint
from agent_state_read import evidence_binding_key
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe


_ID = re.compile(r'^[0-9a-f]{32}$')


class _ReceiptError(ValueError):
    pass


def _bounded(path, limit):
    if not stat.S_ISREG(path.lstat().st_mode) or path.absolute() != path.resolve():
        raise _ReceiptError('noncanonical_verification_path')
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise _ReceiptError('noncanonical_verification_path')
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise _ReceiptError('oversized_verification_evidence')
    return data


def _ledger_rows(raw, path, route, preflight_sha):
    # Receipt history includes failures and interrupted starts. Bind the exact
    # bytes we consume without folding current gate status or replaying snapshots.
    try:
        ledger = json.loads(raw.decode('utf-8'))
    except json.JSONDecodeError as error:
        raise _ReceiptError('invalid_gate_ledger_binding') from error
    if ledger == {}:
        return []
    if (not isinstance(ledger, dict) or ledger.get('invalid_json')
            or not ledger_matches_snapshot(ledger, path, route, preflight_sha=preflight_sha)):
        raise _ReceiptError('invalid_gate_ledger_binding')
    return [row for row in ledger.get('entries', []) if isinstance(row, dict)]


def _matching_generation(session, run):
    # Older native readers collapsed malformed generations to zero. JSON
    # booleans and floats also compare equal to integers in Python.
    if not isinstance(session, dict):
        return False
    current = session.get('resume_generation', 0)
    registered = run.get('resume_generation', 0)
    return type(current) is int and type(registered) is int and current == registered >= 0


def _receipt_route(preflight, project, rules, run):
    """Apply the same identity checks to local, current and legacy probe results."""
    if not isinstance(preflight, dict) or not isinstance(preflight.get('rules'), str):
        raise _ReceiptError('invalid_verification_binding')
    expected_rules = Path(preflight['rules']).resolve() if rules is None else rules
    run_id = run.get('run_id')
    if (not isinstance(run_id, str) or not run_id.strip() or preflight.get('agent_run_id') != run_id
            or preflight.get('project') != str(project) or preflight['rules'] != str(expected_rules)):
        raise _ReceiptError('foreign_preflight_binding')
    route, session = preflight.get('route'), preflight.get('runtime_session')
    gates = route.get('gates') if isinstance(route, dict) else None
    if (not isinstance(gates, list) or not all(isinstance(gate, str) and gate.strip() for gate in gates)
            or not ('tests' in gates or 'review hook' in gates)
            or not isinstance(session, dict)
            or not all(isinstance(session.get(k), str) and session[k].strip() for k in ('runtime', 'session_id'))
            or not _matching_generation(session, run)
            or run.get('route_fingerprint') != route_fingerprint(route)):
        raise _ReceiptError('invalid_verification_binding')
    return route


def _bound(project, rules, path):
    state = project_state_dir_target(project).resolve()
    if not path.resolve().is_relative_to(state):
        raise _ReceiptError('foreign_verification_path')
    run = active_run_bindings(project, frozenset({'running', 'completed'})).get(
        evidence_binding_key(project, path))
    if not run:
        raise _ReceiptError('unregistered_verification_run')
    ledger_path = gate_evidence_path_for_preflight(path)
    native_bound = _native_bound_preflight(project, rules, state, path, ledger_path, run)
    if native_bound is not None:
        preflight, preflight_sha, ledger_sha = native_bound
        route = _receipt_route(preflight, project, rules, run)
        ledger_raw = _bounded(ledger_path, 8 * 1024 * 1024)
        if hashlib.sha256(ledger_raw).hexdigest() != ledger_sha:
            raise _ReceiptError('verification_changed_during_read')
        rows = _ledger_rows(ledger_raw, path, route, preflight_sha)
        if not _native_verify_unchanged(path, ledger_path, preflight_sha, ledger_sha):
            raise _ReceiptError('verification_changed_during_read')
        return preflight, rows
    raw = _bounded(path, 1024 * 1024)
    preflight = json.loads(raw)
    route = _receipt_route(preflight, project, rules, run)
    ledger_raw = _bounded(ledger_path, 8 * 1024 * 1024)
    rows = _ledger_rows(ledger_raw, path, route, hashlib.sha256(raw).hexdigest())
    if (ledger_raw != _bounded(ledger_path, 8 * 1024 * 1024)
            or raw != _bounded(path, 1024 * 1024)):
        raise _ReceiptError('verification_changed_during_read')
    return preflight, rows


def _native_bound_preflight(project, rules, state, path, ledger_path, run):
    if not NativeProbe.available():
        return None
    reply = NativeProbe.request('--completion-probe', 'verification-receipt-binding', {
        'mode': 'bound_preflight',
        'project': str(project),
        'rules': str(rules) if rules is not None else None,
        'state_dir': str(state),
        'evidence_path': str(path),
        'ledger_path': str(ledger_path),
        'run': run,
    })
    if not isinstance(reply, dict) or type(reply.get('ok')) is not bool:
        return None
    if reply['ok'] is False:
        reason = reply.get('reason')
        if isinstance(reason, str) and reason:
            raise _ReceiptError(reason)
        return None
    preflight = reply.get('preflight')
    preflight_sha = reply.get('preflight_sha256')
    ledger_sha = reply.get('ledger_sha256')
    if (set(reply) == {'ok', 'preflight', 'preflight_sha256', 'ledger_sha256'}
            and isinstance(preflight, dict)
            and all(isinstance(s, str) and re.fullmatch('[0-9a-f]{64}', s) for s in (preflight_sha, ledger_sha))):
        return preflight, preflight_sha, ledger_sha
    return None


def _native_verify_unchanged(path, ledger_path, preflight_sha, ledger_sha):
    # A bare success from an older reader cannot prove this particular recheck.
    nonce = secrets.token_hex(16)
    reply = NativeProbe.request('--completion-probe', 'verification-receipt-binding', {
        'mode': 'verify_unchanged',
        'nonce': nonce,
        'evidence_path': str(path),
        'ledger_path': str(ledger_path),
        'preflight_sha256': preflight_sha,
        'ledger_sha256': ledger_sha,
    })
    if isinstance(reply, dict) and type(reply.get('ok')) is bool:
        if reply == {'ok': True, 'nonce': nonce}:
            return True
        if reply.get('reason') == 'verification_changed_during_read':
            return False
        if isinstance(reply.get('reason'), str) and reply['reason']:
            raise _ReceiptError(reply['reason'])
    # Fall back to bounded Python canonical hash check when native declines.
    return (hashlib.sha256(_bounded(ledger_path, 8 * 1024 * 1024)).hexdigest() == ledger_sha
            and hashlib.sha256(_bounded(path, 1024 * 1024)).hexdigest() == preflight_sha)


def _ids(value):
    if (not isinstance(value, list) or len(value) > 1024
            or any(not isinstance(v, str) or len(v.encode('utf-8')) > 512 for v in value)
            or sum(len(v.encode('utf-8')) for v in value) > 65536):
        raise _ReceiptError('invalid_executed_test_ids')
    return value


def _fact(row, preflight, reuse, *, live, timeline=False, required=()):
    fields = row.get('fields') or {}
    raw = fields.get('execution', '') if isinstance(fields, dict) else ''
    pending = timeline and not raw and isinstance(fields, dict) and 'execution_started' in fields
    if pending:
        raw = fields['execution_started']
    if row.get('source') != 'execution' or not isinstance(raw, str) or not raw or len(raw.encode()) > 262144:
        raise _ReceiptError('missing_execution_observation')
    data = json.loads(raw)
    if (not isinstance(data, dict) or data.get('schema_version') != 1
            or not isinstance(data.get('id'), str) or not _ID.fullmatch(data['id'])):
        raise _ReceiptError('incomplete_execution_observation')
    if not pending and (type(data.get('exit_code')) is not int or type(data.get('tests_run')) is not int
            or data['tests_run'] < (0 if timeline else 1) or type(data.get('successful')) is not bool
            or (not timeline and data.get('inputs_unchanged') is not True)):
        raise _ReceiptError('incomplete_execution_observation')
    argv, snapshot = data.get('argv'), data.get('snapshot')
    if (not isinstance(argv, list) or len(argv) != 6 or not all(isinstance(s, str) for s in argv)
            or argv[1] != '-B' or not isinstance(snapshot, dict)
            or snapshot.get('schema_version') not in (1, 2) or not isinstance(snapshot.get('states'), dict)
            or snapshot.get('project') != preflight['project'] or snapshot.get('rules') != preflight['rules']
            or snapshot.get('session') != preflight.get('runtime_session')):
        raise _ReceiptError('foreign_execution_binding')
    runners = {Path(__file__).with_name('agent_unittest_result.py').resolve(),
               Path(preflight['rules']) / 'scripts' / 'agent_unittest_result.py'}
    project = Path(preflight['project'])
    if (Path(argv[2]).resolve() not in runners or Path(argv[3]).resolve() != project
            or not Path(argv[4]).resolve().is_relative_to(project)):
        raise _ReceiptError('foreign_execution_target')
    if live:
        candidate = {'gate': 'tests', 'status': 'SUCCESS'}
        if snapshot.get('schema_version') == 2:
            candidate['input_paths'] = snapshot.get('input_paths')
        current = reuse.prepare([candidate])[0].get('reuse_snapshot')
        if current != snapshot:
            raise _ReceiptError('stale_verification_snapshot')
    successful = (not pending and data['successful'] and data['exit_code'] == 0
                  and data['tests_run'] > 0 and data.get('inputs_unchanged') is True)
    if (row.get('status') != ('SUCCESS' if successful else 'FAIL')
            or not timeline and not successful and data['exit_code'] == 0):
        raise _ReceiptError('inconsistent_execution_outcome')
    pattern = argv[5]
    selectors = json.loads(pattern[len('@selectors:'):]) if pattern.startswith('@selectors:') else []
    if not isinstance(selectors, list) or not all(isinstance(s, str) for s in selectors):
        raise _ReceiptError('malformed_verification_selectors')
    passed, failed = ([], []) if pending else (_ids(data.get('passed_ids')), _ids(data.get('failed_ids')))
    passed_labels = data.get('passed_selectors', [])
    failed_labels = data.get('failed_selectors', [])
    for labels in (passed_labels, failed_labels):
        if not isinstance(labels, list) or len(labels) > 64 or any(label not in selectors for label in labels):
            raise _ReceiptError('invalid_observed_selectors')
    if successful and not passed and not passed_labels:
        raise _ReceiptError('missing_executed_test_ids')
    if not timeline and successful != live:
        raise _ReceiptError('verification_not_passing' if live else 'before_fail_did_not_fail')
    return _project_fact(data, snapshot, {
        'successful': successful, 'pending': pending, 'pattern': pattern,
        'passed_ids': passed, 'failed_ids': failed, 'passed_selectors': passed_labels,
        'failed_selectors': failed_labels, 'selectors': selectors, 'test_directory': argv[4],
        'ids_complete': data.get('ids_complete') is True,
    }, native=not timeline, required=required)


def _project_fact(data, snapshot, fields, *, native, required):
    snapshot_json = json.dumps(snapshot, sort_keys=True)
    observed = {'id': data['id'], 'exit_code': data.get('exit_code'),
                'tests_run': data.get('tests_run', 0)}
    fact = {**fields, **observed, 'inputs_sha256': hashlib.sha256(snapshot_json.encode()).hexdigest()}
    if not native:
        return fact
    prefix = 'passed' if fields['successful'] else 'failed'
    ids = fields[prefix + '_ids'] + fields[prefix + '_selectors']
    chosen = set(fact['selectors'])
    if NativeProbe.available():
        projected = NativeProbe.request('--completion-probe', 'verification-receipt-fact',
                                        {**fields, 'data': observed, 'snapshot_json': snapshot_json,
                                         'required': required})
        if isinstance(projected, dict):
            positions = projected.get('matches')
            if (isinstance(positions, list) and len(positions) == len(required)
                    and projected == {**fact, 'matches': positions}
                    and all(type(index) is int and 0 <= index < len(ids)
                            and _covers([ids[index]], [selector]) and _in_scope(selector, chosen)
                            for selector, index in zip(required, positions))):
                return fact
    matched = _indexed_labels(set(required), ids) if len(required) > 3 else None
    if any(not _in_scope(selector, chosen) or
           not (selector in matched if matched is not None else _covers(ids, [selector]))
           for selector in required):
        raise _ReceiptError('missing_required_selector')
    return fact


def _covers(ids, selectors):
    return all(any(test_id == sel or test_id.startswith(sel + '.')
                   or test_id.endswith('_FailedTest.' + sel) for test_id in ids)
               for sel in selectors)


def _selection_covers(fact, selector, ids):
    return (_covers(ids, [selector]) and (not fact['selectors']
            or any(selector == chosen or selector.startswith(chosen + '.') for chosen in fact['selectors'])))


def covered_executions(facts, selectors, test_directory):
    """Map currently verified selectors to their last passing execution IDs."""
    return covered_execution_plan(facts, selectors, test_directory, None)[0]


def _pairing_patterns(rows):
    """Share only identical command text. Parsed selector equality is insufficient."""
    chars = 0
    for row in rows:
        if row is not None:
            if type(row) is not dict or type(row.get('pattern')) is not str or 'pattern_from' in row:
                return rows
            chars += len(row['pattern'])
    if chars * 12 < 1024 * 1024 or (chars <= 1024 * 1024 and len(json.dumps(rows)) <= 1024 * 1024):
        return rows
    literals, packed = {}, []
    for i, row in enumerate(rows):
        if row is not None:
            prior = literals.setdefault(row['pattern'], i)
            if prior != i:
                row = row.copy()
                del row['pattern']
                row['pattern_from'] = prior
        packed.append(row)
    return packed


def _coverage_payload(request):
    """Intern repeated observation lists only for oversized admitted histories."""
    facts = _pairing_patterns(request['facts'])
    packed_patterns = facts is not request['facts']
    if packed_patterns:
        request = dict(request, facts=facts)
    successes = [row for row in facts if type(row) is dict and row.get('successful') is True]
    failures = [row for row in facts if type(row) is dict and row.get('successful') is False]
    # A partially passing suite is still a failure. Its successful tests
    # cannot supply a witness and must not crowd the actual failures out
    # of the bounded request. Preserve all pairing and revocation inputs.
    if any(row.get('passed_ids') or row.get('passed_selectors') for row in failures):
        facts = [{k: v for k, v in row.items() if k not in ('passed_ids', 'passed_selectors')}
                 if type(row) is dict and row.get('successful') is False else row for row in facts]
        request = dict(request, facts=facts)
    if len(successes) < 2 and len(failures) < 2:
        return request
    chars = failure_chars = 0
    for row in successes + failures:
        fields = ('passed_ids', 'passed_selectors', 'selectors') if row['successful'] else ('failed_ids', 'selectors')
        if not row['successful'] and type(row.get('ids_complete')) is not bool:
            return request
        for field in fields:
            values = row.get(field)
            if type(values) is not list or not all(type(v) is str for v in values):
                return request
            size = sum(map(len, values))
            chars += size
            if not row['successful']:
                failure_chars += size
    # The default encoder uses at most two escaped UTF-16 units per scalar.
    # Avoid a second serialization for ordinary small observations.
    if not packed_patterns and chars * 12 < 1024 * 1024:
        return request
    if chars <= 1024 * 1024 and len(json.dumps(request)) <= 1024 * 1024:
        return request
    sets, slots, indexed = [], {}, []
    for row in facts:
        if type(row) is dict and row.get('successful') is True:
            row = row.copy()
            ids, labels = row.pop('passed_ids'), row.pop('passed_selectors')
            key = (tuple(ids), tuple(labels))
            if key not in slots:
                slots[key] = len(sets)
                sets.append([ids, labels])
            row['pass_set'] = slots[key]
        indexed.append(row)
    # An older engine must decline. Keep the original rows for local
    # validation, including resets, paired starts and intervening failures.
    payload = request.copy()
    del payload['facts']
    payload.update(indexed_facts=indexed, pass_sets=sets)
    repeated = len(sets) < len(successes)
    if repeated and failure_chars <= 1024 * 1024 and len(json.dumps(payload)) <= 1024 * 1024:
        return payload
    if len(failures) >= 2:
        # A successful rerun between equal failures must still be revoked
        # at its own position. Never rewrite an admitted fact in place.
        copies = []
        for i, row in enumerate(indexed):
            if type(row) is dict and row.get('successful') is False:
                indexed[i] = row.copy()
                copies.append(indexed[i])
        payload['failure_sets'] = _index_failures(copies)
        repeated |= type(payload['failure_sets']) is dict or len(payload['failure_sets']) < len(copies)
        if repeated and len(json.dumps(payload)) <= 1024 * 1024:
            return payload
    if len(sets) > 1:
        packed = _overlapping_pass_sets(sets)
        if packed is not None:
            compact = dict(payload, pass_sets=packed)
            if len(json.dumps(compact)) <= 1024 * 1024:
                return compact
            payload = compact
    # Scope is independent of the observed IDs. A suite can report the
    # same tests under different requested parents on successive reruns.
    if len(successes) >= 2:
        rows = [row for row in indexed if type(row) is dict and row.get('successful') is True]
        scopes = {}
        refs = [scopes.setdefault(tuple(row['selectors']), len(scopes)) for row in rows]
        if len(scopes) < len(rows):
            for row, slot in zip(rows, refs):
                del row['selectors']  # Private copies only. Legacy readers must decline.
                row['selector_set'] = slot
            payload['selector_sets'] = list(map(list, scopes))
            repeated = True
            if len(json.dumps(payload)) <= 1024 * 1024:
                return payload
    if len(sets) > 1:
        packed = _overlapping_pass_sets(sets, include_labels=True)
        if packed is not None:
            return dict(payload, pass_sets=packed)
    return payload if repeated else request


def _overlapping_pass_sets(sets, *, include_labels=False):
    # A changing subset of one suite can overflow even when no two
    # observations are identical. Keep labels and ID order per observation.
    ids = {}
    rows = [([ids.setdefault(test, len(ids)) for test in passed], labels)
            for passed, labels in sets]
    if include_labels:
        # Observations need not cover the requested scope. Intern only
        # names that actually passed, retaining every position per set.
        observed = {}
        indexed = [[slots, [observed.setdefault(name, len(observed)) for name in labels]]
                   for slots, labels in rows]
        if len(observed) < sum(len(labels) for _, labels in sets):
            return {'ids': list(ids), 'labels': list(observed), 'sets': indexed}
        return None
    if len(ids) < sum(len(passed) for passed, _ in sets):
        # Older readers require an array and decline this representation.
        return {'ids': list(ids), 'sets': rows}
    return None


def covered_execution_plan(facts, selectors, test_directory, batch, *, admitted_newest=False):
    """Pair newest-first admissions, or consume an already paired oldest-first history."""
    if NativeProbe.available():
        if not isinstance(facts, list):
            facts = list(facts)
        request = {'facts': facts, 'selectors': selectors, 'test_directory': test_directory}
        if batch is not None:
            request['batch'] = batch
        operation = 'verification-receipt-selection' if admitted_newest else 'verification-coverage'
        if admitted_newest:
            request['include_terminals'] = True
        result = NativeProbe.request('--completion-probe', operation, _coverage_payload(request))
        keys = {'coverage', 'terminals'} if admitted_newest else {'coverage'}
        if batch is not None:
            keys.add('batch')
        if isinstance(result, dict) and 'coverage' in result and set(result) <= keys:
            newest = _selection_history(facts, result) if admitted_newest else reversed(facts)
            covered = _bound_coverage(result['coverage'], newest, selectors, test_directory)
            if covered is not None:
                return covered, result.get('batch')
    if admitted_newest:
        facts = (fact for _, fact in _pair_timeline(enumerate(facts)))
    return _local_coverage(facts, selectors, test_directory), None


def _local_coverage(facts, selectors, test_directory):
    covered = {}
    for fact in facts:
        if fact is None:
            covered.clear()
        elif fact['test_directory'] == test_directory:
            if fact['successful']:
                ids = fact['passed_ids'] + fact['passed_selectors']
                for selector in selectors:
                    if _selection_covers(fact, selector, ids):
                        covered[selector] = fact['id']
            else:
                for label in _failed_labels(covered, fact):
                    covered.pop(label)
    return covered


def _row_id(row):
    try:
        fields = row.get('fields')
        raw = fields.get('execution', '') if isinstance(fields, dict) else ''
        data = json.loads(raw) if isinstance(raw, str) and len(raw.encode()) <= 262144 else {}
        return data.get('id', '') if isinstance(data, dict) else ''
    except (ValueError, TypeError):
        return ''


def _admitted_facts(rows, preflight, reuse, *, live):
    """Admit newest first, retaining invalidations and unpaired starts."""
    facts = []
    for index in range(len(rows) - 1, -1, -1):
        row = rows[index]
        if row.get('gate') != 'tests' or row.get('source') != 'execution':
            continue
        try:
            fact = _fact(row, preflight, reuse, live=live, timeline=True)
        except _ReceiptError as error:
            if str(error) == 'stale_verification_snapshot':
                continue
            fields = row.get('fields') or {}
            # Older start rows have no ID. Only an adjacent, validated terminal
            # result with the same recorded command closes such a row.
            check = fields.get('check') if isinstance(fields, dict) else None
            if (str(error) == 'missing_execution_observation' and row.get('status') == 'FAIL'
                    and isinstance(check, str) and check and 'execution_started' not in fields
                    and 'execution' not in fields and fields.get('result') == 'incomplete'
                    and facts and facts[-1][0] == index + 1
                    and facts[-1][1] and not facts[-1][1]['pending']
                    and check == (rows[index + 1].get('fields') or {}).get('check')):
                continue
            facts.append((index, None))
            continue
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            facts.append((index, None))
            continue
        facts.append((index, fact))
    return facts


def _timeline_payload(facts, target):
    # Keep the full local records for witness checks and for history callers.
    pairing = ('id', 'inputs_sha256', 'test_directory', 'pattern', 'pending')
    rows = [None if fact is None else {k: fact[k] for k in pairing} for _, fact in facts]
    if target is None:
        return {'facts': _pairing_patterns(rows)}
    failures = []
    for row, (_, fact) in zip(rows, facts):
        if row is not None:
            row['successful'] = fact['successful']
            if not fact['successful']:
                row.update({k: fact[k] for k in ('failed_ids', 'ids_complete', 'selectors')})
                failures.append(row)
    if len(failures) >= 2:
        chars = sum(sum(map(len, row[k])) for row in failures for k in ('failed_ids', 'selectors'))
        if chars * 12 >= 1024 * 1024 and (chars > 1024 * 1024 or len(json.dumps(rows)) > 1024 * 1024):
            # Intern failures on the private rows before copying patterns.
            sets = _index_failures(failures)
            return {'timeline': _pairing_patterns(rows), 'failure_sets': sets, 'target': target}
    return {'facts': _pairing_patterns(rows), 'target': target}


def _index_failures(failures):
    """Replace failure inputs on private row copies, never admitted facts."""
    slots, sets = {}, []
    for row in failures:
        ids, complete, labels = row.pop('failed_ids'), row.pop('ids_complete'), row.pop('selectors')
        key = (tuple(ids), complete, tuple(labels))
        if key not in slots:
            slots[key] = len(sets)
            sets.append(dict(failed_ids=ids, ids_complete=complete, selectors=labels))
        row['failure_set'] = slots[key]
    # Distinct retries can share nearly all failures. Only the literal
    # IDs are shared, never the requested scope or completeness decision.
    if len(sets) > 1 and len(json.dumps(sets)) > 1024 * 1024:
        names, indexed = {}, []
        for item in sets:
            refs = [names.setdefault(name, len(names)) for name in item['failed_ids']]
            indexed.append(dict(failed_slots=refs, ids_complete=item['ids_complete'],
                                selectors=item['selectors']))
        if len(names) < sum(len(item['failed_ids']) for item in sets):
            return {'ids': list(names), 'sets': indexed}
    return sets


def _timeline(rows, preflight, reuse, *, live, target=None):
    """Pair a start with its terminal result, retaining interrupted attempts."""
    facts = _admitted_facts(rows, preflight, reuse, live=live)
    if facts and NativeProbe.available():
        payload = _timeline_payload(facts, target)
        payload['include_terminals'] = True
        result = NativeProbe.request('--completion-probe', 'verification-receipt-timeline', payload)
        if target is not None and type(result) is dict and set(result) == {'invalidated_by'}:
            pos = result['invalidated_by']
            if type(pos) is int and 0 <= pos < len(facts):
                # Only accept a witness retained after pairing. An unmatched
                # native claim must never mask a later real failure.
                witness = facts[pos]
                if _invalidates(witness[1], target) and witness in _newest_first(facts):
                    return iter((witness,))
        positions = result.get('positions') if isinstance(result, dict) else None
        if (isinstance(positions, list)
                and all(type(pos) is int and 0 <= pos < len(facts) for pos in positions)
                and positions == sorted(set(positions), reverse=True)):
            if _closed_starts([row for _, row in facts], result):
                if positions == [pos for pos in reversed(range(len(facts))) if not facts[pos][1]['pending']]:
                    return (facts[pos] for pos in positions)
            elif (len(positions) == len(facts) and not any(f and f['pending'] for _, f in facts)
                    or [facts[pos] for pos in positions] == list(_pair_timeline(facts))):
                return (facts[pos] for pos in positions)
    return _pair_timeline(facts)


def _invalidates(fact, target):
    return fact is None or (not fact['successful']
        and fact['test_directory'] == target['test_directory']
        and ExecutionReceipts.failure_overlaps(fact, target['selectors']))


def _pair_timeline(facts):
    return reversed(list(_newest_first(facts)))


def _newest_first(facts):
    completed = set()
    for index, fact in facts:
        if fact is None:
            yield index, None
            continue
        key = (fact['id'], fact['inputs_sha256'], fact['test_directory'], fact['pattern'])
        if not fact['pending']:
            completed.add(key)
        elif key in completed:
            continue
        yield index, fact


def _coverage_verdict(covered, selectors):
    missing = [selector for selector in selectors if selector not in covered]
    if missing:
        return {'ok': False, 'reason': 'missing_required_selector', 'missing_selectors': missing}
    return {'ok': True, 'reason': 'observed_verification_verified',
            'execution_ids': list(dict.fromkeys(covered.values()))}


def _closed_starts(rows, result):
    """Check each dropped start against a newer terminal without rebuilding the pairing index."""
    terminals = result.get('terminals')
    if type(terminals) is not list:
        return False
    cursor = 0
    for position, row in enumerate(rows):
        if row is None:
            return False  # Preserve invalidations through reference pairing.
        if not row['pending']:
            continue
        slot = terminals[cursor] if cursor < len(terminals) else None
        if type(slot) is not int or not 0 <= slot < position:
            return False
        terminal = rows[slot]
        if terminal['pending'] or any(terminal[k] != row[k] for k in (
                'id', 'inputs_sha256', 'test_directory', 'pattern')):
            return False
        cursor += 1
    return cursor == len(terminals)


def _selection_history(rows, result):
    if _closed_starts(rows, result):
        return (row for row in rows if not row['pending'])
    return (fact for _, fact in _newest_first(enumerate(rows)))


def _selection_verdict(facts, selectors, directory):
    """Pair and fold the admitted ledger in one request, without rereading live inputs."""
    if facts and NativeProbe.available():
        rows = [fact for _, fact in facts]
        result = NativeProbe.request('--completion-probe', 'verification-receipt-selection', _coverage_payload({
            'include_verdict': True, 'include_terminals': True, 'facts': rows,
            'selectors': selectors, 'test_directory': directory,
        }))
        if isinstance(result, dict) and 'coverage' in result and set(result) <= {'coverage', 'verdict', 'terminals'}:
            paired = _selection_history(rows, result)
            covered = _bound_coverage(result['coverage'], paired, selectors, directory)
            if covered is not None:
                expected = _coverage_verdict(covered, selectors)
                verdict = result.get('verdict')
                if type(verdict) is dict and type(verdict.get('ok')) is bool and verdict == expected:
                    return verdict
                return expected
    paired = (fact for _, fact in _pair_timeline(facts))
    return _coverage_verdict(_local_coverage(paired, selectors, directory), selectors)


def _matched_success_labels(candidates, fact):
    ids = fact['passed_ids'] + fact['passed_selectors']
    if len(candidates) <= 3:
        return {label for label in candidates if _selection_covers(fact, label, ids)}
    matched = _indexed_labels(candidates, ids)
    chosen = set(fact['selectors'])
    return {label for label in matched if _in_scope(label, chosen)}


def _in_scope(label, chosen):
    if not chosen or label in chosen:
        return True
    end = label.find('.')
    while end >= 0:
        if label[:end] in chosen:
            return True
        end = label.find('.', end + 1)
    return False


def _indexed_labels(candidates, ids):
    matched = set()
    for test_id in ids:
        if test_id in candidates:
            matched.add(test_id)
        end = test_id.find('.')
        while end >= 0:
            prefix = test_id[:end]
            if prefix in candidates:
                matched.add(prefix)
            if prefix.endswith('_FailedTest') and test_id[end + 1:] in candidates:
                matched.add(test_id[end + 1:])
            end = test_id.find('.', end + 1)
    return matched


def _failed_labels(candidates, fact):
    failed = [item.removeprefix('unittest.loader._FailedTest.') for item in fact['failed_ids']]
    precise = fact['ids_complete'] and failed and all(
        all(part.isidentifier() for part in item.split('.')) for item in failed)
    affected = set(failed if precise else fact['selectors'])
    if not affected:
        return set(candidates)
    matched = _indexed_labels(candidates, affected)
    for label in candidates:
        end = label.find('.')
        while end >= 0:
            if label[:end] in affected:
                matched.add(label)
                break
            end = label.find('.', end + 1)
    return matched


def _bound_coverage(pairs, facts, selectors, directory):
    """Confirm both claimed and omitted proofs at each selector’s latest decision."""
    if not isinstance(pairs, list):
        return None
    pending = set(selectors)
    covered = {}
    for pair in pairs:
        if (not isinstance(pair, list) or len(pair) != 2 or not isinstance(pair[0], str)
                or pair[0] not in pending or pair[0] in covered or not isinstance(pair[1], str)
                or not _ID.fullmatch(pair[1])):
            return None
        covered[pair[0]] = pair[1]
    # Updating a proof replaces its ID without moving its insertion slot.
    # Walk back to each selector's last failure to bind the original slot.
    tracking = set(covered) if len(covered) > 1 else set()
    first = {}
    for index, fact in enumerate(facts):
        if not (pending or tracking) or fact is None:
            break
        if fact['test_directory'] != directory:
            continue
        candidates = pending | tracking
        if not fact['successful']:
            failed = _failed_labels(candidates, fact)
            if not failed.isdisjoint(pending.intersection(covered)):
                return None
            pending.difference_update(failed)
            tracking.difference_update(failed)
            continue
        matched = _matched_success_labels(candidates, fact)
        if any(covered.get(label) != fact['id'] for label in matched.intersection(pending)):
            return None
        pending.difference_update(matched)
        for label in matched.intersection(tracking):
            first[label] = -index
    if not pending.isdisjoint(covered):
        return None
    if first:
        ordered = sorted((label for label in dict.fromkeys(selectors) if label in first), key=first.get)
        if ordered != list(covered):
            return None
    return covered


def _review_fact(reader, evidence, file_path):
    from agent_review_attestation import ReviewAttestation
    preflight, rows, _ = reader._load(evidence)
    review = next((r for r in reversed(rows) if r.get('gate') == 'review hook'), None)
    if not review or review.get('status') != 'SUCCESS':
        raise _ReceiptError('missing_source_review')
    fields = review.get('fields') or {}
    if not isinstance(fields, dict):
        raise _ReceiptError('stale_or_invalid_source_review')
    att_path = ReviewAttestation.path(Path(evidence))
    record = None
    if NativeProbe.available():
        reply = NativeProbe.request('--completion-probe', 'verification-receipt-binding', {
            'mode': 'review_attestation_read',
            'attestation_path': str(att_path),
            'file_path': file_path,
            'ledger_binding': [fields.get(key) for key in (
                'review_attestation', 'review_scope', 'review_paths_fingerprint')],
        })
        if isinstance(reply, dict) and type(reply.get('ok')) is bool:
            if reply['ok'] is False and isinstance(reply.get('reason'), str) and reply['reason']:
                raise _ReceiptError(reply['reason'])
            if reply['ok'] is True and isinstance(reply.get('record'), dict):
                record = reply['record']
    if record is None:
        record = json.loads(_bounded(att_path, 4 * 1024 * 1024))
    # The canonical record can be valid for a different file.
    if (not isinstance(record, dict) or not isinstance(record.get('review_scope'), str)
            or not record['review_scope'].startswith('pathspec:')
            or type(record.get('review_paths')) is not list or file_path not in record['review_paths']):
        raise _ReceiptError('missing_review_file_coverage')
    failures = ReviewAttestation.failures(project=reader.project, rules=Path(preflight['rules']),
        evidence_path=Path(evidence), route=preflight['route'],
        ledger_fields=fields, ledger_source=review.get('source', ''),
        attestation=record)
    if failures:
        raise _ReceiptError('stale_or_invalid_source_review')
    return {'ok': True, 'kind': 'source_review', 'id': record['attestation_id']}


class ExecutionReceipts:
    def __init__(self, project, rules=None):
        self.project = Path(project).resolve()
        self.rules = Path(rules).resolve() if rules is not None else None
        self.cache = {}

    def _load(self, evidence):
        path = Path(evidence).absolute()
        if path not in self.cache:
            preflight, rows = _bound(self.project, self.rules, path)
            self.cache[path] = preflight, rows, GateEvidenceReuse(preflight)
        return self.cache[path]

    def inspect(self, evidence, *, selectors=(), execution_id='', historical_failure=False,
                test_directory=None):
        try:
            preflight, rows, reuse = self._load(evidence)
            rows = [r for r in rows if r.get('gate') == 'tests']
            selected = [r for r in rows if _row_id(r) == execution_id] if execution_id else rows[-1:]
            if not selected:
                raise _ReceiptError('missing_execution_observation')
            if execution_id and len(selected) != 1:
                raise _ReceiptError('ambiguous_execution_observation')
            row = selected[-1]
            fact = _fact(row, preflight, reuse, live=not historical_failure,
                         required=selectors)
            if test_directory is not None and Path(fact['test_directory']).resolve() != (self.project / test_directory).resolve():
                raise _ReceiptError('mismatched_test_directory')
            later = rows[rows.index(row) + 1:]
            target = {'selectors': selectors, 'test_directory': fact['test_directory']}
            for _, subsequent in () if historical_failure else _timeline(
                    later, preflight, reuse, live=True, target=target):
                if _invalidates(subsequent, target):
                    raise _ReceiptError('later_matching_verification_failed')
            return {'ok': True, 'reason': 'observed_verification_verified', **fact}
        except _ReceiptError as error:
            return {'ok': False, 'reason': str(error)}
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, RecursionError):
            return {'ok': False, 'reason': 'invalid_execution_evidence'}

    def history(self, evidence, *, live=True, admitted_newest=False):
        try:
            preflight, rows, reuse = self._load(evidence)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            return []
        tests = [row for row in rows if row.get('gate') == 'tests']
        if admitted_newest:
            return [fact for _, fact in _admitted_facts(tests, preflight, reuse, live=live)]
        return [fact for _, fact in _timeline(tests, preflight, reuse, live=live)]

    def inspect_selection(self, evidence, *, selectors, test_directory):
        if not selectors:
            return self.inspect(evidence, test_directory=test_directory)
        try:
            preflight, rows, reuse = self._load(evidence)
            directory = (self.project / test_directory).resolve()
            if not directory.is_relative_to(self.project):
                raise _ReceiptError('mismatched_test_directory')
            tests = [row for row in rows if row.get('gate') == 'tests']
            facts = _admitted_facts(tests, preflight, reuse, live=True)
            return _selection_verdict(facts, selectors, str(directory))
        except _ReceiptError as error:
            return {'ok': False, 'reason': str(error), 'missing_selectors': list(selectors)}
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            return {'ok': False, 'reason': 'invalid_execution_evidence', 'missing_selectors': list(selectors)}
    @staticmethod
    def failure_overlaps(fact, selectors):
        return not selectors or bool(_failed_labels(set(selectors), fact))

    def review(self, evidence, file_path):
        try:
            return _review_fact(self, evidence, file_path)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, RecursionError):
            return {'ok': False, 'reason': 'invalid_source_review'}
