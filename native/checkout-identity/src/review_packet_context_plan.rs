//! owner: changed-definition span matching, helper filtering and context section slicing.
//! allowed imports: std collections and serde_json.
//! forbidden imports: file reads, source execution, provider calls and Git operations.
//! callers/tests: agent_review_packet_context and packet context parity fixtures.
//! verification: smallest enclosing span selection, direct helper order and exact line slicing.
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

pub(super) struct ReviewPacketContextPlan;

#[derive(Default)]
struct CallMinima {
    members: Vec<(usize, u64, usize)>,
    bare: HashMap<usize, (usize, u64, usize)>,
}

impl ReviewPacketContextPlan {
    pub(super) fn plan(payload: &Value) -> Option<Value> {
        let mode = payload.get("mode")?.as_str()?;
        match mode {
            "changed_defs" => Self::changed_defs(payload),
            "helpers" => Self::helpers(payload),
            "nested_helpers" => Self::direct_helpers(payload, payload.get("calls")?.as_array()?),
            "sections" => Self::sections(payload),
            _ => None,
        }
    }

    fn changed_defs(payload: &Value) -> Option<Value> {
        let spans: Vec<(&str, usize, usize)> = payload
            .get("func_spans")?
            .as_array()?
            .iter()
            .map(|row| {
                let arr = row.as_array()?;
                if arr.len() != 3 {
                    return None;
                }
                Some((
                    arr[0].as_str()?,
                    usize::try_from(arr[1].as_u64()?).ok()?,
                    usize::try_from(arr[2].as_u64()?).ok()?,
                ))
            })
            .collect::<Option<_>>()?;
        let lines: Vec<usize> = payload
            .get("changed_lines")?
            .as_array()?
            .iter()
            .map(|v| usize::try_from(v.as_u64()?).ok())
            .collect::<Option<_>>()?;
        let mut names: Vec<&str> = Vec::new();
        let mut seen: HashSet<&str> = HashSet::new();
        let mut unindexed = false;
        for line in lines {
            let best = spans
                .iter()
                .filter(|&&(_, start, end)| start <= line && line <= end)
                .min_by_key(|&&(name, start, end)| (end.saturating_sub(start), name));
            match best {
                Some(&(name, _, _)) => {
                    if seen.insert(name) {
                        names.push(name);
                    }
                }
                None => unindexed = true,
            }
        }
        Some(json!({"names": names, "unindexed": unindexed}))
    }

    fn helpers(payload: &Value) -> Option<Value> {
        if let Some(calls) = payload.get("calls") {
            return Self::direct_helpers(payload, calls.as_array()?);
        }
        // Older callers send a single owner and already qualified names.
        let mut available: HashSet<&str> = payload
            .get("func_names")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<_>>()?;
        let mut found = Vec::new();
        available.remove(payload.get("name")?.as_str()?);
        for candidate in payload.get("candidates")?.as_array()? {
            if let Some(helper) = available.take(candidate.as_str()?) {
                found.push(helper);
            }
        }
        Some(json!({"helpers": found}))
    }

    fn target(call: &Value) -> Option<(bool, &str)> {
        let [member, target] = call.as_array()?.as_slice() else {
            return None;
        };
        Some((member.as_bool()?, target.as_str()?))
    }

