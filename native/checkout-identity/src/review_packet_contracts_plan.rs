//! owner: local contract import resolution and reference budget planning for review packets.
//! allowed imports: std filesystem/path/collections and serde_json.
//! forbidden imports: source execution, Git operations, provider calls and filesystem writes.
//! callers/tests: agent_review_packet_contracts and contract resolution fixtures.
//! verification: unambiguous local imports, 32-contract cap and sensitive-name detection.
use serde_json::{json, Map, Value};
use std::{
    collections::{HashMap, HashSet},
    path::{Component, Path, PathBuf},
};

#[path = "review_scope_bindings.rs"]
mod review_scope_bindings;
use review_scope_bindings::ScopeBindings;

const MAX_CONTRACTS: usize = 32;
type Imports<'a> = HashMap<&'a str, (&'a str, &'a str, usize)>;
type TargetNodes<'a> = HashMap<(usize, &'a str), Option<usize>>;
const SENSITIVE_TOKENS: [&str; 5] = ["KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL"];

pub(super) struct ReviewPacketContractsPlan;

#[derive(Default)]
struct LocalBindings<'a> {
    index: HashSet<&'a str>,
    constants: HashSet<&'a str>,
    excluded_scopes: HashSet<usize>,
}

impl<'a> LocalBindings<'a> {
    fn resolve(payload: &'a Value) -> Option<Self> {
        let Some(facts) = payload.get("local_bindings") else {
            if payload.get("scope_names").is_some() || payload.get("scope_keys").is_some() {
                return None;
            }
            return Some(Self {
                index: Self::names(payload.get("local_index")?)?,
                constants: Self::names(payload.get("local_consts")?)?,
                ..Self::default()
            });
        };
        if payload.get("local_index").is_some() || payload.get("local_consts").is_some() {
            return None;
        }
        let (mut bindings, blocked) = Self::declarations(facts)?;
        let (owners, nested) = match (
            payload.get("scope_names"),
            payload.get("scope_keys"),
            facts.get("nested"),
        ) {
            (Some(names), None, None) => (names.as_array()?, None),
            (None, Some(keys), Some(rows)) => {
                if bindings.index.iter().any(|name| name.contains('.')) {
                    return None;
                }
                (keys.as_array()?, Some(Self::nested_collisions(rows)?))
            }
            _ => return None,
        };
        if owners.len() != payload.get("scopes")?.as_array()?.len() {
            return None;
        }
        let mut borrowed = HashSet::new();
        for (i, owner) in owners.iter().enumerate() {
            let excluded = if owner.is_string() || owner.is_array() {
                let name = Self::declaration_name(facts, owner, &mut borrowed)?;
                if !bindings.index.contains(name) {
                    return None;
                }
                blocked.contains(name)
            } else {
                let slot = usize::try_from(owner.as_u64()?).ok()?;
                *nested.as_ref()?.get(slot)?
            };
            if excluded {
                bindings.excluded_scopes.insert(i);
            }
        }
        Some(bindings)
    }

    fn nested_collisions(rows: &Value) -> Option<Vec<bool>> {
        // Local scope selection compares exact qualified names, unlike
        // imported contracts which require unique ancestors as well.
        let mut repeated = Vec::new();
        for row in rows.as_array()? {
            let slot = usize::try_from(row.as_u64()?).ok()?;
            if slot == repeated.len() {
                repeated.push(false);
            } else {
                *repeated.get_mut(slot)? = true;
            }
        }
        (!repeated.is_empty()).then_some(repeated)
    }

