//! owner: read-only command permission counting for doctor.
//! allowed imports: typed project and Node observations, JSON and std.
//! forbidden imports: permission grants, setup, command execution and writes.
//! callers/tests: completion probe, doctor report and native parity fixtures.
//! verification: Python command expansion, Node wildcard overlaps and fallbacks.
use super::{doctor_node_manifests::DoctorNodeManifests, doctor_project::DoctorProject};
use serde_json::{json, Value};
use std::collections::HashSet;
use std::path::Path;

pub(super) struct DoctorPermissionCount;

impl DoctorPermissionCount {
    pub(super) fn inspect(payload: &Value) -> Option<Value> {
        let project = DoctorProject::project(payload)?;
        Some(json!({"count": Self::count(project)?}))
    }

    pub(super) fn count(project: &Path) -> Option<usize> {
        Self::from_markers(project, DoctorProject::read_permission_markers(project)?)
    }

    pub(super) fn from_markers(project: &Path, markers: DoctorProject) -> Option<usize> {
        // An empty manifest still contributes the install commands.
        let mut scripts = None;
        DoctorNodeManifests::script_groups(project, markers.entries, |names| {
            scripts
                .get_or_insert_with(HashSet::<String>::new)
                .extend(names);
        })?;

        // Each build command has an exact and wildcard form. Python projects
        // also get one edit entry, even when they have no packaging manifest.
        let build_commands = 4 * usize::from(markers.swift)
            + 2 * usize::from(markers.gradle)
            + 5 * usize::from(markers.rust)
            + 7 * usize::from(markers.go)
            + 7 * usize::from(markers.python_packaged);
        let python_edit = usize::from(markers.python_packaged || markers.python_scripts);
        Some(2 * build_commands + python_edit + scripts.as_ref().map_or(0, Self::node_count))
    }

    fn node_count(names: &HashSet<String>) -> usize {
        // Each runner has the same exact and wildcard suffixes. A wildcard
        // collides only with an explicit name ending in the literal " *".
        let overlaps = names
            .iter()
            .filter(|name| {
                name.strip_suffix(" *")
                    .is_some_and(|base| names.contains(base))
            })
            .count();
        let per_runner = 2 * names.len() - overlaps;

        // Of the nine install commands, only yarn lacks a "run" prefix
        // for scripts. Its "*", "install" and "install *" suffixes can overlap.
        let yarn_overlap = usize::from(names.contains("*"))
            + usize::from(names.contains("install"))
            + usize::from(names.contains("install") || names.contains("install *"));
        4 * per_runner + 2 * 9 - yarn_overlap
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn count_matches_expansion_for_every_combination_of_overlapping_names() {
        assert_eq!(DoctorPermissionCount::node_count(&HashSet::new()), 18);
        let candidates = [
            "",
            "*",
            " *",
            "install",
            "install *",
            "install * *",
            "x",
            "x *",
            "x ",
            "한글",
        ];
        for mask in 0..1usize << candidates.len() {
            let names: Vec<String> = candidates
                .iter()
                .enumerate()
                .filter(|(i, _)| mask & (1usize << i) != 0)
                .map(|(_, name)| name.to_string())
                .collect();
            let mut expanded = HashSet::new();
            let mut add = |command: String| {
                expanded.insert(format!("{command} *"));
                expanded.insert(command);
            };
            for base in [
                "npm install",
                "npm i",
                "npm ci",
                "bun install",
                "bun i",
                "yarn install",
                "yarn",
                "pnpm install",
                "pnpm i",
            ] {
                add(base.into());
            }
            for name in &names {
                for runner in ["npm run", "bun run", "yarn", "pnpm run"] {
                    add(format!("{runner} {name}"));
                }
            }
            assert_eq!(
                DoctorPermissionCount::node_count(&names.into_iter().collect()),
                expanded.len(),
                "mask {mask}"
            );
        }
    }
}
