"""Owner: bounded AST-only local call contracts and constant declarations.
Allowed imports: stdlib AST/path/copy and private native transport; guarded source is supplied by the caller.
Forbidden: source imports/evaluation, providers, Git and filesystem writes.
Callers/tests: ReviewPacket; test_agent_review_packet_contracts.
Verification: static signatures, referenced constants, privacy and no recursion.
"""
import ast
import copy
import json
import re
from collections import Counter
from pathlib import Path

from support.native_probe_transport import NativeProbe

_PROBE_BYTES = 1024 * 1024


def _redact(node):
    result = copy.deepcopy(node)
    for child in ast.walk(result):
        if isinstance(child, ast.Constant) and isinstance(child.value, (str, bytes)):
            child.value = b'<redacted literal>' if isinstance(child.value, bytes) else '<redacted literal>'
        if isinstance(child, ast.keyword) and child.arg and re.search(r'KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL', child.arg, re.I):
            child.value = ast.Constant('<redacted literal>')
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = [*child.args.posonlyargs, *child.args.args]
            for index, arg in enumerate(args[len(args) - len(child.args.defaults):]):
                if re.search(r'KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL', arg.arg, re.I):
                    child.args.defaults[index] = ast.Constant('<redacted literal>')
            for index, arg in enumerate(child.args.kwonlyargs):
                if child.args.kw_defaults[index] is not None and re.search(r'KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL', arg.arg, re.I):
                    child.args.kw_defaults[index] = ast.Constant('<redacted literal>')
    return result


def _local_sources(root, rel, module, level):
    base = Path(rel).parent
    if level:
        if level - 1 > len(base.parts):
            return []
        for _ in range(level - 1):
            base = base.parent
        bases = [base]
    else:
        bases = [base, Path('.')]
    paths = []
    for parent in bases:
        target = parent.joinpath(*module.split('.'))
        for candidate in (target.with_suffix('.py'), target / '__init__.py'):
            if (not candidate.is_absolute() and '..' not in candidate.parts
                    and (Path(root) / candidate).is_file() and candidate.as_posix() not in paths):
                paths.append(candidate.as_posix())
    return paths


def _module_import_bindings(tree):
    names, wildcard, pending = set(), False, list(tree.body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                wildcard |= alias.name == '*'
                names.add(alias.asname or alias.name.split('.')[0])
        else:
            pending.extend(ast.iter_child_nodes(node))
    return names, wildcard


def _definitions(tree, leaves):
    # Module is position zero. Every named parent precedes its children,
    # including declarations nested in control flow and async functions.
    defined, index = [], {}
    queue = [(tree, '' if leaves is None else 0)]
    for node, parent in queue:
        for child in ast.iter_child_nodes(node):
            owner = parent
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if leaves is None:
                    key = parent + child.name
                    defined.append(key)
                    index[key] = child
                    owner = key + '.'
                else:
                    defined.append((parent, child.name))
                    owner = len(defined)
                    if child.name in leaves:
                        index[owner] = child
            queue.append((child, owner))
    return defined, index


def _contract_facts(text, *, leaves=None):
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return None, {}, {}
    defined, index = _definitions(tree, leaves)
    assigned, stored = [], []
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        for target in targets:
            for name in ast.walk(target) if isinstance(target, (ast.Name, ast.Tuple, ast.List)) else ():
                if isinstance(name, ast.Name):
                    assigned.append(name.id)
                    if leaves is None or name.id in leaves:
                        index[name.id] = node
    for root in tree.body:
        if isinstance(root, (ast.Assign, ast.AnnAssign, ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef, ast.Import, ast.ImportFrom)):
            continue
        for node in ast.walk(root):
            names = ([node.id] if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
                     else [node.name] if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) else [])
            stored.extend(names)
    imports, wildcard = _module_import_bindings(tree)
    if wildcard:
        return tree, {'*': None}, {}
    facts = dict(assigned=assigned, stored=stored, imports=sorted(imports))
    facts['defined' if leaves is None else 'tree'] = defined
    return tree, index, facts


def _resolve_index(index, facts):
    seen = set(facts['imports'])
    for group in ('defined', 'assigned'):
        for name in facts[group]:
            if name in seen:
                index[name] = None
            seen.add(name)
    index.update(dict.fromkeys(facts['stored']))
    return index


def _contract_index(text):
    tree, index, facts = _contract_facts(text)
    return tree, _resolve_index(index, facts) if facts else index


