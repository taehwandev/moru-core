"""Stable finding context and resolution backed by canonical local observations.

Owner: ReviewFindings; allowed imports: stdlib, review transport and read-only ExecutionReceipts;
forbidden: source/test execution, writes, providers and whole-task gate mutation.
Callers/tests: ReviewPacket, worker normalization; test_agent_review_findings
and test_agent_verification_receipts cover false claims and real executions.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping

from support.native_probe_transport import NativeProbe

MAX_FINDINGS = 50
_CLOSED = frozenset({'closed', 'resolved', 'fixed', 'wontfix', 'false_positive'})
_LOW = frozenset({'low', 'info', 'nit', 'style'})
_SHA = re.compile(r'^[0-9a-f]{64}$')
_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$')


def utf8_truncate(value, max_bytes):
    return value.encode('utf-8')[:max_bytes].decode('utf-8', errors='ignore')


def _sha(value):
    return value.lower() if isinstance(value, str) and _SHA.fullmatch(value.lower()) else None


def _finding_id(item, file, line, severity, claim):
    value = item.get('id', item.get('finding_id'))
    if isinstance(value, str) and _ID.fullmatch(value):
        return value
    body = [file, item.get('symbol') or line, severity, claim]
    return 'f-' + hashlib.sha256(json.dumps(body, ensure_ascii=False).encode()).hexdigest()[:12]


def _reference(value):
    if not isinstance(value, Mapping):
        return {}
    ref = {key: utf8_truncate(str(value[key]), limit) for key, limit in (
        ('kind', 32), ('outcome', 32), ('file', 160), ('finding_id', 64),
        ('selector', 240), ('receipt_ref', 160), ('execution_id', 64)) if value.get(key)}
    for key in ('exit_code', 'tests_run', 'executed'):
        if type(value.get(key)) is int:
            ref[key] = value[key]
    if _sha(value.get('source_sha256')):
        ref['source_sha256'] = _sha(value['source_sha256'])
    return ref


def _verification(value):
    if not isinstance(value, Mapping):
        return {}
    result = _reference(value)
    for key in ('before_fail', 'after_pass'):
        if key in value:
            result[key] = _reference(value[key])
    return result


def _matches_reference(ref, fact, entry, *, before=False):
    if not fact or fact.get('ok') is not True:
        return 'unobserved_verification'
    if ref.get('execution_id', fact.get('id')) != fact.get('id'):
        return 'mismatched_execution_id'
    if ref.get('finding_id', entry['id']) != entry['id']:
        return 'mismatched_finding_id'
    if ref.get('file', entry['file']) != entry['file']:
        return 'mismatched_verification_file'
    binding = entry['source_binding']
    expected = binding.get('original_sha256' if before else 'current_sha256')
    if ref.get('source_sha256', expected) != expected:
        return 'stale_verification_source'
    if before:
        if fact.get('successful') is not False or ref.get('outcome') == 'pass' or ref.get('exit_code') == 0:
            return 'before_fail_did_not_fail'
    else:
        if fact.get('successful') is not True and fact.get('kind') != 'source_review':
            return 'unobserved_verification'
        if ref.get('outcome', 'pass') != 'pass' or ref.get('exit_code', 0) != 0:
            return 'verification_not_passing'
        if any(ref.get(key, 1) <= 0 for key in ('tests_run', 'executed')):
            return 'skip_only_or_zero_executed'
    return None


def _resolution(entry, observed):
    claimed = entry['claimed_state']
    binding = entry['source_binding']
    if claimed not in _CLOSED:
        return ('reopened' if claimed == 'reopened' else
                'stale' if binding['status'] in ('changed', 'missing_source') else 'open'), None
    if not binding.get('current_sha256') or binding['status'] in ('missing_source', 'unverified_file'):
        return 'reopened', 'missing_source_binding'
    verification = entry.get('verification') or {}
    before = verification.get('before_fail')
    if before is not None:
        reason = _matches_reference(before, observed.get('before_fail'), entry, before=True)
        if reason:
            return 'reopened', reason
    ref = verification.get('after_pass', verification)
    reason = _matches_reference(ref, observed.get('after_pass'), entry)
    if reason:
        return 'reopened', reason
    if ref.get('kind') == 'source_review' and (entry.get('reproducible') or
            entry['severity'] not in _LOW and claimed not in ('false_positive', 'wontfix')):
        return 'reopened', 'test_verification_required'
    return 'resolved', None


def _claim_binding(item, file, snapshots):
    raw_binding, snap = item.get('source_binding') or {}, snapshots.get(file) or {}
    raw_binding = raw_binding if isinstance(raw_binding, Mapping) else {}
    current = _sha(snap.get('sha256'))
    original = _sha(raw_binding.get('original_sha256') or item.get('original_sha256') or item.get('source_sha256')) or current
    status = ('unverified_file' if not snap or snap.get('status') == 'unverified_file' else
              'missing_source' if snap.get('status') in ('missing', 'deleted') or not current else
              'changed' if original != current else 'unchanged')
    binding = {'status': status}
    if original:
        binding['original_sha256'] = original
    if current:
        binding['current_sha256'] = current
    claimed = utf8_truncate(str(item.get('claimed_state') or item.get('resolution') or
        item.get('state') or item.get('status') or 'open').lower(), 32)
    return binding, claimed


def _normalize(item, snapshots, observed, claim_bytes, compact):
    file = utf8_truncate(str(item.get('file') or '').strip(), 160)
    line = item.get('line', 0) if type(item.get('line')) is int else 0
    severity = utf8_truncate(str(item.get('severity') or 'info').lower(), 32)
    full_claim = str(item.get('claim') or '')
    fid = _finding_id(item, file, line, severity, full_claim)
    binding, claimed = _claim_binding(item, file, snapshots)
    entry = {'id': fid, 'file': file, 'line': max(0, line), 'severity': severity,
             'claim': utf8_truncate(full_claim, claim_bytes), 'claimed_state': claimed,
             'source_binding': binding}
    if item.get('reproducible') is True or item.get('requires_verification') is True:
        entry['reproducible'] = True
    if item.get('symbol'):
        entry['symbol'] = utf8_truncate(str(item['symbol']), 120)
    verification = _verification(item.get('verification'))
    if verification:
        entry['verification'] = verification
    facts = observed.get(fid) or {}
    state, reason = _resolution(entry, facts)
    entry['state'] = state
    if reason:
        entry['reopen_reason'] = reason
    if state == 'resolved':
        after = facts['after_pass']
        entry['resolution_evidence'] = {key: after[key] for key in
            ('id', 'kind', 'tests_run', 'inputs_sha256') if key in after}
    if compact and claimed == state:
        entry.pop('claimed_state')
    return entry


def _bound_finding(entry, raw, snapshots, observations, claim_bytes, compact):
    item = raw if isinstance(raw, Mapping) else {"claim": str(raw), "severity": "info"}
    file = utf8_truncate(str(item.get("file") or "").strip(), 160)
    binding, claimed = _claim_binding(item, file, snapshots)
    if entry.get("file") != file or entry["source_binding"] != binding:
        return False
    if claimed in _CLOSED:
        # Receipt lookup and closure must bind to the caller's actual reference.
        return entry == _normalize(item, snapshots, observations, claim_bytes, compact)
    state, reason = _resolution({"claimed_state": claimed, "source_binding": binding}, {})
    if compact and claimed == state:
        if "claimed_state" in entry:
            return False
    elif entry.get("claimed_state") != claimed:
        return False
    return (entry["state"] == state and entry.get("reopen_reason") == reason
            and "resolution_evidence" not in entry and type(entry.get("severity")) is str
            and type(entry.get("line")) is int and type(entry.get("claim")) is str)


def _finding_input(raw):
    # Transport only the fields read by normalize_one. Preserve full text
    # for identity hashing and all reference values for local rebinding.
    if type(raw) is not dict:
        return raw
    fields = ('id', 'finding_id', 'file', 'line', 'symbol', 'severity', 'claim',
              'claimed_state', 'resolution', 'state', 'status', 'source_sha256',
              'original_sha256', 'source_binding', 'reproducible', 'requires_verification', 'verification')
    row = {key: raw[key] for key in fields if key in raw}
    binding = row.get('source_binding')
    if type(binding) is dict:
        row['source_binding'] = {key: binding[key] for key in ('original_sha256',) if key in binding}
    verification = row.get('verification')
    if type(verification) is dict:
        keys = ('kind', 'outcome', 'file', 'finding_id', 'selector', 'receipt_ref', 'execution_id',
                'exit_code', 'tests_run', 'executed', 'source_sha256')
        row['verification'] = {key: verification[key] for key in keys if key in verification}
        for stage in ('before_fail', 'after_pass'):
            if stage in verification:
                ref = verification[stage]
                # Even an empty stage is significant to the resolution check.
                row['verification'][stage] = ({key: ref[key] for key in keys if key in ref}
                                              if type(ref) is dict else ref)
    return row


def _pack_unicode_claims(payload):
    # Preserve the full claim for stable identity before display truncation.
    # Leave ordinary records and unsupported Python values on the old path.
    rows = payload["raw_findings"]
    claims = [row.get("claim") if type(row) is dict else row for row in rows]
    chars = sum(len(s) for s in claims if type(s) is str and not s.isascii())
    if chars * 12 < 1024 * 1024:
        return
    from agent_review_packet_assembly import _encoded_json, _fits_transport

    try:
        if _fits_transport(payload):
            return
        encoded = _encoded_json(rows)
    except (TypeError, ValueError, OverflowError, RecursionError):
        return
    if encoded is not None:
        del payload["raw_findings"]
        payload["raw_findings_b64"] = encoded


def _native_normalize_findings(raw_findings, *, claim_bytes, max_findings, source_snapshots, compact, observations,
                               packet_paths):
    if (
        not NativeProbe.available()
        or type(claim_bytes) is not int or claim_bytes < 0
        or type(max_findings) is not int or max_findings < 0 or max_findings > 256
        or len(raw_findings) > 256
    ):
        return None
    payload = {
        "raw_findings": [_finding_input(row) for row in raw_findings[:max_findings]],
        "claim_bytes": claim_bytes,
        "max_findings": max_findings,
        "compact": bool(compact),
        "source_snapshots": dict(source_snapshots or {}),
        "observations": dict(observations or {}),
    }
    if packet_paths is not None:
        payload["packet_changed_paths"] = sorted(path for path in payload["source_snapshots"] if path in packet_paths)
    _pack_unicode_claims(payload)
    reply = NativeProbe.request("--completion-probe", "review-findings-normalize", payload)
    if type(reply) is not dict:
        return None
    if reply == {"error": "duplicate finding identity"}:
        raise ValueError("duplicate finding identity")
    bundled = packet_paths is not None and set(reply) == {"findings", "summary"}
    if (not bundled and set(reply) != {"findings"}) or type(reply["findings"]) is not list:
        return None
    items = reply["findings"]
    expected_len = min(len(raw_findings), max_findings)
    if len(items) != expected_len:
        return None
    seen = set()
    for entry, raw in zip(items, raw_findings):
        if (
            type(entry) is not dict
            or type(entry.get("id")) is not str or not entry["id"] or entry["id"] in seen
            or type(entry.get("state")) is not str or entry["state"] not in {"open", "reopened", "stale", "resolved"}
            or type(entry.get("source_binding")) is not dict
            or not _bound_finding(entry, raw, source_snapshots or {}, observations or {}, claim_bytes, compact)
        ):
            return None
        seen.add(entry["id"])
    return items, reply.get("summary")


def normalize_findings(raw_findings, *, claim_bytes=240, max_findings=MAX_FINDINGS,
                       source_snapshots=None, compact=False, observations=None):
    """Normalize claims; only the caller's separately observed facts can close them."""
    items, _ = _normalize_batch(raw_findings, claim_bytes=claim_bytes, max_findings=max_findings,
                                source_snapshots=source_snapshots, compact=compact, observations=observations)
    return items