    // A one-element array borrows a literal declaration. The caller
    // still applies all ordinary store, duplicate and visibility checks.
    fn declaration_name(
        facts: &'a Value,
        entry: &'a Value,
        borrowed: &mut HashSet<usize>,
    ) -> Option<&'a str> {
        if let Some(name) = entry.as_str() {
            return Some(name);
        }
        let [slot] = entry.as_array()?.as_slice() else {
            return None;
        };
        let i = usize::try_from(slot.as_u64()?).ok()?;
        if !borrowed.insert(i) {
            return None;
        }
        facts.get("defined")?.get(i)?.as_str()
    }

    fn declarations(facts: &'a Value) -> Option<(Self, HashSet<&'a str>)> {
        let mut bindings = Self::default();
        let mut blocked = Self::names(facts.get("imports")?)?;
        let mut borrowed = HashSet::new();
        for group in ["defined", "assigned", "stored"] {
            for entry in facts.get(group)?.as_array()? {
                let name = if group == "stored" {
                    Self::declaration_name(facts, entry, &mut borrowed)?
                } else {
                    entry.as_str()?
                };
                // Conditional stores also block imported actions when there
                // was no direct declaration for the name.
                if !bindings.index.insert(name) || group == "stored" {
                    blocked.insert(name);
                }
                if group == "assigned" {
                    bindings.constants.insert(name);
                }
            }
        }
        bindings.constants.retain(|name| !blocked.contains(name));
        Some((bindings, blocked))
    }

    fn imported(target: &'a Value) -> Option<Vec<bool>> {
        let (bindings, blocked) = Self::declarations(target.get("bindings")?)?;
        let mut results = Vec::new();
        for symbol in target.get("symbols")?.as_array()? {
            let name = symbol.as_str()?;
            // A unique method cannot establish a contract if its enclosing
            // class is absent, rebound, or defined multiple times.
            let visible = |key: &str| bindings.index.contains(key) && !blocked.contains(key);
            results
                .push(visible(name) && name.match_indices('.').all(|(i, _)| visible(&name[..i])));
        }
        Some(results)
    }

    fn target_nodes(facts: &'a Value) -> Option<TargetNodes<'a>> {
        if facts.get("defined").is_some() {
            return None;
        }
        // Position zero is the module and, for a final result, a top-level
        // assignment. A duplicate at any level blocks its whole subtree.
        let (tree, sparse) = match (facts.get("tree"), facts.get("sparse_tree")) {
            (Some(rows), None) => (rows, false),
            (None, Some(rows)) => (rows, true),
            _ => return None,
        };
        let counted = facts.get("assigned")?.is_object();
        if counted && !sparse {
            return None;
        }
        let mut nodes = TargetNodes::new();
        let mut previous = 0;
        for (i, row) in tree.as_array()?.iter().enumerate() {
            let (slot, parent, name, count) = match (sparse, counted, row.as_array()?.as_slice()) {
                (true, true, [slot, parent, name, count]) => (
                    usize::try_from(slot.as_u64()?).ok()?,
                    parent,
                    name,
                    count.as_u64()?,
                ),
                (true, false, [slot, parent, name]) => {
                    (usize::try_from(slot.as_u64()?).ok()?, parent, name, 1)
                }
                (false, false, [parent, name]) => (i + 1, parent, name, 1),
                _ => return None,
            };
            let parent = usize::try_from(parent.as_u64()?).ok()?;
            // Counted rows can borrow a spelling from an earlier literal.
            // Never borrow its slot or parent, or follow a chain of aliases.
            let name = if counted && !name.is_string() {
                let first = usize::try_from(name.as_u64()?).ok()?;
                if first >= i {
                    return None;
                }
                tree.get(first)?.get(2)?.as_str()?
            } else {
                name.as_str()?
            };
            if count == 0
                || slot <= previous
                || parent >= slot
                || name.is_empty()
                || name.contains('.')
            {
                return None;
            }
            previous = slot;
            nodes
                .entry((parent, name))
                .and_modify(|p| *p = None)
                .or_insert((count == 1).then_some(slot));
        }
        for group in ["assigned", "stored", "imports"] {
            let mut record = |name: &'a str, count: u64| {
                nodes
                    .entry((0, name))
                    .and_modify(|p| *p = None)
                    .or_insert((group == "assigned" && count == 1).then_some(0));
            };
            if counted {
                for (name, count) in facts.get(group)?.as_object()? {
                    record(name, count.as_u64().filter(|n| *n > 0)?);
                }
            } else {
                for name in facts.get(group)?.as_array()? {
                    record(name.as_str()?, 1);
                }
            }
        }
        Some(nodes)
    }

    fn prefix_positions(target: &'a Value, nodes: TargetNodes<'a>) -> Option<Vec<Option<usize>>> {
        if target.as_object()?.len() != 3 || !target.pointer("/bindings/assigned")?.is_object() {
            return None;
        }
        // Prefix zero starts a lookup. A result of zero denotes an assignment,
        // which is a valid leaf but cannot serve as the root of another path.
        let mut resolved = vec![Some(0)];
        let mut names = HashSet::new();
        for row in target.get("prefixes")?.as_array()? {
            let [parent, token] = row.as_array()?.as_slice() else {
                return None;
            };
            let parent = usize::try_from(parent.as_u64()?).ok()?;
            let name = token.as_str()?;
            if !names.contains(name) && name != names.len().to_string() {
                return None;
            }
            names.insert(name);
            let base = *resolved.get(parent)?;
            let pos = base
                .filter(|&p| parent == 0 || p != 0)
                .and_then(|p| nodes.get(&(p, name)).copied().flatten());
            resolved.push(pos);
        }
        let ends = target.get("ends")?.as_array()?;
        if ends.is_empty() || nodes.keys().any(|(_, name)| !names.contains(name)) {
            return None;
        }
        ends.iter()
            .map(|end| {
                let slot = usize::try_from(end.as_u64().filter(|&v| v > 0)?).ok()?;
                resolved.get(slot).copied()
            })
            .collect()
    }

    fn positions(target: &'a Value) -> Option<Vec<Option<usize>>> {
        let nodes = Self::target_nodes(target.get("bindings")?)?;
        if target.get("prefixes").is_some() || target.get("ends").is_some() {
            return Self::prefix_positions(target, nodes);
        }
        let mut results = Vec::new();
        for symbol in target.get("symbols")?.as_array()? {
            let mut pos = Some(0);
            for (depth, part) in symbol.as_str()?.split('.').enumerate() {
                pos = pos
                    .filter(|&p| depth == 0 || p != 0)
                    .and_then(|p| nodes.get(&(p, part)).copied().flatten());
            }
            results.push(pos);
        }
        Some(results)
    }

    fn names(value: &'a Value) -> Option<HashSet<&'a str>> {
        value.as_array()?.iter().map(Value::as_str).collect()
    }
}

impl ReviewPacketContractsPlan {
    pub(super) fn plan(payload: &Value) -> Option<Value> {
        if let Some(batch) = payload.get("batch") {
            let rows = batch.as_array()?;
            if payload.as_object()?.len() != 1 || rows.is_empty() {
                return None;
            }
            let plans = rows.iter().map(Self::source).collect::<Option<Vec<_>>>()?;
            return Some(json!({"plans":plans}));
        }
        if let Some(targets) = payload.get("targets") {
            let rows = targets.as_array()?;
            if payload.as_object()?.len() != 1 || rows.is_empty() {
                return None;
            }
            if rows.iter().any(|row| {
                row.pointer("/bindings/tree").is_some()
                    || row.pointer("/bindings/sparse_tree").is_some()
            }) {
                let positions = rows
                    .iter()
                    .map(LocalBindings::positions)
                    .collect::<Option<Vec<_>>>()?;
                return Some(json!({"positions":positions}));
            }
            let resolved = rows
                .iter()
                .map(LocalBindings::imported)
                .collect::<Option<Vec<_>>>()?;
            return Some(json!({"resolved":resolved}));
        }
        Self::source(payload)
    }