def _reference_scope(definition):
    """Collect syntax facts in walk order, without resolving names or reading sources."""
    bindings, loads = [], []
    for node in ast.walk(definition):
        if isinstance(node, ast.arg):
            bindings.append(node.arg)
        elif isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Store):
                bindings.append(node.id)
            elif isinstance(node.ctx, ast.Load):
                loads.append((node.id, ''))
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            loads.append((node.value.id, node.attr))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            bindings.extend(alias.asname or alias.name.split('.')[0] for alias in node.names)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bindings.append(node.name)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node is not definition:
            bindings.append(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bindings.extend(node.names)
        elif type(node).__name__ in ('MatchAs', 'MatchStar', 'MatchMapping'):
            name = getattr(node, 'name', None) or getattr(node, 'rest', None)
            if name:
                bindings.append(name)
    return {'bindings': bindings, 'loads': loads}


def _local_references(scopes):
    for scope in scopes:
        shadowed = set(scope['bindings'])
        for name, attribute in scope['loads']:
            if name not in shadowed:
                yield name, attribute


def _owner_request(request):
    # A dotted declaration cannot be a bare load, import alias or assignment
    # target. Preserve its full identity and every occurrence, including
    # unselected duplicates, without repeating the enclosing class names.
    facts = request['local_bindings']
    flat, nested, keys = [], [], {}
    for name in facts['defined']:
        if '.' in name:
            nested.append(keys.setdefault(name, len(keys)))
        else:
            flat.append(name)
    if not nested:
        return request
    compact = dict(request, local_bindings=dict(facts, defined=flat, nested=nested))
    compact['scope_keys'] = [keys.get(name, name) for name in compact.pop('scope_names')]
    return compact


def _scope_request(request):
    # Keep the original probe shape while it fits. Intern syntax only, including
    # empty attributes. Shadowing and first-visible-use order belong to Rust.
    # Avoid materializing the full escaped JSON when the identifiers alone
    # already overflow the transport. Older probes require scope_names.
    if sum(map(len, request['local_bindings']['defined'])) + sum(map(len, request['scope_names'])) > _PROBE_BYTES:
        request = _owner_request(request)
    size = len(json.dumps(request))
    if size <= _PROBE_BYTES:
        return size, request
    if 'scope_names' in request:
        compact = _owner_request(request)
        if compact is not request:
            cost = len(json.dumps(compact))
            if cost <= _PROBE_BYTES:
                return cost, compact
            if cost < size:
                size, request = cost, compact
    words = {}

    def ordinal(word):
        return words.setdefault(word, len(words))

    scopes = [{
        'bindings': [ordinal(name) for name in scope['bindings']],
        'loads': [(ordinal(name), ordinal(attr)) for name, attr in scope['loads']],
    } for scope in request['scopes']]
    indexed = dict(request, scope_words=list(words), scopes=scopes)
    return min((size, request), (len(json.dumps(indexed)), indexed), key=lambda item: item[0])


def _pair_request(size, request):
    # Intern syntactic pairs, never visible uses. Even a shadowed load keeps
    # its position. Pairs may contain raw names or existing word ordinals.
    pairs = {}
    scopes = [dict(scope, loads=[pairs.setdefault(pair, len(pairs)) for pair in scope['loads']])
              for scope in request['scopes']]
    indexed = dict(request, scope_pairs=list(pairs), scopes=scopes)
    cost = len(json.dumps(indexed))
    if cost > _PROBE_BYTES and len(scopes) > 1:
        # Nested definitions can walk the same loads with different bindings.
        # Share just the ordered syntax, leaving first visible use to Rust.
        sequences = {}
        shared = [dict(bindings=scope['bindings'],
                       sequence=sequences.setdefault(tuple(scope['loads']), len(sequences)))
                  for scope in scopes]
        if len(sequences) < len(scopes):
            compact = dict(indexed, scopes=shared, scope_sequences=list(sequences))
            compact_cost = len(json.dumps(compact))
            if compact_cost < cost:
                cost, indexed = compact_cost, compact
        if cost > _PROBE_BYTES:
            # Different leading expressions can hide a shared nested walk.
            # Anchor fragments at the tail so an extra prefix does not shift
            # every boundary. Retain all uses, including shadowed repetitions.
            fragments, split = {}, []
            for scope in scopes:
                loads = scope['loads']
                slots = []
                for end in range(len(loads), 0, -256):
                    part = tuple(loads[max(0, end - 256):end])
                    slots.append(fragments.setdefault(part, len(fragments)))
                split.append(dict(bindings=scope['bindings'], fragments=slots[::-1]))
            compact = dict(indexed, scopes=split, scope_sequences=list(fragments))
            compact_cost = len(json.dumps(compact))
            if compact_cost < cost:
                cost, indexed = compact_cost, compact
    return (cost, indexed) if cost < size else (size, request)


def _import_request(request):
    # The module binding set also includes conditional imports. Only these
    # ordered declaration slots represent supported top-level imports.
    slots = {name: i for i, name in enumerate(request['local_bindings']['imports'])}
    indexed = dict(request)
    indexed['import_slots'] = [
        (module, level, [slots[name] if alias is None else (name, slots[alias])
                         for name, alias in names])
        for module, level, names in indexed.pop('import_declarations')
    ]
    return len(json.dumps(indexed)), indexed


def _binding_request(size, request):
    # Nested walks can repeat thousands of assignments in every enclosing
    # definition. Bindings are local membership facts. Keep their frequencies
    # separate from the ordered loads, including uses hidden by a binding.
    scopes = []
    for original in request['scopes']:
        counts = Counter(original['bindings'])
        if len(counts) == len(original['bindings']):
            scopes.append(original)
            continue
        scope = dict(original)
        del scope['bindings']  # Older planners must decline before resolving any references.
        scope['binding_counts'] = list(counts.items())
        scopes.append(scope)
    compact = dict(request, scopes=scopes)
    cost = len(json.dumps(compact))
    if cost < size:
        size, request = cost, compact
    if size <= _PROBE_BYTES or 'scope_words' not in request:
        return size, request

    # A nested assignment can introduce thousands of distinct names in
    # every enclosing walk. Bindings are membership only. Keep the ordered
    # loads intact and encode consecutive word slots as half-open intervals.
    scopes = []
    for original in request['scopes']:
        if not original.get('bindings'):
            scopes.append(original)
            continue
        ranges = []
        for slot in sorted(set(original['bindings'])):
            if ranges and ranges[-1][1] == slot:
                ranges[-1][1] += 1
            else:
                ranges.append([slot, slot + 1])
        scope = dict(original)
        if len(json.dumps(ranges)) < len(json.dumps(scope['bindings'])):
            del scope['bindings']
            scope['binding_ranges'] = ranges
        scopes.append(scope)
    compact = dict(request, scopes=scopes)
    cost = len(json.dumps(compact))
    return (cost, compact) if cost < size else (size, request)


def _declared_owners(request):
    # A conditional function can appear in all three columns. Borrow just
    # the spelling, once per column. Bare integers still name nested owners.
    facts = request['local_bindings']
    slots = {name: i for i, name in enumerate(facts['defined'])}

    def refs(values):
        available = slots.copy()
        return [[available.pop(name)] if name in available else name for name in values]

    key = 'scope_keys' if 'scope_keys' in request else 'scope_names'
    packed = dict(request, local_bindings=dict(facts, stored=refs(facts['stored'])))
    packed[key] = refs(request[key])
    return len(json.dumps(packed)), packed


def _plan_batches(requests):
    # Match the transport's ASCII JSON encoding including wrapper and commas.
    wrapper = len(json.dumps({'batch': []}))
    total = sum(size for size, _ in requests)
    if len(requests) > 1:
        total += wrapper + 2 * (len(requests) - 1)
    if total <= _PROBE_BYTES:
        return [[row for _, row in requests]]
    batches, batch, used = [], [], wrapper
    for size, row in requests:
        size, row = _pair_request(size, row)
        if size > _PROBE_BYTES and 'import_declarations' in row:
            size, row = _import_request(row)
        if size > _PROBE_BYTES:
            size, row = _binding_request(size, row)
        if size > _PROBE_BYTES:
            size, row = _declared_owners(row)
        if size > _PROBE_BYTES:
            return []
        if batch and used + 2 + size > _PROBE_BYTES:
            batches.append(batch)
            batch, used = [], wrapper
        used += size + (2 if batch else 0)
        batch.append(row)
    return [*batches, batch]


def _import_declarations(tree):
    # Keep only supported, top-level forms. Preserve declaration order and
    # repeated aliases so the planner can resolve the effective binding.
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module:
            yield node.module, node.level, [(a.name, a.asname) for a in node.names]
        elif isinstance(node, ast.Import):
            names = [(a.name, a.asname) for a in node.names if a.asname or '.' not in a.name]
            if names:
                yield None, 0, names


def _local_imports(declarations):
    return {
        alias or name: (module, name, level) if module else (name, '', 0)
        for module, level, names in declarations for name, alias in names
    }


def _contract_inputs(text, symbols):
    tree, index, facts = _contract_facts(text)
    candidates = []
    if not facts:
        return index, facts, [], candidates
    for name in symbols:
        if index.get(name) is not None:
            scope = _reference_scope(index[name])
            if scope['loads']:
                candidates.append((name, scope))
    # Once loads have been collected, only constants need a renderable node.
    # Keep declaration presence for shadow checks without retaining bodies.
    for name, node in index.items():
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            index[name] = True
    return index, facts, list(_import_declarations(tree)), candidates


def _native_contract_plans(root, inputs):
    requests = []
    for rel, (_, _, facts, declarations, candidates) in inputs.items():
        if candidates and (declarations or facts['assigned']):
            requests.append(_scope_request({
                'root': str(Path(root).resolve()), 'rel': rel,
                **({'import_declarations': declarations} if declarations else {'imports': {}}),
                'scopes': [scope for _, scope in candidates],
                'scope_names': [name for name, _ in candidates],
                'local_bindings': facts,
            }))
    if not requests:
        return {}, False
    batches = _plan_batches(requests)
    plans = {}
    for batch in batches:
        batched = len(batch) > 1
        payload = {'batch': batch} if batched else batch[0]
        reply = NativeProbe.request('--completion-probe', 'review-packet-contracts-plan', payload)
        if not isinstance(reply, dict):
            return {}, False
        rows = reply.get('plans') if batched else [reply]
        if not isinstance(rows, list) or len(rows) != len(batch):
            return {}, False
        for source, row in zip(batch, rows):
            plan = _decode_plan(row)
            if plan is None:
                return {}, False
            plans[source['rel']] = plan
    return plans, len(batches) < len(plans)


def _decode_plan(reply):
    if not isinstance(reply, dict) or not {'actions', 'omissions'}.issubset(reply):
        return None
    actions, omissions = reply['actions'], reply['omissions']
    if not isinstance(actions, list) or not isinstance(omissions, list):
        return None
    for action in actions:
        if (
            not isinstance(action, dict)
            or action.get('kind') not in ('imported', 'local')
            or not isinstance(action.get('path'), str)
            or not isinstance(action.get('symbol'), str)
        ):
            return None
    if any(not isinstance(item, dict) for item in omissions):
        return None
    return actions, omissions


def _qualified_node(index, symbol):
    parts = symbol.split('.')
    if all(index.get('.'.join(parts[:end])) is not None for end in range(1, len(parts))):
        return index.get(symbol)
    return None


def _sparse_target(target):
    # Only components of a requested path can participate in its lookup.
    # Keep every occurrence, even under an omitted parent. Original slots
    # prevent those children from attaching to a different ancestor.
    parts = {part for name in target['symbols'] for part in name.split('.')}
    facts = target['bindings']
    bindings = {key: [name for name in facts[key] if name in parts]
                for key in ('assigned', 'stored', 'imports')}
    bindings['sparse_tree'] = [(slot, parent, name)
                               for slot, (parent, name) in enumerate(facts['tree'], 1)
                               if name in parts]
    return dict(target, bindings=bindings)


def _counted_target(target):
    # A child of a repeated declaration cannot be reached through that
    # declaration. Keep its original parent slot, even if only the first
    # occurrence of the parent is transmitted. Rust decides visibility.
    facts = target['bindings']
    groups = {}
    for slot, parent, name in facts['sparse_tree']:
        groups.setdefault((parent, name), [slot, parent, name, 0])[3] += 1
    # A shared method spelling may occur under thousands of distinct parents.
    # Only its spelling refers back to a row. Slots remain original AST slots.
    first = {}
    for i, row in enumerate(groups.values()):
        ref = first.setdefault(row[2], i)
        if ref != i and len(str(ref)) <= len(row[2]):
            row[2] = ref
    bindings = {key: Counter(facts[key]) for key in ('assigned', 'stored', 'imports')}
    bindings['sparse_tree'] = list(groups.values())
    return dict(target, bindings=bindings)


def _prefix_target(target):
    # Use module-local tokens for equality only. No path spelling or AST
    # content needs to cross the probe for position lookup.
    names, prefixes, ends = {}, {}, []
    for symbol in target['symbols']:
        parent = 0
        for part in symbol.split('.'):
            key = names.setdefault(part, str(len(names)))
            parent = prefixes.setdefault((parent, key), len(prefixes) + 1)
        ends.append(parent)
    facts = target['bindings']
    compact = {key: [names[name] for name in facts[key]] for key in ('assigned', 'stored', 'imports')}
    # An omitted parent cannot match any part of a requested path. Keep
    # original slots and every remaining collision, even for blocked paths.
    connected, rows = {0}, []
    for slot, parent, name in facts['sparse_tree']:
        if parent in connected:
            connected.add(slot)
            rows.append((slot, parent, names[name]))
    compact['sparse_tree'] = rows
    return _counted_target(dict(bindings=compact, prefixes=list(prefixes), ends=ends))


def _target_positions(targets):
    if not targets:
        return None
    payload = {'targets': [row for _, _, row in targets]}
    if len(json.dumps(payload)) > _PROBE_BYTES:
        payload = {'targets': [_sparse_target(row) for row in payload['targets']]}
        if len(json.dumps(payload)) > _PROBE_BYTES:
            sparse = payload['targets']
            payload = {'targets': [_counted_target(row) for row in sparse]}
            if len(json.dumps(payload)) > _PROBE_BYTES:
                payload = {'targets': [_prefix_target(row) for row in sparse]}
                if len(json.dumps(payload)) > _PROBE_BYTES:
                    return None
    reply = NativeProbe.request('--completion-probe', 'review-packet-contracts-plan', payload)
    rows = reply['positions'] if isinstance(reply, dict) and set(reply) == {'positions'} else None
    if type(rows) is not list or len(rows) != len(targets):
        return None
    for positions, (_, index, target) in zip(rows, targets):
        if type(positions) is not list or len(positions) != len(target['symbols']):
            return None
        tree = target['bindings']['tree']
        for name, pos in zip(target['symbols'], positions):
            if pos is None:
                continue
            if type(pos) is not int or (pos or name) not in index:
                return None
            if pos:
                for part in reversed(name.split('.')):
                    if not pos or tree[pos - 1][1] != part:
                        return None
                    pos = tree[pos - 1][0]
                if pos:
                    return None
    return rows


def _target_fallback(index, facts, symbols):
    if 'tree' in facts:
        names = ['']
        for i, (parent, name) in enumerate(facts['tree'], 1):
            key = names[parent] + '.' + name if parent else name
            names.append(key)
            index[key] = index.get(i, True)
        facts = dict(facts, defined=names[1:])
    _resolve_index(index, facts)
    return {name: _qualified_node(index, name) for name in symbols}


def _imported_nodes(plans, read_source, resolve_targets):
    # Read only after action selection. Keep all AST nodes local and share a
    # guarded snapshot across symbols, including duplicate requests by callers.
    names = {}
    for actions, _ in plans.values():
        for action in actions:
            if action['kind'] == 'imported':
                names.setdefault(action['path'], {})[action['symbol']] = None
    modules, targets = {}, []
    for path, symbols in names.items():
        try:
            source = read_source(path)
        except (OSError, ValueError):
            continue
        leaves = {name.rsplit('.', 1)[-1] for name in symbols} if resolve_targets else None
        _, index, facts = _contract_facts(source, leaves=leaves)
        modules[path] = source, {}
        if facts:
            if not resolve_targets:
                modules[path][1].update(_target_fallback(index, facts, symbols))
            else:
                targets.append((path, index, {'bindings': facts, 'symbols': list(symbols)}))
    # Only spend a process saved by a combined snapshot, diff or source plan.
    # Resolve every admitted target together after the guarded reads.
    positions = _target_positions(targets)
    for i, (path, index, target) in enumerate(targets):
        nodes = modules[path][1]
        if positions is None:
            nodes.update(_target_fallback(index, target['bindings'], target['symbols']))
        else:
            nodes.update((name, index[pos or name]) for name, pos in zip(target['symbols'], positions[i])
                         if pos is not None)
    return modules


def _apply_native_contract_plan(section_builder, text, index, modules, actions, plan_omissions):
    sections, omissions = [], list(plan_omissions)
    for action in actions:
        target_rel, symbol = action['path'], action['symbol']
        if action['kind'] == 'imported':
            if target_rel not in modules:
                omissions.append(dict(kind='contract', path=target_rel, symbol=symbol, reason='guarded_source_unavailable'))
                continue
            source, nodes = modules[target_rel]
            node = nodes.get(symbol)
        else:
            source, node = text, index.get(symbol)
        try:
            section = section_builder(target_rel, symbol, node, source) if node is not None else None
        except RecursionError:
            section = None
        if section:
            sections.append(section)
        else:
            omissions.append(dict(kind='contract', path=target_rel, symbol=symbol, reason='explicit_context_required'))
    return sections, omissions


class ReviewContracts:
    @staticmethod
    def _section(rel, symbol, node, text):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            signature = copy.copy(node)
            signature.body, signature.decorator_list = [ast.Pass()], []
            rendered = ast.unparse(_redact(signature)).rsplit('\n', 1)[0]
            decorators = [ast.unparse(_redact(d)) for d in node.decorator_list]
            if len(rendered.encode()) + sum(len(d.encode()) for d in decorators) > 4096:
                return None
            return dict(path=rel, symbol=symbol, role='call_contract', rendering='ast_signature',
                        start_line=node.lineno, end_line=node.end_lineno, signature=rendered,
                        decorators=decorators)
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = [n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)]
            if any(re.search(r'KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL', name, re.I) for name in names):
                return None
            value = node.value
            if value is None or any(isinstance(n, (ast.Call, ast.Attribute, ast.Lambda, ast.Await)) for n in ast.walk(value)):
                return None
            lines = ast.unparse(_redact(node)).splitlines()
            if len('\n'.join(lines).encode()) <= 4096:
                return dict(path=rel, symbol=symbol, role='constant_declaration', rendering='redacted_ast',
                            start_line=node.lineno, end_line=node.end_lineno, lines=lines)
        return None

    @classmethod
    def collect(cls, root, rel, text, symbols, read_source):
        return cls.collect_many(root, [(rel, text, symbols)], read_source)

    @classmethod
    def collect_many(cls, root, sources, read_source, *, combined_diff=False, combined_snapshot=False):
        inputs = ((rel, (text, *_contract_inputs(text, symbols))) for rel, text, symbols in sources)
        plans, resolve_targets = {}, False
        if sources and NativeProbe.available():
            prepared = dict(inputs)
            plans, resolve_targets = _native_contract_plans(root, prepared)
            inputs = prepared.items()
        modules = _imported_nodes(plans, read_source, resolve_targets or combined_diff or combined_snapshot)
        sections, omissions = [], []
        for rel, (text, index, facts, declarations, candidates) in inputs:
            if '*' in index:
                omissions.append(dict(kind='contract', path=rel, reason='wildcard_import_requires_explicit_context'))
                continue
            if not candidates:
                continue
            if rel in plans:
                rows, gaps = _apply_native_contract_plan(cls._section, text, index, modules, *plans[rel])
            else:
                rows, gaps = cls._reference(root, rel, text, index, facts, declarations, candidates, read_source)
            sections.extend(rows)
            omissions.extend(gaps)
        return sections, omissions

    @classmethod
    def _reference(cls, root, rel, text, index, facts, declarations, candidates, read_source):
        sections, omissions, seen = [], [], set()
        index = _resolve_index(index, facts)
        scopes = (scope for name, scope in candidates if index[name] is not None)
        imports = _local_imports(declarations)
        for name, attribute in dict.fromkeys(_local_references(scopes)):
            if len(seen) >= 32:
                omissions.append(dict(kind='contract', path=rel, reason='contract_count_budget'))
                break
            target_rel, symbol, source = rel, name, text
            if name in imports and name in index:
                continue  # Rebound module names cannot be resolved statically here.
            if name in imports:
                module, imported, level = imports[name]
                if not imported and not attribute:
                    continue
                symbol = '.'.join(part for part in (imported, attribute) if part)
                candidates = _local_sources(root, rel, module, level)
                if len(candidates) != 1:
                    if candidates:
                        omissions.append(dict(kind='contract', path=rel, symbol=name, reason='ambiguous_local_import'))
                    continue  # Only unambiguous repository-local imports are auto-read.
                target_rel = candidates[0]
                try:
                    source = read_source(target_rel)
                except (OSError, ValueError):
                    omissions.append(dict(kind='contract', path=target_rel, symbol=symbol, reason='guarded_source_unavailable'))
                    continue
                _, target_index = _contract_index(source)
                node = _qualified_node(target_index, symbol)
            else:
                node = index.get(symbol)
                if not isinstance(node, (ast.Assign, ast.AnnAssign)):
                    continue
            identity = (target_rel, symbol)
            if identity in seen:
                continue
            seen.add(identity)
            try:
                section = cls._section(target_rel, symbol, node, source) if node is not None else None
            except RecursionError:
                section = None
            if section:
                sections.append(section)
            else:
                omissions.append(dict(kind='contract', path=target_rel, symbol=symbol, reason='explicit_context_required'))
        return sections, omissions