def _normalize_batch(raw_findings, *, claim_bytes, max_findings, source_snapshots,
                     compact=False, observations=None, packet_paths=None):
    if not isinstance(raw_findings, (list, tuple)):
        return [], None
    native = _native_normalize_findings(
        raw_findings, claim_bytes=claim_bytes, max_findings=max_findings,
        source_snapshots=source_snapshots, compact=compact, observations=observations, packet_paths=packet_paths,
    )
    if native is not None:
        return native
    result, seen = [], set()
    for raw in raw_findings[:max_findings]:
        item = raw if isinstance(raw, Mapping) else {'claim': str(raw), 'severity': 'info'}
        entry = _normalize(item, source_snapshots or {}, observations or {}, claim_bytes, compact)
        if entry['id'] in seen:
            raise ValueError('duplicate finding identity')
        seen.add(entry['id'])
        result.append(entry)
    return result, None


def _native_build_re_review_summary(findings, *, provenance, changed_repo_paths):
    if not NativeProbe.available() or len(findings) > MAX_FINDINGS or type(provenance) is not str:
        return None
    groups = {}
    rows = []
    for index, entry in enumerate(findings):
        file = entry["file"]
        status = (entry.get("source_binding") or {}).get("status") or ""
        rows.append([entry["state"], status, groups.setdefault(file, index) if file else None,
                     file in (changed_repo_paths or ())])
    reply = NativeProbe.request("--completion-probe", "review-findings-summary", {"summary_rows": rows})
    return _decode_context(findings, provenance, reply, changed_repo_paths)