    fn source(payload: &Value) -> Option<Value> {
        let root = Path::new(payload.get("root")?.as_str()?);
        if !root.is_absolute() {
            return None;
        }
        let rel = payload.get("rel")?.as_str()?;
        let imports = Self::imports(payload)?;
        let local = LocalBindings::resolve(payload)?;
        let references = Self::references(payload, &local.excluded_scopes)?;

        let mut actions = Vec::new();
        let mut omissions = Vec::new();
        let mut seen_ids: HashSet<(String, String)> = HashSet::new();

        for (name, attribute) in references {
            if seen_ids.len() >= MAX_CONTRACTS {
                omissions.push(json!({
                    "kind": "contract", "path": rel, "reason": "contract_count_budget",
                }));
                break;
            }
            if let Some(&(module, imported, level)) = imports.get(name) {
                if local.index.contains(name) {
                    continue;
                }
                if imported.is_empty() && attribute.is_empty() {
                    continue;
                }
                let symbol = if imported.is_empty() {
                    attribute.to_owned()
                } else if attribute.is_empty() {
                    imported.to_owned()
                } else {
                    format!("{imported}.{attribute}")
                };
                let candidates = Self::local_sources(root, rel, module, level);
                if candidates.len() != 1 {
                    if !candidates.is_empty() {
                        omissions.push(json!({
                            "kind": "contract", "path": rel, "symbol": name,
                            "reason": "ambiguous_local_import",
                        }));
                    }
                    continue;
                }
                let target_rel = candidates.into_iter().next()?;
                if !seen_ids.insert((target_rel.clone(), symbol.clone())) {
                    continue;
                }
                actions.push(json!({"kind": "imported", "path": target_rel, "symbol": symbol}));
            } else {
                if !local.constants.contains(name) {
                    continue;
                }
                if !seen_ids.insert((rel.to_owned(), name.to_owned())) {
                    continue;
                }
                actions.push(json!({"kind": "local", "path": rel, "symbol": name}));
            }
        }
        let mut sensitive = Map::new();
        for name in local.constants {
            sensitive.insert(name.to_owned(), json!(Self::is_sensitive(name)));
        }
        Some(json!({"actions": actions, "omissions": omissions, "sensitive": sensitive}))
    }

