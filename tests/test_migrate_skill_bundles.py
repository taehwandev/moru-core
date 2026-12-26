from __future__ import annotations

import os
import io
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import migrate_skill_bundles as migration
from native_pretool_support import environment, prepare


class SkillBundleMigrationTests(unittest.TestCase):
    def test_bundle_paths_keep_canonical_layout_without_rendering(self):
        with patch.object(migration.NativeProbe, "request", side_effect=AssertionError):
            for source, base in (("common/card.md", "common/skills/card"),
                                 ("platforms/android/한글.md", "platforms/android/skills/한글")):
                self.assertEqual(migration.bundle_paths(source),
                                 (base + "/SKILL.md", base + "/references/current-guidance.md"))
            for source in ("workflows/README.md", "other/card.md", "common/a.txt", ""):
                self.assertEqual(migration.bundle_paths(source), (source, source))

    def test_apply_uses_one_preview_and_ordered_python_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "common/card.md"
            skill = root / "common/skills/card/SKILL.md"
            reference = skill.parent / "references/current-guidance.md"
            source.parent.mkdir()
            original = "# 카드\n[asset](../asset.txt#part)\n"
            rewritten = "# 카드\n[asset](../../../../asset.txt#part)\n"
            (root / "asset.txt").touch()
            for preserved in (None, "# Preserved\n", ""):
                for keep in (False, True):
                    with self.subTest(preserved=preserved, keep=keep), patch.object(migration, "ROOT", root):
                        current = original if preserved is None else migration.STUB_MARKER
                        source.write_text(current)
                        if preserved is not None:
                            reference.write_text(preserved)
                        relative = "common/card.md"
                        paths = {"source": relative, "skill": skill.relative_to(root).as_posix(),
                                 "reference": reference.relative_to(root).as_posix()}
                        rendered = migration._render_reference(
                            relative, paths["skill"], paths["reference"], original if preserved is None else preserved, keep,
                        )
                        plan = {**paths, "skill_text": rendered["skill"], "stub_text": rendered["stub"],
                                "reference_text": rewritten if preserved is None else None}
                        writes = []
                        with (patch.object(migration.NativeProbe, "request", return_value=plan) as request,
                              patch.object(migration, "_rewrite_links_reference", side_effect=AssertionError("links")),
                              patch.object(migration, "_render_reference", side_effect=AssertionError("render")),
                              patch.object(Path, "write_text", lambda path, data, encoding: writes.append((path, data))),
                              patch.object(Path, "unlink", lambda path: writes.append((path, None)))):
                            migration.migrate_doc(source, keep_stub=keep)
                        request.assert_called_once_with("--completion-probe", "skill-bundle-render", {
                            "mode": "preview", "root": str(root), "source": relative,
                            "text": current, "preserved": preserved, "keep_stub": keep,
                        })
                        expected = [(reference, rewritten)] if preserved is None else []
                        self.assertEqual(expected + [(skill, rendered["skill"]), (source, rendered["stub"])], writes)

    def test_apply_rejects_wrong_or_malformed_preview_without_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "common/card.md"
            skill = root / "common/skills/card/SKILL.md"
            reference = skill.parent / "references/current-guidance.md"
            source.parent.mkdir()
            (root / "asset.txt").touch()
            original = "# Card\n[asset](../asset.txt#one)\n[url](https://example.org)\n"
            rewritten = original.replace("../asset.txt", "../../../../asset.txt")
            valid = {"source": "common/card.md", "skill": "common/skills/card/SKILL.md",
                     "reference": "common/skills/card/references/current-guidance.md",
                     "skill_text": migration.skill_text("common/skills/card/SKILL.md", "Card"),
                     "stub_text": None, "reference_text": rewritten}
            for reply in (
                None, [], {"skill": "legacy", "stub": None}, {**valid, "extra": False},
                {key: value for key, value in valid.items() if key != "stub_text"},
                *({**valid, key: "wrong.md"} for key in ("source", "skill", "reference")),
                {**valid, "skill_text": 1}, {**valid, "skill_text": "# Stale\n"},
                {**valid, "skill_text": "# Card\n\ud800"}, {**valid, "stub_text": ""},
                {**valid, "reference_text": None}, {**valid, "reference_text": ""},
                {**valid, "reference_text": rewritten.replace("[asset]", "[different]")},
                *({**valid, "reference_text": rewritten.replace("../../../../asset.txt", target)}
                  for target in ("https://example.org", "//example.org", "/absolute", "#only")),
                {**valid, "reference_text": rewritten.replace("#one", "#two")},
                {**valid, "reference_text": rewritten.replace("example.org", "example.com")},
            ):
                with self.subTest(reply=reply), patch.object(migration, "ROOT", root):
                    source.write_text(original)
                    with (patch.object(migration.NativeProbe, "request", return_value=reply) as request,
                          patch.object(migration, "_render_reference", wraps=migration._render_reference) as fallback):
                        migration.migrate_doc(source)
                    request.assert_called_once()
                    fallback.assert_called_once()
                    self.assertEqual(rewritten, reference.read_text())
                    self.assertEqual(valid["skill_text"], skill.read_text())
                    self.assertFalse(source.exists())
                    self.assertFalse((root / "wrong.md").exists())

    def test_apply_malformed_preview_cannot_overwrite_preserved_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "common/card.md"
            reference = root / "common/skills/card/references/current-guidance.md"
            reference.parent.mkdir(parents=True)
            reference.write_text("# Preserved\n")
            source.write_text(migration.STUB_MARKER)
            reply = {"source": "common/card.md", "skill": "common/skills/card/SKILL.md",
                     "reference": "common/skills/card/references/current-guidance.md",
                     "skill_text": "# Preserved\n", "stub_text": migration.STUB_MARKER + "\n# Preserved\n",
                     "reference_text": "overwrite"}
            with (patch.object(migration, "ROOT", root),
                  patch.object(migration.NativeProbe, "request", return_value=reply) as request,
                  patch.object(migration, "_rewrite_links_reference", side_effect=AssertionError("links"))):
                migration.migrate_doc(source, keep_stub=True)
            request.assert_called_once()
            self.assertEqual("# Preserved\n", reference.read_text())
            self.assertIn("compatibility-entrypoint", source.read_text())

    def test_apply_preserves_source_if_skill_write_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "common/card.md"
            skill = root / "common/skills/card/SKILL.md"
            skill.mkdir(parents=True)
            source.write_text("# Card\n")
            with (patch.object(migration, "ROOT", root),
                  patch.object(migration.NativeProbe, "request", return_value=None) as request,
                  self.assertRaises(IsADirectoryError)):
                migration.migrate_doc(source)
            request.assert_called_once()
            self.assertEqual("# Card\n", source.read_text())
            self.assertEqual("# Card\n", (skill.parent / "references/current-guidance.md").read_text())

    def test_dry_run_uses_single_native_plan_without_python_file_reads(self):
        plan = {"source": "common/card.md", "skill": "common/skills/card/SKILL.md",
                "reference": "common/skills/card/references/current-guidance.md",
                "skill_text": "# Card", "stub_text": None, "reference_text": "# Original"}
        output = io.StringIO()
        with (patch.object(sys, "argv", ["migrate_skill_bundles.py", "--dry-run"]),
              patch.object(migration.NativeProbe, "request", return_value={"plans": [plan]}) as request,
              patch.object(migration, "source_docs", side_effect=AssertionError("Python scanned files")),
              patch.object(migration, "migrate_doc", side_effect=AssertionError("apply reached")),
              redirect_stdout(output)):
            self.assertEqual(0, migration.main())
        request.assert_called_once_with("--completion-probe", "skill-bundle-render", {
            "mode": "dry-run", "root": str(migration.ROOT), "keep_stub": False,
        })
        self.assertEqual(json.dumps(plan) + "\n", output.getvalue())

    def test_dry_run_emits_plans_without_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "common/card.md"
            reference = root / "common/skills/card/references/current-guidance.md"
            reference.parent.mkdir(parents=True)
            (root / "platforms").mkdir()
            reference.write_text("# Preserved\n")
            for text, options, heading in (
                ("# Fresh\n", [], "# Fresh\n"),
                (migration.STUB_MARKER, ["--keep-stubs"], "# Preserved\n"),
            ):
                source.write_text(text)
                output = io.StringIO()
                with (patch.object(migration, "ROOT", root),
                      patch.object(sys, "argv", ["migrate_skill_bundles.py", "--dry-run", *options]),
                      patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}),
                      patch.object(migration, "migrate_doc", side_effect=AssertionError("apply reached")),
                      redirect_stdout(output)):
                    self.assertEqual(0, migration.main())
                plan = json.loads(output.getvalue())
                self.assertEqual("common/card.md", plan["source"])
                self.assertIn(heading, plan["skill_text"])
                self.assertEqual(None if options else text, plan["reference_text"])
                self.assertEqual(bool(options), bool(plan["stub_text"]))
                self.assertEqual(text, source.read_text())
                self.assertEqual("# Preserved\n", reference.read_text())
                self.assertFalse((root / plan["skill"]).exists())

    def test_native_discovery_and_rendering_match_reference_files(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            prepare(base)
            selected = ["common/alpha.md", "common/zeta.md", "workflows/publish.md",
                        "product-patterns/search.md", "platforms/android/layout.md", "docs/guide.md"]
            kept = "common/alpha.md"
            ignored = ["workflows/README.md", "common/skills/legacy/SKILL.md", "platforms/platforms.md"]
            snapshots = []
            for backend in ("python", "auto"):
                root = base / backend
                for relative in [*reversed(selected), *ignored]:
                    path = root / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("# Sample guide\n\n한글 🧪\n", encoding="utf-8")
                asset = root / "asset.txt"
                asset.write_bytes(b"asset")
                (root / kept).write_bytes(b"# Keep\r\n\r\n[asset](../asset.txt#anchor)\r\n")
                env = {**environment(base), "MORU_LAUNCHER_BACKEND": backend, "PATH": ""}
                with patch.object(migration, "ROOT", root), patch.dict(os.environ, env, clear=True), ExitStack() as guards:
                    if backend == "auto":
                        for name in ("_source_docs_reference", "_render_reference", "_rewrite_links_reference"):
                            guards.enter_context(patch.object(migration, name, side_effect=AssertionError(name)))
                    sources = migration.source_docs()
                    self.assertEqual(selected, [path.relative_to(root).as_posix() for path in sources])
                    for path in sources:
                        migration.migrate_doc(path, keep_stub=path == root / kept)
                    migration.migrate_doc(root / kept, keep_stub=True)
                self.assertTrue((root / kept).is_file())
                self.assertTrue(all(not (root / path).exists() for path in selected if path != kept))
                snapshots.append({path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()})
            self.assertEqual(snapshots[0], snapshots[1])
            self.assertEqual(b"# Keep\n\n[asset](../../../../asset.txt#anchor)\n",
                             snapshots[1][Path("common/skills/alpha/references/current-guidance.md")])

    def test_native_discovery_skips_unreadable_glob_directory(self):
        if os.geteuid() == 0:
            self.skipTest("directory mode bits do not constrain root")
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            prepare(base)
            root = base / "fixture"
            (root / "platforms").mkdir(parents=True)
            (root / "common").mkdir()
            source = root / "common/card.md"
            source.write_text("# Card\n", encoding="utf-8")
            hidden = root / "docs"
            hidden.mkdir()
            (hidden / "hidden.md").touch()
            hidden.chmod(0o300)
            try:
                with self.assertRaises(PermissionError):
                    list(hidden.iterdir())
                self.assert_native_discovery(base, root, source)
            finally:
                hidden.chmod(0o700)

    def assert_native_discovery(self, base, root, source):
        with patch.object(migration, "ROOT", root):
            self.assertEqual([source], migration._source_docs_reference())
            with patch.dict(os.environ, {**environment(base), "PATH": ""}, clear=True), patch.object(
                migration, "_source_docs_reference", side_effect=AssertionError("Python scanned files"),
            ):
                sources = migration.source_docs()
                self.assertEqual([source], sources)
                migration.migrate_doc(sources[0])
            self.assertFalse(source.exists())
            self.assertEqual("# Card\n", (root / "common/skills/card/references/current-guidance.md").read_text())

    def test_native_link_rewrite_preserves_regex_matches_and_unresolved_targets(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            prepare(base)
            root = base / "fixture"
            source = root / "common/card.md"
            target = root / "common/skills/card/references/current-guidance.md"
            target.parent.mkdir(parents=True)
            source.touch()
            (root / "common/peer.md").touch()
            (root / "한 글.txt").touch()
            text = ("[peer](peer.md#one#two) ![two\nlines]( <../한 글.txt>#절 )\n"
                    "[missing](absent.md#tag) [fragment](#same) [url](X+git://host/link#tag) "
                    "[empty]() and `[inline](peer.md)`\n")
            with patch.object(migration, "ROOT", root):
                expected = migration._rewrite_links_reference(text, source, target)
                with patch.dict(os.environ, {**environment(base), "PATH": ""}, clear=True), patch.object(
                    migration, "_rewrite_links_reference", side_effect=AssertionError("Python rewrote links"),
                ):
                    actual = migration.rewrite_links(text, source, target)
            self.assertEqual(expected, actual)
            self.assertIn("[peer](../../peer/references/current-guidance.md#one#two)", actual)
            self.assertIn("![two\nlines](../../../../한 글.txt#절)", actual)
            self.assertIn("[missing](absent.md#tag) [fragment](#same) [url](X+git://host/link#tag)", actual)
            self.assertIn("[empty]() and `[inline](../../peer/references/current-guidance.md)`", actual)

    def test_compact_entrypoint_keeps_detailed_rules_and_relative_links(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "common/testing.md"
            source.parent.mkdir()
            related = root / "example.txt"
            related.write_text("fixture", encoding="utf-8")
            source.write_text(
                "---\nstatus: stable\ntype: human-reviewed\n---\n\n"
                "# Testing\n\nStop on a failed required check.\n\n"
                "[Fixture](../example.txt)\n",
                encoding="utf-8",
            )
            with patch.object(migration, "ROOT", root):
                migration.migrate_doc(source)
            skill = root / "common/skills/testing/SKILL.md"
            reference = skill.parent / "references/current-guidance.md"
            text = skill.read_text(encoding="utf-8")
            self.assertFalse(source.exists())
            self.assertLessEqual(len(text.encode()), 650)
            self.assertIn("references/current-guidance.md", text)
            self.assertIn("stop", text)
            self.assertIn("verification before acting", text)
            self.assertIn("in-scope", text)
            detailed = reference.read_text(encoding="utf-8")
            self.assertIn("status: stable", detailed)
            self.assertIn("Stop on a failed required check.", detailed)
            self.assertIn("[Fixture](../../../../example.txt)", detailed)

    def test_named_compatibility_stub_still_resolves_to_preserved_guidance(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "common/testing.md"
            source.parent.mkdir()
            original = "# Testing\n\nDo not report an unobserved check as passed.\n"
            source.write_text(original, encoding="utf-8")
            with patch.object(migration, "ROOT", root):
                migration.migrate_doc(source, keep_stub=True)
                migration.migrate_doc(source, keep_stub=True)
            self.assertIn(migration.STUB_MARKER, source.read_text())
            reference = root / "common/skills/testing/references/current-guidance.md"
            self.assertEqual(original, reference.read_text())


if __name__ == "__main__":
    unittest.main()