def build_re_review_summary(findings, *, provenance, changed_repo_paths=None):
    native = _native_build_re_review_summary(
        findings, provenance=provenance, changed_repo_paths=changed_repo_paths,
    )
    if native is not None:
        return native
    return _local_summary(findings, provenance, changed_repo_paths)


def _local_summary(findings, provenance, changed_repo_paths):
    counts = {key: 0 for key in ('open', 'reopened', 'stale', 'resolved')}
    unresolved, reopened, stale, paths = [], [], [], []
    for entry in findings:
        state, fid = entry['state'], entry['id']
        counts[state] += 1
        if state != 'resolved':
            unresolved.append(fid)
            if state == 'reopened':
                reopened.append(fid)
            binding = entry.get('source_binding') or {}
            if binding.get('status') in ('changed', 'missing_source') or state == 'stale':
                stale.append(fid)
            if entry['file'] and (entry['file'] in (changed_repo_paths or set()) or
                    binding.get('status') in ('changed', 'missing_source')):
                paths.append(entry['file'])
    return {'provenance': provenance, 'total': len(findings), 'counts': counts,
            'unresolved_ids': unresolved, 'reopened_ids': reopened,
            'stale_ids': stale, 'changed_paths': list(dict.fromkeys(paths))}


def _project_packet_context(findings, changed_repo_paths):
    provenance = 'registered_observations_and_caller_claims'
    # Group repeated paths by their first row index. Keep actual paths local.
    if len(findings) <= MAX_FINDINGS:
        rows = []
        path_groups = {}
        for index, entry in enumerate(findings):
            state, file = entry['state'], entry['file']
            changed = entry['source_binding']['status'] in ('changed', 'missing_source')
            include_path = state != 'resolved' and bool(file) and (
                changed or file in (changed_repo_paths or set()))
            path_group = path_groups.setdefault(file, index) if include_path else None
            rows.append([state, changed, path_group])
        reply = NativeProbe.request("--review-packet-probe", "finding-context", {"rows": rows})
        if reply is not None:
            summary = _decode_context(findings, provenance, reply, changed_repo_paths)
            if summary is not None:
                return summary
    return build_re_review_summary(findings, provenance=provenance, changed_repo_paths=changed_repo_paths)