    fn import_name<'a>(
        row: &'a Value,
        slots: Option<&'a [Value]>,
    ) -> Option<(&'a str, Option<&'a str>)> {
        let (name, alias) = if let Some(names) = slots {
            let lookup = |key: &Value| {
                names
                    .get(usize::try_from(key.as_u64()?).ok()?)?
                    .as_str()
                    .filter(|s| !s.is_empty() && !s.contains('.') && *s != "*")
            };
            if let Some(pair) = row.as_array() {
                let [source, index] = pair.as_slice() else {
                    return None;
                };
                (source.as_str()?, Some(lookup(index)?))
            } else {
                (lookup(row)?, None)
            }
        } else {
            let [name, alias] = row.as_array()?.as_slice() else {
                return None;
            };
            let alias = match alias {
                Value::Null => None,
                value => Some(value.as_str().filter(|s| !s.is_empty())?),
            };
            (name.as_str()?, alias)
        };
        (!name.is_empty() && name != "*").then_some((name, alias))
    }

    fn imports(payload: &Value) -> Option<Imports<'_>> {
        let mut bindings = HashMap::new();
        let (rows, slots) = match (
            payload.get("imports"),
            payload.get("import_declarations"),
            payload.get("import_slots"),
        ) {
            (Some(legacy), None, None) => {
                for (name, row) in legacy.as_object()? {
                    let [module, imported, level] = row.as_array()?.as_slice() else {
                        return None;
                    };
                    let level = usize::try_from(level.as_u64()?).ok()?;
                    bindings.insert(name.as_str(), (module.as_str()?, imported.as_str()?, level));
                }
                return Some(bindings);
            }
            (None, Some(rows), None) => (rows.as_array()?, None),
            (None, None, Some(rows)) => (
                rows.as_array()?,
                Some(
                    payload
                        .pointer("/local_bindings/imports")?
                        .as_array()?
                        .as_slice(),
                ),
            ),
            _ => return None,
        };
        for declaration in rows {
            let [module, level, names] = declaration.as_array()?.as_slice() else {
                return None;
            };
            let level = usize::try_from(level.as_u64()?).ok()?;
            let module = match module {
                Value::Null if level == 0 => None,
                value => Some(value.as_str().filter(|s| !s.is_empty())?),
            };
            for pair in names.as_array()? {
                let (name, alias) = Self::import_name(pair, slots)?;
                if alias.is_none() && module.is_none() && name.contains('.') {
                    return None;
                }
                let binding = alias.unwrap_or(name);
                let (source, symbol) = module.map_or((name, ""), |source| (source, name));
                // A later supported import replaces an earlier alias before
                // scope shadowing, local collisions and the contract budget.
                bindings.insert(binding, (source, symbol, level));
            }
        }
        Some(bindings)
    }

    fn references<'a>(
        payload: &'a Value,
        excluded: &HashSet<usize>,
    ) -> Option<Vec<(&'a str, &'a str)>> {
        let mut seen = HashSet::new();
        let mut references = Vec::new();
        let words = match payload.get("scope_words") {
            Some(table) if payload.get("scopes").is_some() => Some(
                table
                    .as_array()?
                    .iter()
                    .map(Value::as_str)
                    .collect::<Option<Vec<_>>>()?,
            ),
            Some(_) => return None,
            None => None,
        };
        let decode = |row: &'a Value| {
            let [name, attr] = row.as_array()?.as_slice() else {
                return None;
            };
            Some((
                Self::word(name, words.as_deref())?,
                Self::word(attr, words.as_deref())?,
            ))
        };
        let pairs = match payload.get("scope_pairs") {
            Some(table) if payload.get("scopes").is_some() => Some(
                table
                    .as_array()?
                    .iter()
                    .map(&decode)
                    .collect::<Option<Vec<_>>>()?,
            ),
            Some(_) => return None,
            None => None,
        };
        let sequences = payload.get("scope_sequences");
        let slots = ScopeBindings::word_index(payload.get("scopes"), words.as_deref())?;
        let scopes = match (payload.get("scopes"), payload.get("references")) {
            (Some(scopes), None) => scopes
                .as_array()?
                .iter()
                .map(|scope| {
                    let bindings = ScopeBindings::parse(scope, words.as_deref(), &slots)?;
                    let loads = match (
                        sequences,
                        scope.get("loads"),
                        scope.get("sequence"),
                        scope.get("fragments"),
                    ) {
                        (None, Some(rows), None, None) => rows,
                        (Some(_), None, Some(index), None) if index.is_u64() => index,
                        (Some(_), None, None, Some(parts)) if !parts.as_array()?.is_empty() => {
                            parts
                        }
                        _ => return None,
                    };
                    Some((bindings, loads))
                })
                .collect::<Option<Vec<_>>>()?,
            // Legacy clients already removed shadowed loads.
            (None, Some(rows)) if sequences.is_none() => {
                vec![(ScopeBindings::Names(HashSet::new()), rows)]
            }
            _ => return None,
        };
        if let Some(table) = sequences {
            return Self::sequence_references(
                table.as_array()?,
                pairs.as_deref()?,
                scopes,
                excluded,
            );
        }
        for (i, (bindings, loads)) in scopes.into_iter().enumerate() {
            for row in loads.as_array()? {
                let pair = match &pairs {
                    Some(table) => *table.get(usize::try_from(row.as_u64()?).ok()?)?,
                    None => decode(row)?,
                };
                // A shadowed use cannot consume a later definition's first visible reference.
                if !excluded.contains(&i) && !bindings.contains(pair.0) && seen.insert(pair) {
                    references.push(pair);
                }
            }
        }
        Some(references)
    }

    fn sequence_references<'a>(
        sequences: &[Value],
        pairs: &[(&'a str, &'a str)],
        scopes: Vec<(ScopeBindings<'a, '_>, &Value)>,
        excluded: &HashSet<usize>,
    ) -> Option<Vec<(&'a str, &'a str)>> {
        // Reserve output positions in scope and fragment order, independent
        // of table order. Each occurrence borrows the owner's full bindings.
        let mut ordered = Vec::new();
        let mut users: Vec<Vec<_>> = (0..sequences.len()).map(|_| Vec::new()).collect();
        for (i, (bindings, index)) in scopes.iter().enumerate() {
            let parts = match index.as_array() {
                Some(parts) => parts.as_slice(),
                None => std::slice::from_ref(*index),
            };
            let mut used = HashSet::new();
            for part in parts {
                let slot = usize::try_from(part.as_u64()?).ok()?;
                let group = users.get_mut(slot)?;
                // Repeated fragments see the same bindings in this scope.
                if !excluded.contains(&i) && (parts.len() == 1 || used.insert(slot)) {
                    group.push((ordered.len(), bindings));
                    ordered.push(Vec::new());
                }
            }
        }
        // Scan each sequence once. All attributes of a name first become
        // visible in the same scope, even when earlier owners shadow it.
        for (sequence, group) in sequences.iter().zip(users) {
            let mut first = HashMap::new();
            for index in sequence.as_array()? {
                let pair = *pairs.get(usize::try_from(index.as_u64()?).ok()?)?;
                let owner = first.entry(pair.0).or_insert_with(|| {
                    group
                        .iter()
                        .find_map(|(i, bindings)| (!bindings.contains(pair.0)).then_some(*i))
                });
                if let Some(i) = *owner {
                    ordered[i].push(pair);
                }
            }
        }
        let mut seen = HashSet::new();
        Some(
            ordered
                .into_iter()
                .flatten()
                .filter(|pair| seen.insert(*pair))
                .collect(),
        )
    }

    fn word<'a>(value: &'a Value, words: Option<&[&'a str]>) -> Option<&'a str> {
        match words {
            Some(table) => table.get(usize::try_from(value.as_u64()?).ok()?).copied(),
            None => value.as_str(),
        }
    }

    fn local_sources(root: &Path, rel: &str, module: &str, level: usize) -> Vec<String> {
        let mut base = Path::new(rel)
            .parent()
            .unwrap_or_else(|| Path::new(""))
            .to_path_buf();
        let bases = if level > 0 {
            let parts_len = base.components().count();
            if level - 1 > parts_len {
                return Vec::new();
            }
            for _ in 0..(level - 1) {
                base = base.parent().unwrap_or_else(|| Path::new("")).to_path_buf();
            }
            vec![base]
        } else {
            vec![base, PathBuf::new()]
        };
        let mut paths = Vec::new();
        for parent in bases {
            let mut target = parent;
            for seg in module.split('.') {
                target.push(seg);
            }
            let py_file = Self::with_py_suffix(&target);
            let init_file = target.join("__init__.py");
            for candidate in [py_file, init_file] {
                if !candidate.is_absolute()
                    && !candidate
                        .components()
                        .any(|c| matches!(c, Component::ParentDir))
                    && root.join(&candidate).is_file()
                {
                    if let Some(posix) = candidate.to_str() {
                        let norm = posix.trim_start_matches("./").to_owned();
                        if !paths.contains(&norm) {
                            paths.push(norm);
                        }
                    }
                }
            }
        }
        paths
    }

    fn with_py_suffix(path: &Path) -> PathBuf {
        let mut os = path.as_os_str().to_os_string();
        os.push(".py");
        PathBuf::from(os)
    }

    fn is_sensitive(name: &str) -> bool {
        let upper = name.to_ascii_uppercase();
        SENSITIVE_TOKENS.iter().any(|tok| upper.contains(tok))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn conditional_stores_block_referenced_owners_without_aliasing_nested_slots() {
        let mut input = json!({
            "root":"/","rel":"app.py","imports":{},
            "local_bindings":{"defined":["conditional","use","dup","dup"],"nested":[0],
                "assigned":["A","B","C"],"stored":[[0]],"imports":[]},
            "scope_keys":[[0],[1],[2],0],
            "scopes":[
                {"bindings":[], "loads":[["A",""]]},
                {"bindings":[], "loads":[["B",""]]},
                {"bindings":[], "loads":[["A",""]]},
                {"bindings":[], "loads":[["C",""]]}
            ]
        });
        let plan = ReviewPacketContractsPlan::plan(&input).unwrap();
        assert_eq!(
            plan["actions"],
            json!([
                {"kind":"local","path":"app.py","symbol":"B"},
                {"kind":"local","path":"app.py","symbol":"C"}
            ])
        );
        for bad in [
            json!([false]),
            json!([-1]),
            json!([4]),
            json!([]),
            json!([1, 2]),
            json!([1]),
        ] {
            input["scope_keys"][0] = bad;
            assert!(ReviewPacketContractsPlan::plan(&input).is_none());
        }
        input["scope_keys"][0] = json!([0]);
        for bad in [json!([0]), json!([[4]]), json!([[0], [0]]), json!([[[0]]])] {
            input["local_bindings"]["stored"] = bad;
            assert!(ReviewPacketContractsPlan::plan(&input).is_none());
        }
    }

    #[test]
    fn nested_owners_preserve_exact_collisions_and_first_visible_loads() {
        let mut input = json!({
            "root":"/","rel":"app.py","imports":{},
            "local_bindings":{"defined":["Box","Box","top"],"nested":[0,0,1,2],
                "assigned":["A","B","C"],"stored":[],"imports":["top"]},
            "scope_keys":[0,1,"top",2],
            "scopes":[
                {"bindings":[], "loads":[["A",""],["C",""]]},
                {"bindings":[], "loads":[["B",""]]},
                {"bindings":[], "loads":[["A",""]]},
                {"bindings":[], "loads":[["C",""]]}
            ]
        });
        let plan = ReviewPacketContractsPlan::plan(&input).unwrap();
        assert_eq!(
            plan["actions"],
            json!([
                {"kind":"local","path":"app.py","symbol":"B"},
                {"kind":"local","path":"app.py","symbol":"C"}
            ])
        );
        for bad in [json!([0, 2]), json!([0, false]), json!([-1]), json!([])] {
            let mut invalid = input.clone();
            invalid["local_bindings"]["nested"] = bad;
            assert!(ReviewPacketContractsPlan::plan(&invalid).is_none());
        }
        for bad in [json!(3), json!(true), json!("Box.run")] {
            input["scope_keys"][0] = bad;
            assert!(ReviewPacketContractsPlan::plan(&input).is_none());
        }
        input["scope_keys"][0] = json!(0);
        input["scope_names"] = json!(["Box", "Box", "top", "top"]);
        assert!(ReviewPacketContractsPlan::plan(&input).is_none());
    }

    #[test]
    fn indexed_import_tree_requires_unique_ancestors_and_backward_edges() {
        let mut target = json!({"bindings":{
            "tree":[[0,"Box"],[0,"Box"],[1,"run"],[0,"한"],[4,"Inner"],[5,"run"],
                    [4,"dupe"],[4,"dupe"],[0,"run"],[0,"other"],[10,"run"]],
            "assigned":["A","A","B","C","D","other"], "stored":["B"], "imports":["D"]
        }, "symbols":["A","B","C","D","Box.run","한.Inner.run","한.dupe","run","C.run","other.run","한"]});
        assert_eq!(
            ReviewPacketContractsPlan::plan(&json!({"targets":[target]})),
            Some(json!({"positions":[[null,null,0,null,null,6,null,9,null,null,4]]}))
        );
        for bad in [
            json!([6, "x"]),
            json!([true, "x"]),
            json!([5, "x.y"]),
            json!([0]),
        ] {
            target["bindings"]["tree"][5] = bad;
            assert!(ReviewPacketContractsPlan::plan(&json!({"targets":[target]})).is_none());
        }
    }

    #[test]
    fn sparse_targets_keep_gaps_and_reject_reused_or_forward_slots() {
        let mut target = json!({"bindings":{
            "sparse_tree":[[202,0,"Box"],[203,201,"run"],[204,202,"run"],
                           [206,0,"D"],[207,0,"D"],[208,206,"run"]],
            "assigned":["A","B","C"], "stored":["B"], "imports":["C"]
        }, "symbols":["Box.run","Box","run","D.run","A","B","C"]});
        assert_eq!(
            ReviewPacketContractsPlan::plan(&json!({"targets":[target]})),
            Some(json!({"positions":[[204,202,null,null,0,null,null]]}))
        );
        for bad in [
            json!([203, 202, "run"]),
            json!([204, 204, "run"]),
            json!([0, 0, "run"]),
            json!([false, 202, "run"]),
            json!([202, "run"]),
        ] {
            let mut broken = target.clone();
            broken["bindings"]["sparse_tree"][2] = bad;
            assert!(LocalBindings::positions(&broken).is_none());
        }
        target["bindings"]["tree"] = json!([]);
        assert!(LocalBindings::positions(&target).is_none());
    }

    #[test]
    fn counted_bindings_block_ambiguous_ancestors_without_expanding_occurrences() {
        let target = json!({"bindings":{
            "sparse_tree":[[1,0,"Box",2],[5,0,"Ok",1],[6,1,"run",1],[7,3,"run",1],
                           [8,5,"run",1],[9,5,"dupe",2],[12,0,"C",1]],
            "assigned":{"A":1,"B":2,"C":1,"D":1,"E":1}, "stored":{"D":5}, "imports":{"E":1}
        }, "symbols":["Box.run","Ok.run","Ok.dupe","A","B","C","D","E"]});
        assert_eq!(
            ReviewPacketContractsPlan::plan(&json!({"targets":[target]})),
            Some(json!({"positions":[[null,8,null,0,null,null,null,null]]}))
        );
        for bad in [json!(0), json!(-1), json!(false), json!(1.5)] {
            let mut broken = target.clone();
            broken["bindings"]["sparse_tree"][0][3] = bad.clone();
            assert!(LocalBindings::positions(&broken).is_none());
            let mut broken = target.clone();
            broken["bindings"]["assigned"]["A"] = bad;
            assert!(LocalBindings::positions(&broken).is_none());
        }
        let mut mixed = target;
        mixed["bindings"]["stored"] = json!([]);
        assert!(LocalBindings::positions(&mixed).is_none());
    }

    #[test]
    fn repeated_method_references_borrow_only_an_earlier_literal_spelling() {
        let target = json!({"bindings":{
            "sparse_tree":[[10,0,"A",1],[11,0,"B",1],[12,8,"run",1],[13,10,2,1],[14,11,2,2]],
            "assigned":{}, "stored":{}, "imports":{}
        }, "symbols":["A.run","B.run","run","A","B"]});
        assert_eq!(
            ReviewPacketContractsPlan::plan(&json!({"targets":[target]})),
            Some(json!({"positions":[[13,null,null,10,11]]}))
        );
        for bad in [json!(3), json!(4), json!(5), json!(false), json!(-1)] {
            let mut broken = target.clone();
            broken["bindings"]["sparse_tree"][4][2] = bad;
            assert!(LocalBindings::positions(&broken).is_none());
        }
        let mut forward = target;
        forward["bindings"]["sparse_tree"][0][2] = json!(1);
        assert!(LocalBindings::positions(&forward).is_none());
    }

    #[test]
    fn shared_prefixes_distinguish_module_roots_from_assignments_and_missing_ancestors() {
        let target = json!({"bindings":{
            "sparse_tree":[[1,0,"0",1],[2,0,"1",2],[3,1,"2",1],[4,2,"2",1],[5,0,"2",1]],
            "assigned":{"3":1}, "stored":{}, "imports":{}},
            "prefixes":[[0,"0"],[0,"1"],[1,"2"],[2,"2"],[0,"3"],[5,"2"],[0,"2"]],
            "ends":[3,4,1,5,6,7,3]});
        assert_eq!(
            ReviewPacketContractsPlan::plan(&json!({"targets":[target]})),
            Some(json!({"positions":[[3,null,1,0,null,5,3]]}))
        );
        for bad in [
            json!([3, "2"]),
            json!([1, "4"]),
            json!([false, "2"]),
            json!([1, 2]),
        ] {
            let mut broken = target.clone();
            broken["prefixes"][2] = bad;
            assert!(LocalBindings::positions(&broken).is_none());
        }
        for bad in [json!(0), json!(8), json!(true), json!(-1)] {
            let mut broken = target.clone();
            broken["ends"][0] = bad;
            assert!(LocalBindings::positions(&broken).is_none());
        }
        let mut mixed = target;
        mixed["symbols"] = json!(["ambiguous"]);
        assert!(LocalBindings::positions(&mixed).is_none());
    }

    #[test]
    fn source_batches_have_independent_budgets_and_target_prefixes() {
        let names: Vec<_> = (0..33).map(|i| format!("C{i}")).collect();
        let refs: Vec<_> = names.iter().map(|s| json!([s, ""])).collect();
        let source = json!({"root":"/","rel":"a.py","imports":{},
            "local_index":names,"local_consts":names,"references":refs});
        let single = ReviewPacketContractsPlan::plan(&source).unwrap();
        let batch = json!({"batch":[source,source]});
        assert_eq!(
            ReviewPacketContractsPlan::plan(&batch),
            Some(json!({"plans":[single,single]}))
        );
        let mut target = json!({"bindings":{
            "defined":["Box","Box","Box.run","한","한.Inner","한.Inner.run","absent.run"],
            "assigned":["A","A","B","C","D"], "stored":["B"], "imports":["D"]
        }, "symbols":["A","B","C","D","Box.run","한.Inner.run","absent.run"]});
        assert_eq!(
            ReviewPacketContractsPlan::plan(&json!({"targets":[target]})),
            Some(json!({"resolved":[[false,false,true,false,false,true,false]]}))
        );
        target["symbols"][1] = json!(false);
        for bad in [
            json!({"targets":[target]}),
            json!({"batch":[source,{}]}),
            json!({"batch":[source],"targets":[]}),
            json!({"batch":[batch]}),
        ] {
            assert!(ReviewPacketContractsPlan::plan(&bad).is_none());
        }
    }

    #[test]
    fn collision_filter_precedes_visible_use_order_and_import_lookup() {
        let mut payload = json!({
            "root":"/", "rel":"app.py", "imports":{},
            "local_bindings":{
                "defined":["dup","dup","Box.run","clash"],
                "assigned":["A","A","B","C","D","E","clash"],
                "stored":["B","only_store"], "imports":["C"]
            },
            "scope_names":["dup","Box.run"],
            "scopes":[
                {"bindings":[], "loads":[["E",""]]},
                {"bindings":[], "loads":[["A",""],["B",""],["C",""],["clash",""],["D",""],["E",""]]}
            ]
        });
        let actual = ReviewPacketContractsPlan::plan(&payload).unwrap();
        assert_eq!(
            actual["actions"],
            json!([
                {"kind":"local","path":"app.py","symbol":"D"},
                {"kind":"local","path":"app.py","symbol":"E"}
            ])
        );
        assert_eq!(actual["sensitive"], json!({"D":false,"E":false}));
        assert!(LocalBindings::resolve(&payload)
            .unwrap()
            .index
            .contains("only_store"));
        for bad in [
            json!(["dup"]),
            json!(["dup", false]),
            json!(["dup", "missing"]),
        ] {
            payload["scope_names"] = bad;
            assert!(ReviewPacketContractsPlan::plan(&payload).is_none());
        }
        payload["scope_names"] = json!(["dup", "Box.run"]);
        payload["local_index"] = json!([]);
        assert!(ReviewPacketContractsPlan::plan(&payload).is_none());
    }

    #[test]
    fn later_imports_bind_before_reference_resolution_and_preserve_relative_levels() {
        let mut payload = json!({"import_declarations":[
            [null,0,[["old","call"],["pkg.core","core"],["tools",null]]],
            ["new",2,[["fetch","call"],["LIMIT",null],["other","core"]]],
            [null,0,[["pkg.final","core"]]]
        ]});
        let legacy = json!({"imports":{
            "call":["new","fetch",2], "LIMIT":["new","LIMIT",2],
            "core":["pkg.final","",0], "tools":["tools","",0]
        }});
        assert_eq!(
            ReviewPacketContractsPlan::imports(&payload).unwrap(),
            ReviewPacketContractsPlan::imports(&legacy).unwrap()
        );
        payload["imports"] = json!({});
        assert!(ReviewPacketContractsPlan::imports(&payload).is_none());
        for row in [
            json!([null, 1, [["x", null]]]),
            json!(["m", false, [["x", null]]]),
            json!([null, 0, [["pkg.core", null]]]),
            json!(["m", 0, [["*", null]]]),
            json!(["m", 0, [["x", false]]]),
            json!(["m", 0, [["x"]]]),
        ] {
            let bad = json!({"import_declarations":[row]});
            assert!(ReviewPacketContractsPlan::imports(&bad).is_none());
        }
    }

    #[test]
    fn import_slots_use_only_declared_bindings_and_preserve_overwrites() {
        let request = json!({
            "local_bindings":{"imports":["call","core","hidden","tools"]},
            "import_slots":[[null,0,[0,3,["pkg.core",1]]],["new",2,[["fetch",0]]]]
        });
        let expected = json!({"imports":{
            "call":["new","fetch",2],"core":["pkg.core","",0],"tools":["tools","",0]
        }});
        assert_eq!(
            ReviewPacketContractsPlan::imports(&request).unwrap(),
            ReviewPacketContractsPlan::imports(&expected).unwrap()
        );
        for bad in [
            json!(4),
            json!(-1),
            json!(false),
            json!(["x", null]),
            json!(["*", 1]),
            json!(["x", 4]),
        ] {
            let mut broken = request.clone();
            broken["import_slots"][0][2][0] = bad;
            assert!(ReviewPacketContractsPlan::imports(&broken).is_none());
        }
        let mut mixed = request;
        mixed["import_declarations"] = json!([]);
        assert!(ReviewPacketContractsPlan::imports(&mixed).is_none());
    }

    #[test]
    fn bindings_are_local_but_visible_pairs_are_deduplicated_across_definitions() {
        let request = json!({"scopes": [
            {"bindings":["api"], "loads":[["api","fetch"], ["LIMIT",""]]},
            {"bindings":["LIMIT"], "loads":[["api","fetch"], ["api","send"], ["LIMIT",""]]},
            {"bindings":[], "loads":[["api","fetch"], ["LIMIT",""]]}
        ]});
        let expected = vec![("LIMIT", ""), ("api", "fetch"), ("api", "send")];
        assert_eq!(
            ReviewPacketContractsPlan::references(&request, &HashSet::new()).unwrap(),
            expected
        );
        let legacy =
            json!({"references": [["LIMIT",""], ["api","fetch"], ["api","send"], ["LIMIT",""]]});
        assert_eq!(
            ReviewPacketContractsPlan::references(&legacy, &HashSet::new()).unwrap(),
            expected
        );
        for invalid in [
            json!({"scopes":[], "references":[]}),
            json!({"scopes":[{"bindings":[false], "loads":[]}]}),
            json!({"scopes":[{"bindings":[], "loads":[["api"]]}]}),
        ] {
            assert!(ReviewPacketContractsPlan::references(&invalid, &HashSet::new()).is_none());
        }
    }

    #[test]
    fn pair_tables_preserve_order_after_shadowing_and_validate_every_load() {
        let mut request = json!({
            "scope_pairs":[["api","f"],["X",""],["api",""]],
            "scopes":[
                {"bindings":["api"],"loads":[0,1,0,2]},
                {"bindings":[],"loads":[2,0,1,0]}
            ]
        });
        let expected = vec![("X", ""), ("api", ""), ("api", "f")];
        assert_eq!(
            ReviewPacketContractsPlan::references(&request, &HashSet::new()).unwrap(),
            expected
        );
        request["scope_words"] = json!(["api", "X", "f", ""]);
        request["scope_pairs"] = json!([[0, 2], [1, 3], [0, 3]]);
        request["scopes"][0]["bindings"] = json!([0]);
        assert_eq!(
            ReviewPacketContractsPlan::references(&request, &HashSet::new()).unwrap(),
            expected
        );
        for bad in [json!(3), json!(false), json!(-1), json!([0, 2])] {
            request["scopes"][0]["loads"][0] = bad;
            assert!(ReviewPacketContractsPlan::references(&request, &HashSet::from([0])).is_none());
        }
        request["scopes"][0]["loads"][0] = json!(0);
        request["scope_pairs"]
            .as_array_mut()
            .unwrap()
            .push(json!([0, 4]));
        assert!(ReviewPacketContractsPlan::references(&request, &HashSet::new()).is_none());
    }

    #[test]
    fn counted_bindings_preserve_visibility_and_validate_excluded_scopes() {
        let references = ReviewPacketContractsPlan::references;
        let mut input = json!({
            "scope_words":["X","Y","Z",""],
            "scope_pairs":[[0,3],[1,3],[2,3]],
            "scope_sequences":[[0,1,2]],
            "scopes":[{"binding_counts":[[0,1],[2,51000]],"sequence":0},
                      {"binding_counts":[[2,51000]],"sequence":0}]
        });
        assert_eq!(
            references(&input, &HashSet::new()).unwrap(),
            [("Y", ""), ("X", "")]
        );
        let excluded = HashSet::from([0]);
        assert_eq!(
            references(&input, &excluded).unwrap(),
            [("X", ""), ("Y", "")]
        );
        for bad in [
            json!([]),
            json!([[0, 0]]),
            json!([[1, false]]),
            json!([[1, -1]]),
            json!([[4, 2]]),
            json!([[3, 3]]),
            json!([[0, 1], [0, 2]]),
            json!([[0]]),
            json!([["X", 2]]),
        ] {
            let mut broken = input.clone();
            broken["scopes"][0]["binding_counts"] = bad;
            assert!(references(&broken, &excluded).is_none());
        }
        input["scopes"][0]["bindings"] = json!([]);
        assert!(references(&input, &excluded).is_none());
        let raw = json!({"scopes":[
            {"binding_counts":[["X",5]],"loads":[["X",""],["Y",""]]},
            {"bindings":[],"loads":[["X",""]]}
        ]});
        assert_eq!(
            references(&raw, &HashSet::new()).unwrap(),
            [("Y", ""), ("X", "")]
        );
    }

    #[test]
    fn shared_walks_follow_scope_order_and_validate_excluded_sequences() {
        let request = json!({
            "scope_pairs":[["api","get"],["B",""],["api","put"],["C",""]],
            "scope_sequences":[[0,1,2,0],[3,2]],
            "scopes":[
                {"bindings":["api"],"sequence":0},{"bindings":[],"sequence":1},
                {"bindings":[],"sequence":0}
            ]
        });
        assert_eq!(
            ReviewPacketContractsPlan::references(&request, &HashSet::new()).unwrap(),
            vec![("B", ""), ("C", ""), ("api", "put"), ("api", "get")]
        );
        let excluded = HashSet::from([1]);
        assert_eq!(
            ReviewPacketContractsPlan::references(&request, &excluded).unwrap(),
            vec![("B", ""), ("api", "get"), ("api", "put")]
        );
        for bad in [json!(4), json!(false), json!(-1), json!([0])] {
            let mut broken = request.clone();
            broken["scope_sequences"][1][0] = bad.clone();
            assert!(ReviewPacketContractsPlan::references(&broken, &excluded).is_none());
            let mut broken = request.clone();
            broken["scopes"][1]["sequence"] = bad;
            assert!(ReviewPacketContractsPlan::references(&broken, &excluded).is_none());
        }
        let mut mixed = request;
        mixed["scopes"][1]["loads"] = json!([]);
        assert!(ReviewPacketContractsPlan::references(&mixed, &excluded).is_none());
    }

    #[test]
    fn fragmented_loads_apply_scope_bindings_before_first_visible_use() {
        let request = json!({
            "scope_pairs":[["X",""],["Y",""],["A",""],["B",""]],
            "scope_sequences":[[0,1,0],[3],[2,3]],
            "scopes":[{"bindings":["X"],"fragments":[2,0,0]},
                      {"bindings":[],"fragments":[1,0]},
                      {"bindings":[],"sequence":0}]
        });
        let references = ReviewPacketContractsPlan::references;
        assert_eq!(
            references(&request, &HashSet::new()).unwrap(),
            vec![("A", ""), ("B", ""), ("Y", ""), ("X", "")]
        );
        let excluded = HashSet::from([0]);
        assert_eq!(
            references(&request, &excluded).unwrap(),
            vec![("B", ""), ("X", ""), ("Y", "")]
        );
        for bad in [
            json!([]),
            json!([0, 3]),
            json!([false]),
            json!(0),
            json!([-1]),
        ] {
            let mut broken = request.clone();
            broken["scopes"][0]["fragments"] = bad;
            assert!(references(&broken, &excluded).is_none());
        }
        let mut mixed = request;
        mixed["scopes"][0]["sequence"] = json!(0);
        assert!(references(&mixed, &excluded).is_none());
    }

    #[test]
    fn indexed_loads_keep_first_visible_pair_and_validate_even_hidden_attributes() {
        let mut request = json!({
            "scope_words": ["api", "fetch", "상한", "", "send"],
            "scopes": [
                {"bindings": [0], "loads": [[0,1],[2,3],[2,3]]},
                {"bindings": [2], "loads": [[0,1],[0,4],[2,3],[0,1]]}
            ]
        });
        assert_eq!(
            ReviewPacketContractsPlan::references(&request, &HashSet::new()).unwrap(),
            vec![("상한", ""), ("api", "fetch"), ("api", "send")]
        );
        for bad in [json!(5), json!(-1), json!(false), json!("1")] {
            request["scopes"][0]["loads"][0][1] = bad;
            assert!(ReviewPacketContractsPlan::references(&request, &HashSet::new()).is_none());
        }
        request["scopes"][0]["loads"][0][1] = json!(1);
        request["scopes"][1]["bindings"] = json!([7]);
        assert!(ReviewPacketContractsPlan::references(&request, &HashSet::new()).is_none());
        assert!(ReviewPacketContractsPlan::references(
            &json!({"references": [], "scope_words": []}),
            &HashSet::new()
        )
        .is_none());
    }

    #[test]
    fn shadowed_references_do_not_consume_the_contract_budget() {
        let names: Vec<_> = (0..34).map(|i| format!("C{i}")).collect();
        let loads: Vec<_> = names.iter().map(|name| json!([name, ""])).collect();
        let mut payload = json!({
            "root": "/", "rel": "app.py", "imports": {},
            "local_index": names, "local_consts": names,
            "scopes": [{"bindings":["C0","C1"], "loads":loads}]
        });
        let result = ReviewPacketContractsPlan::plan(&payload).unwrap();
        assert_eq!(result["actions"].as_array().unwrap().len(), 32);
        assert_eq!(result["actions"][0]["symbol"], "C2");
        assert_eq!(result["omissions"], json!([]));
        payload["scopes"][0]["bindings"] = json!(["C0"]);
        let overflow = ReviewPacketContractsPlan::plan(&payload).unwrap();
        assert_eq!(overflow["omissions"][0]["reason"], "contract_count_budget");
    }

    #[test]
    fn detects_sensitive_names_and_caps_contract_budget() {
        assert!(ReviewPacketContractsPlan::is_sensitive("api_token"));
        assert!(ReviewPacketContractsPlan::is_sensitive("PASSWORD_HASH"));
        assert!(!ReviewPacketContractsPlan::is_sensitive("MAX_RETRIES"));
    }
}