    fn direct_helpers<'a>(payload: &'a Value, calls: &'a [Value]) -> Option<Value> {
        let (functions, indexed) = match (payload.get("func_names"), payload.get("func_keys")) {
            (Some(names), None) => (names.as_array()?, false),
            (None, Some(keys)) => (keys.as_array()?, true),
            _ => return None,
        };
        let mut owners = HashMap::from([("", 0)]);
        let mut split = |name: &'a str| {
            let (prefix, leaf) = name.rsplit_once('.').unwrap_or(("", name));
            let next = owners.len();
            (*owners.entry(prefix).or_insert(next), leaf)
        };
        let mut keys = Vec::new();
        let mut available = HashMap::new();
        for (i, function) in functions.iter().enumerate() {
            let key = if indexed {
                let [owner, leaf] = function.as_array()?.as_slice() else {
                    return None;
                };
                let leaf = leaf
                    .as_str()
                    .filter(|s| !s.is_empty() && !s.contains('.'))?;
                (usize::try_from(owner.as_u64()?).ok()?, leaf)
            } else {
                split(function.as_str()?)
            };
            if available.insert(key, i).is_some() && indexed {
                return None;
            }
            keys.push(key);
        }
        // Remove all changed definitions, even later owners with no calls.
        let mut groups = Vec::new();
        for row in calls {
            let [name, candidates] = row.as_array()?.as_slice() else {
                return None;
            };
            let key = if indexed {
                *keys.get(usize::try_from(name.as_u64()?).ok()?)?
            } else {
                split(name.as_str()?)
            };
            available.remove(&key);
            groups.push((key.0, candidates.as_array()?.as_slice()));
        }
        let table = match payload.get("call_targets") {
            Some(rows) if indexed => Some(
                rows.as_array()?
                    .iter()
                    .map(Self::target)
                    .collect::<Option<Vec<_>>>()?,
            ),
            Some(_) => return None,
            None => None,
        };
        if payload["mode"] == "nested_helpers" {
            return Self::nested_helpers(
                groups,
                &available,
                table.as_deref()?,
                payload.get("events")?.as_array()?,
            );
        }
        let mut found = Vec::new();
        for (owner, candidates) in groups {
            for call in candidates {
                let (member, target) = match &table {
                    Some(rows) => *rows.get(usize::try_from(call.as_u64()?).ok()?)?,
                    None => Self::target(call)?,
                };
                let scope = match member {
                    true if owner == 0 => continue,
                    true => owner,
                    false => 0,
                };
                if let Some(slot) = available.remove(&(scope, target)) {
                    found.push(slot);
                }
            }
        }
        if indexed {
            Some(json!({"helper_slots": found}))
        } else {
            let names: Vec<_> = found.into_iter().map(|i| &functions[i]).collect();
            Some(json!({"helpers": names}))
        }
    }

    // Each interval between consecutive endpoints belongs to exactly the
    // same set of owners. Bare calls resolve in the module, so only the
    // first covering owner can win. Member calls still need each receiver.
    fn event_minima(
        events: &[Value],
        table: &[(bool, &str)],
        spans: &mut [(usize, usize, usize)],
    ) -> Option<CallMinima> {
        #[derive(Default)]
        struct Boundary {
            entering: Vec<usize>,
            leaving: Vec<usize>,
            offset: usize,
        }
        let mut offsets = std::collections::BTreeMap::from([(events.len(), Boundary::default())]);
        for (order, &(_, start, end)) in spans.iter().enumerate() {
            if start > end || end > events.len() {
                return None;
            }
            offsets.entry(start).or_default().entering.push(order);
            offsets.entry(end).or_default().leaving.push(order);
        }
        let mut active = std::collections::BTreeSet::<usize>::new();
        let mut minima = CallMinima::default();
        let mut start = 0;
        for (&end, boundary) in &mut offsets {
            let mut first = HashMap::new();
            let earliest = active.first().copied();
            for (i, event) in events[start..end].iter().enumerate() {
                let [depth, target] = event.as_array()?.as_slice() else {
                    return None;
                };
                let slot = usize::try_from(target.as_u64()?).ok()?;
                let depth = depth.as_u64()?;
                if table.get(slot)?.0 {
                    let rank = (depth, start + i);
                    let best = first.entry(slot).or_insert(rank);
                    *best = (*best).min(rank);
                } else if let Some(order) = earliest {
                    let rank = (order, depth, start + i);
                    let best = minima.bare.entry(slot).or_insert(rank);
                    *best = (*best).min(rank);
                }
            }
            minima
                .members
                .extend(first.into_iter().map(|(slot, (depth, i))| (slot, depth, i)));
            boundary.offset = minima.members.len();
            active.extend(boundary.entering.iter().copied());
            for order in &boundary.leaving {
                active.remove(order);
            }
            start = end;
        }
        for (_, start, end) in spans {
            *start = offsets[&*start].offset;
            *end = offsets[&*end].offset;
        }
        Some(minima)
    }

    // Only build this join when repeated string lookups across receivers
    // exceed the direct budget. The caller interns member names once per
    // admitted 256 KiB source. Reject ambiguous or unbounded dictionaries.
    fn member_index(
        table: &[(bool, &str)],
        available: &HashMap<(usize, &str), usize>,
    ) -> Option<HashMap<(usize, usize), usize>> {
        let mut remaining = 256 * 1024usize;
        let mut targets = HashMap::new();
        for (slot, &(member, leaf)) in table.iter().enumerate() {
            if member {
                remaining = remaining.checked_sub(leaf.len().max(1))?;
                if targets.insert(leaf, slot).is_some() {
                    return None;
                }
            }
        }
        let mut slots = HashMap::new();
        for (&(scope, leaf), &helper) in available {
            if let Some(&target) = targets.get(leaf) {
                if scope != 0 {
                    slots.insert((scope, target), helper);
                }
            }
        }
        Some(slots)
    }

    fn nested_helpers(
        groups: Vec<(usize, &[Value])>,
        available: &HashMap<(usize, &str), usize>,
        table: &[(bool, &str)],
        events: &[Value],
    ) -> Option<Value> {
        let mut spans = Vec::with_capacity(groups.len());
        for (owner, span) in groups {
            let [start, end] = span else {
                return None;
            };
            spans.push((
                owner,
                usize::try_from(start.as_u64()?).ok()?,
                usize::try_from(end.as_u64()?).ok()?,
            ));
        }
        let calls = Self::event_minima(events, table, &mut spans)?;
        let mut remaining = 1024 * 1024usize;
        let mut first = HashMap::new();
        let mut record = |slot: usize, order: usize, depth: u64, position: usize| {
            // At each depth, preorder visits siblings in ast.walk order.
            // All depths in a subtree share the same root offset.
            let rank = (order, depth, position, slot);
            let best = first.entry(slot).or_insert(rank);
            *best = (*best).min(rank);
        };
        for (slot, (order, depth, position)) in calls.bare {
            let leaf = table[slot].1;
            remaining = remaining.checked_sub(leaf.len().max(1))?;
            if let Some(&helper) = available.get(&(0, leaf)) {
                record(helper, order, depth, position);
            }
        }
        // Bound the number of receiver lookups even for deeply nested or
        // overlapping ranges. Size direct hashing by prefix sums, without
        // walking the cross product just to choose a representation.
        let mut bytes = vec![0usize];
        for &(slot, _, _) in &calls.members {
            bytes.push(bytes.last()?.checked_add(table[slot].1.len().max(1))?);
        }
        let mut direct = remaining;
        let mut indexed = false;
        for &(_, start, end) in &spans {
            remaining = remaining.checked_sub(end - start)?;
            let cost = bytes[end] - bytes[start];
            indexed |= cost > direct;
            direct = direct.saturating_sub(cost);
        }
        let members = if indexed {
            Some(Self::member_index(table, available)?)
        } else {
            None
        };
        for (order, (owner, start, end)) in spans.into_iter().enumerate() {
            if owner == 0 {
                continue;
            }
            for &(slot, depth, position) in calls.members.get(start..end)? {
                let helper = match &members {
                    Some(keys) => keys.get(&(owner, slot)),
                    None => available.get(&(owner, table[slot].1)),
                };
                if let Some(&helper) = helper {
                    record(helper, order, depth, position);
                }
            }
        }
        let mut ranked: Vec<_> = first.into_values().collect();
        ranked.sort_unstable();
        let slots: Vec<_> = ranked.into_iter().map(|row| row.3).collect();
        Some(json!({"helper_slots": slots}))
    }

    fn sections(payload: &Value) -> Option<Value> {
        let rel = payload.get("rel")?.as_str()?;
        let rows: Vec<&str> = payload
            .get("rows")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<_>>()?;
        let spans_map: HashMap<&str, (usize, usize)> = payload
            .get("spans")?
            .as_object()?
            .iter()
            .map(|(k, v)| {
                let arr = v.as_array()?;
                if arr.len() != 2 {
                    return None;
                }
                Some((
                    k.as_str(),
                    (
                        usize::try_from(arr[0].as_u64()?).ok()?,
                        usize::try_from(arr[1].as_u64()?).ok()?,
                    ),
                ))
            })
            .collect::<Option<_>>()?;
        let requests = payload.get("requests")?.as_array()?;
        let mut out = Vec::with_capacity(requests.len());
        for req in requests {
            let pair = req.as_array()?;
            if pair.len() != 2 {
                return None;
            }
            let (symbol, role) = (pair[0].as_str()?, pair[1].as_str()?);
            let &(start, end) = spans_map.get(symbol)?;
            if start == 0 || end < start || end > rows.len() {
                return None;
            }
            out.push(json!({
                "path": rel,
                "symbol": symbol,
                "role": role,
                "start_line": start,
                "end_line": end,
                "lines": &rows[(start - 1)..end],
            }));
        }
        Some(json!({"sections": out}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn direct_calls_exclude_all_changed_owners_and_share_first_seen_order() {
        let mut payload = json!({
            "mode": "helpers",
            "func_names": ["C.run", "C.next", "C.step", "shared", "D.run", "D.step", "step"],
            "calls": [
                ["C.run", [[true, "next"], [true, "step"], [false, "shared"], [true, "run"]]],
                ["D.run", [[false, "shared"], [true, "step"], [false, "unknown"]]],
                ["C.next", []]
            ]
        });
        assert_eq!(
            ReviewPacketContextPlan::plan(&payload),
            Some(json!({"helpers": ["C.step", "shared", "D.step"]}))
        );
        payload["calls"][0][1][0][0] = json!(1);
        assert!(ReviewPacketContextPlan::plan(&payload).is_none());
    }

    #[test]
    fn indexed_helpers_keep_owners_separate_and_reject_invalid_slots() {
        let request = json!({
            "mode":"helpers",
            "func_keys":[[1,"run"],[1,"next"],[1,"step"],[0,"shared"],[2,"run"],[2,"step"],[0,"step"],[0,"main"]],
            "calls":[
                [0,[[true,"next"],[true,"step"],[false,"shared"],[true,"run"]]],
                [4,[[false,"shared"],[true,"step"]]],
                [1,[]],[7,[[true,"step"]]]
            ]
        });
        assert_eq!(
            ReviewPacketContextPlan::plan(&request),
            Some(json!({"helper_slots":[2,3,5]}))
        );
        for bad in [json!(false), json!(8), json!(-1), json!("0")] {
            let mut broken = request.clone();
            broken["calls"][2][0] = bad;
            assert!(ReviewPacketContextPlan::plan(&broken).is_none());
        }
        for bad in [
            json!([0, "shared"]),
            json!([false, "step"]),
            json!([1, "a.b"]),
        ] {
            let mut broken = request.clone();
            broken["func_keys"][2] = bad;
            assert!(ReviewPacketContextPlan::plan(&broken).is_none());
        }
        let mut mixed = request;
        mixed["func_names"] = json!([]);
        assert!(ReviewPacketContextPlan::plan(&mixed).is_none());
    }

    #[test]
    fn shared_targets_resolve_against_each_receiver_in_traversal_order() {
        let payload = json!({
            "mode": "helpers",
            "func_keys": [[1,"run"], [2,"run"], [1,"step"], [2,"step"], [0,"step"], [0,"unused"]],
            "call_targets": [[true,"step"], [false,"step"], [false,"unused"]],
            "calls": [[1,[0,1,0,2]], [0,[0,1]], [5,[]]]
        });
        assert_eq!(
            ReviewPacketContextPlan::plan(&payload),
            Some(json!({"helper_slots":[3,4,2]}))
        );
        for bad in [json!(-1), json!(3), json!(true), json!([true, "step"])] {
            let mut broken = payload.clone();
            broken["calls"][1][1][1] = bad;
            assert!(ReviewPacketContextPlan::plan(&broken).is_none());
        }
        let mut invalid = payload;
        invalid["call_targets"][2] = json!([0, "unused"]);
        assert!(ReviewPacketContextPlan::plan(&invalid).is_none());
    }

    #[test]
    fn nested_helpers_rank_by_owner_then_depth_then_visit_and_reject_bad_ranges() {
        let payload = json!({
            "mode":"nested_helpers",
            "func_keys":[[1,"run"], [2,"inner"], [1,"step"], [2,"step"], [0,"shared"], [0,"early"]],
            "calls":[[0,[0,4]], [1,[0,2]]],
            "call_targets":[[true,"step"], [false,"shared"], [false,"early"], [true,"run"]],
            "events":[[3,0], [3,1], [2,2], [2,3]]
        });
        assert_eq!(
            ReviewPacketContextPlan::plan(&payload),
            Some(json!({"helper_slots":[5,2,4,3]}))
        );
        for bad in [json!([3, 2]), json!([0, 5]), json!([false, 1]), json!([])] {
            let mut broken = payload.clone();
            broken["calls"][1][1] = bad;
            assert!(ReviewPacketContextPlan::plan(&broken).is_none());
        }
        for bad in [json!([-1, 0]), json!([0, 4]), json!([0, false]), json!([1])] {
            let mut broken = payload.clone();
            broken["events"][0] = bad;
            assert!(ReviewPacketContextPlan::plan(&broken).is_none());
        }
        let mut expanded = payload;
        expanded["call_targets"][0][1] = json!("x".repeat(524288));
        assert!(ReviewPacketContextPlan::plan(&expanded).is_none());
    }

    #[test]
    fn indexed_members_keep_receiver_identity_and_rank_at_different_depths() {
        let long = "m".repeat(180_000);
        let mut payload = json!({
            "mode":"nested_helpers",
            "func_keys":[[1,"outer"],[2,"inner"],[1,"step"],[2,"step"],[0,"shared"],
                         [3,"a"],[4,"b"],[5,"c"],[6,"d"],[0,long],[2,long],[0,"module"]],
            "calls":[[0,[0,4]],[1,[0,3]],[5,[0,3]],[6,[0,3]],[7,[0,3]],[8,[0,3]],[11,[0,3]]],
            "call_targets":[[true,long],[true,"step"],[false,"shared"]],
            "events":[[4,0],[4,1],[4,2],[2,1]]
        });
        assert_eq!(
            ReviewPacketContextPlan::plan(&payload),
            Some(json!({"helper_slots":[2,4,10,3]}))
        );
        payload["calls"].as_array_mut().unwrap().swap(0, 1);
        assert_eq!(
            ReviewPacketContextPlan::plan(&payload),
            Some(json!({"helper_slots":[10,3,4,2]}))
        );
        payload["call_targets"]
            .as_array_mut()
            .unwrap()
            .push(json!([true, "step"]));
        assert!(ReviewPacketContextPlan::plan(&payload).is_none());
    }

    #[test]
    fn only_the_first_covering_owner_ranks_module_targets() {
        let leaf = "t".repeat(200_000);
        let mut request = json!({
            "mode":"nested_helpers",
            "func_keys":[[1,"outer"],[2,"inner"],[1,"step"],[2,"step"],[0,leaf],[0,"early"],
                         [3,"a"],[4,"b"],[5,"c"],[6,"d"],[1,"empty"],[0,"gap"]],
            "calls":[[10,[0,0]],[1,[1,3]],[0,[1,5]],[6,[1,3]],[7,[1,3]],[8,[1,3]],[9,[1,3]]],
            "call_targets":[[true,"step"],[false,leaf],[false,"early"],[false,"gap"]],
            "events":[[1,3],[8,0],[8,1],[1,2],[2,1],[1,3]]
        });
        assert_eq!(
            ReviewPacketContextPlan::plan(&request),
            Some(json!({"helper_slots":[3,4,5,2]}))
        );
        request["calls"].as_array_mut().unwrap().swap(1, 2);
        assert_eq!(
            ReviewPacketContextPlan::plan(&request),
            Some(json!({"helper_slots":[5,4,2,3]}))
        );
        request["events"][5] = json!([1, 4]);
        assert!(ReviewPacketContextPlan::plan(&request).is_none());
    }

    #[test]
    fn interleaved_targets_share_interval_minima_without_sharing_receivers() {
        let leaf = "task".repeat(30);
        let mut events: Vec<_> = (0..3200).map(|i| json!([8, i % 2])).collect();
        events.extend([json!([7, 1]), json!([2, 2])]);
        let mut request = json!({
            "mode":"nested_helpers",
            "func_keys":[[1,"outer"],[2,"inner"],[1,"step"],[2,"step"],[0,leaf],[0,"early"],
                         [3,"a"],[4,"b"],[5,"c"],[6,"d"],[1,"empty"]],
            "calls":[[0,[0,3202]],[1,[0,3200]],[6,[0,3200]],[7,[0,3200]],[8,[0,3200]],
                     [9,[0,3200]],[10,[3202,3202]]],
            "call_targets":[[true,"step"],[false,leaf],[false,"early"]],
            "events":events
        });
        assert_eq!(
            ReviewPacketContextPlan::plan(&request),
            Some(json!({"helper_slots":[5,4,2,3]}))
        );
        request["calls"] = json!([[1, [0, 3200]], [0, [0, 3202]]]);
        assert_eq!(
            ReviewPacketContextPlan::plan(&request),
            Some(json!({"helper_slots":[3,4,5,2]}))
        );
        request["events"][3100] = json!([1, 99]);
        assert!(ReviewPacketContextPlan::plan(&request).is_none());
    }

    #[test]
    fn selects_smallest_enclosing_span_and_filters_direct_helpers() {
        let defs = ReviewPacketContextPlan::plan(&json!({
            "mode": "changed_defs",
            "func_spans": [["outer", 1, 20], ["outer.inner", 5, 10]],
            "changed_lines": [7, 25],
        }))
        .expect("changed_defs");
        assert_eq!(defs, json!({"names": ["outer.inner"], "unindexed": true}));

        let helpers = ReviewPacketContextPlan::plan(&json!({
            "mode": "helpers",
            "name": "run",
            "func_names": ["run", "helper_a", "helper_b"],
            "candidates": ["run", "helper_b", "unknown", "helper_b", "helper_a"],
        }))
        .expect("helpers");
        assert_eq!(helpers, json!({"helpers": ["helper_b", "helper_a"]}));
    }
}