def _decode_context(findings, provenance, reply, changed_repo_paths):
    if type(reply) is not dict:
        return None
    counts = reply.get('counts')
    states = ('open', 'reopened', 'stale', 'resolved')
    groups = ('unresolved_ids', 'reopened_ids', 'stale_ids', 'changed_paths')
    if (not isinstance(counts, list) or len(counts) != len(states)
            or any(type(n) is not int or n < 0 for n in counts) or sum(counts) != len(findings)):
        return None
    summary = {'provenance': provenance, 'total': len(findings), 'counts': dict(zip(states, counts))}
    if set(reply) != {'counts', *groups}:
        return None
    for group in groups:
        indices = reply.get(group)
        if (not isinstance(indices, list)
                or any(type(i) is not int or not 0 <= i < len(findings) for i in indices)
                or indices != sorted(set(indices))):
            return None
        field = 'file' if group == 'changed_paths' else 'id'
        values = [findings[i][field] for i in indices]
        if len(values) != len(set(values)) or (group == 'changed_paths' and '' in values):
            return None
        summary[group] = values
    if summary != _local_summary(findings, provenance, changed_repo_paths):
        return None
    return summary


def _observe(reader, project, entry, ref, *, before=False):
    from support.global_state import project_state_dir_target
    run_id = ref.get('receipt_ref', '')
    if not re.fullmatch(r'[0-9a-f]{32}', run_id):
        return {'ok': False}
    path = project_state_dir_target(project).resolve() / 'runs' / run_id / 'preflight.json'
    if ref.get('kind') == 'source_review' and not before:
        return reader.review(path, entry['file'])
    execution_id, selector = ref.get('execution_id', ''), ref.get('selector', '')
    if not re.fullmatch(r'[0-9a-f]{32}', execution_id) or not selector:
        return {'ok': False}
    return reader.inspect(path, execution_id=execution_id, selectors=[selector],
                          historical_failure=before)


def _observed_packet(first, observations, changed_repo_paths):
    if not NativeProbe.available() or len(first) > MAX_FINDINGS:
        return None
    # The Rust decision pass reads only these registered fact fields.
    # Keep the full observations for independent validation and evidence.
    decisions_input = {
        fid: {phase: {key: fact[key] for key in ("ok", "id", "kind", "successful") if key in fact}
              for phase, fact in facts.items()}
        for fid, facts in observations.items()
    }
    reply = NativeProbe.request("--completion-probe", "review-findings-normalize", {
        "mode": "observed_packet",
        "findings": [{k: v for k, v in row.items() if k not in ("claim", "symbol")} for row in first],
        "observations": decisions_input,
        "changed_repo_paths": sorted({row["file"] for row in first if row["file"] in (changed_repo_paths or ())}),
    })
    if type(reply) is not dict or set(reply) != {"decisions", "summary"}:
        return None
    decisions = reply["decisions"]
    if type(decisions) is not list or len(decisions) != len(first):
        return None
    findings = []
    for row, decision in zip(first, decisions):
        facts = observations.get(row["id"]) or {}
        if decision != list(_resolution(row, facts)):
            return None
        state, reason = decision
        entry = dict(row, state=state)
        entry.pop("reopen_reason", None)
        entry.pop("resolution_evidence", None)
        if reason:
            entry["reopen_reason"] = reason
        if state == "resolved":
            after = facts["after_pass"]
            entry["resolution_evidence"] = {key: after[key] for key in
                ("id", "kind", "tests_run", "inputs_sha256") if key in after}
        findings.append(entry)
    summary = reply["summary"]
    if _matches_packet_summary(summary, findings, changed_repo_paths):
        return findings, summary
    return None


def _matches_packet_summary(summary, findings, changed_repo_paths):
    return (type(summary) is dict and type(summary.get("total")) is int
            and type(summary.get("counts")) is dict
            and all(type(n) is int for n in summary["counts"].values())
            and summary == _local_summary(findings, "registered_observations_and_caller_claims", changed_repo_paths))


def collect_packet_findings(project, raw, read_source, *, claim_bytes=300, max_findings=50,
                            changed_repo_paths=None):
    """Read guarded source and registered observations without executing a check."""
    from pathlib import Path
    from agent_verification_receipts import ExecutionReceipts
    snapshots = {}
    admitted = raw[:max_findings]
    for item in admitted:
        file = item.get('file') if isinstance(item, Mapping) else ''
        if isinstance(file, str) and file and file not in snapshots:
            snapshots[file] = read_source(file)
    # Only the original packet caller counts omissions. Normalization,
    # duplicate detection and receipt lookup all use the same prefix.
    batch = admitted if type(max_findings) is int and 0 <= max_findings <= MAX_FINDINGS else raw
    packet_paths = (changed_repo_paths or ()) if len(batch) <= MAX_FINDINGS else None
    first, summary = _normalize_batch(batch, claim_bytes=claim_bytes, max_findings=max_findings,
                                      source_snapshots=snapshots, packet_paths=packet_paths)
    reader, observations = ExecutionReceipts(project), {}
    for entry in first:
        if entry['claimed_state'] not in _CLOSED:
            continue
        verification = entry.get('verification') or {}
        after = verification.get('after_pass', verification)
        observation = {'after_pass': _observe(reader, Path(project), entry, after)}
        if 'before_fail' in verification:
            observation['before_fail'] = _observe(reader, Path(project), entry, verification['before_fail'], before=True)
        observations[entry['id']] = observation
    if not observations:
        if _matches_packet_summary(summary, first, changed_repo_paths):
            return first, summary
        return first, _project_packet_context(first, changed_repo_paths)
    # A provisional summary can describe failures, never prove closure. Read
    # every receipt first and recheck each affected decision against its facts.
    if (summary is not None
            and all(type(fact) is dict and fact.get("ok") is False
                    for phases in observations.values() for fact in phases.values())
            and all(entry["state"] == "reopened"
                    and _resolution(entry, observations[entry["id"]]) == ("reopened", entry.get("reopen_reason"))
                    for entry in first if entry["id"] in observations)
            and _matches_packet_summary(summary, first, changed_repo_paths)):
        return first, summary
    packet = _observed_packet(first, observations, changed_repo_paths)
    if packet is not None:
        return packet
    normalized = normalize_findings(batch, claim_bytes=claim_bytes, max_findings=max_findings,
                                   source_snapshots=snapshots, observations=observations)
    summary = _project_packet_context(normalized, changed_repo_paths)
    return normalized, summary
