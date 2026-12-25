"""Portable artifact transport rejects stale or unsafe archives before writes."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from support import native_bundle as bundle
from support.native_launcher_install import artifact_plan
from support.native_probe_transport import NativeProbe, _process_environment


class NativeBundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="native-bundle-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.source = self.base / "source"
        self.target = self.base / "target"
        for root in (self.source, self.target):
            package = root / "native/checkout-identity"
            (package / "src").mkdir(parents=True)
            for name in ("Cargo.toml", "Cargo.lock", "src/main.rs"):
                (package / name).write_text("same source\n")
        state = self.source / ".moru/native"
        (state / "bin").mkdir(parents=True)
        records = []
        for name in bundle._BINARIES:
            path = state / "bin" / name
            path.write_bytes(name.encode())
            path.chmod(0o755)
            records.append({"binary": str(path), "bytes": path.stat().st_size,
                            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
        receipt = {**records[0], "launcher": records[1], "rustc": "rustc fixture",
                   "source_sha256": bundle._sources(self.source)}
        (state / "build.json").write_text(json.dumps(receipt))
        self.archive = self.base / "runtime.tar.gz"
        bundle.pack_bundle(self.source, self.archive)

    def contents(self):
        with tarfile.open(self.archive) as archive:
            return [(member.name, archive.extractfile(member).read()) for member in archive]

    def rewrite(self, rows):
        with tarfile.open(self.archive, "w:gz") as archive:
            for name, data in rows:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))

    def edit_manifest(self, update):
        rows = self.contents()
        value = json.loads(rows[0][1])
        update(value)
        rows[0] = ("manifest.json", json.dumps(value).encode())
        self.rewrite(rows)

    def reject_preserving_target(self):
        state = self.target / ".moru/native"
        (state / "bin").mkdir(parents=True, exist_ok=True)
        receipt = state / "build.json"
        receipt.write_bytes(b"old receipt")
        binary = state / "bin" / bundle._BINARIES[0]
        binary.write_bytes(b"old binary")
        before = {str(p.relative_to(self.target)): p.read_bytes()
                  for p in self.target.rglob("*") if p.is_file()}
        with self.assertRaises((OSError, ValueError)):
            bundle.install_bundle(self.target, self.archive)
        self.assertEqual(before, {str(p.relative_to(self.target)): p.read_bytes()
                                 for p in self.target.rglob("*") if p.is_file()})

    def test_roundtrip_works_with_existing_installer_without_toolchain(self):
        with patch.dict(os.environ, {"PATH": ""}):
            result = bundle.install_bundle(self.target, self.archive)
        state = self.target / ".moru/native"
        self.assertEqual(result, json.loads((state / "build.json").read_text()))
        for name in bundle._BINARIES:
            path = state / "bin" / name
            self.assertEqual(name.encode(), path.read_bytes())
            self.assertEqual(0o755, path.stat().st_mode & 0o777)
        self.assertIsNotNone(artifact_plan(self.target, self.base / "home/bin/moru-hook"))

    def test_wrong_host_and_source_rejected_before_writes(self):
        original = self.archive.read_bytes()
        for field, value in (("platform", {"os": "other", "arch": "arm64"}),
                             ("source_sha256", {}), ("schema_version", True)):
            with self.subTest(field=field):
                self.archive.write_bytes(original)
                self.edit_manifest(lambda manifest: manifest.update({field: value}))
                self.reject_preserving_target()

    def test_corrupt_binary_and_stale_target_source_rejected(self):
        rows = self.contents()
        rows[1] = (rows[1][0], b"corrupted")
        self.rewrite(rows)
        self.reject_preserving_target()
        bundle.pack_bundle(self.source, self.archive)
        (self.target / "native/checkout-identity/src/main.rs").write_text("new source")
        self.reject_preserving_target()

    def test_unsafe_duplicate_extra_and_missing_members_rejected(self):
        original = self.contents()
        for rows in (original + [("../outside", b"bad")], original + [original[0]],
                     original + [("extra", b"bad")], original[:-1]):
            with self.subTest(names=[row[0] for row in rows]):
                self.rewrite(rows)
                self.reject_preserving_target()
        self.assertFalse((self.base / "outside").exists())

    def test_links_and_expansion_limits_rejected(self):
        original = self.archive.read_bytes()
        with tarfile.open(self.archive, "w:gz") as archive:
            info = tarfile.TarInfo("manifest.json")
            info.type, info.linkname = tarfile.SYMTYPE, "outside"
            archive.addfile(info)
        self.reject_preserving_target()
        self.archive.write_bytes(original)
        with patch.object(bundle, "_MAX_BYTES", 128):
            self.reject_preserving_target()
        # Compressed bytes fit, but even ignored tar padding/headers exceed
        # the expansion bound before tar parsing can allocate from them.
        with patch.object(bundle, "_MAX_BYTES", 4096):
            self.reject_preserving_target()
        with patch.object(bundle, "_MAX_MANIFEST", 10):
            self.reject_preserving_target()

    def test_malformed_and_duplicate_json_rejected(self):
        original = self.contents()
        for data in (b"not json", b"[]", b'{"schema_version":1,"schema_version":1}'):
            self.rewrite([("manifest.json", data), *original[1:]])
            self.reject_preserving_target()

    def test_current_source_inventory_round_trips_and_oversize_preserves_archive(self):
        sources = bundle._sources(Path(__file__).resolve().parents[1])
        receipt = self.source / ".moru/native/build.json"
        receipt.write_text(json.dumps({**json.loads(receipt.read_bytes()), "source_sha256": sources}))
        with patch.object(bundle, "_sources", return_value=sources):
            bundle.pack_bundle(self.source, self.archive)
            size = len(self.contents()[0][1])
            with patch.object(bundle, "_MAX_MANIFEST", size):
                bundle.pack_bundle(self.source, self.archive)
                bundle.install_bundle(self.target, self.archive)
            original = self.archive.read_bytes()
            with patch.object(bundle, "_MAX_MANIFEST", size - 1):
                with self.assertRaisesRegex(ValueError, "manifest exceeds"):
                    bundle.pack_bundle(self.source, self.archive)
                self.assertEqual(original, self.archive.read_bytes())
                self.reject_preserving_target()

    def test_pack_refuses_stale_receipt_and_retains_existing_archive(self):
        original = self.archive.read_bytes()
        (self.source / "native/checkout-identity/Cargo.lock").write_text("changed")
        with self.assertRaisesRegex(ValueError, "sources"):
            bundle.pack_bundle(self.source, self.archive)
        self.assertEqual(original, self.archive.read_bytes())

    def test_symlink_installation_root_rejected(self):
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        (self.target / ".moru").symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            bundle.install_bundle(self.target, self.archive)
        self.assertEqual([], list(elsewhere.iterdir()))

    def test_cli_install_reports_success_without_compiler_or_global_changes(self):
        cli = Path(__file__).resolve().parents[1] / "scripts/native-runtime-bundle.py"
        done = subprocess.run([sys.executable, "-B", str(cli), "install", "--bundle", str(self.archive),
                               "--root", str(self.target)], env=dict(os.environ, PATH=""),
                              capture_output=True, stdin=subprocess.DEVNULL, timeout=10)
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertEqual("rustc fixture", json.loads(done.stdout)["rustc"])

    def test_publication_failure_retires_old_receipt(self):
        bundle.install_bundle(self.target, self.archive)
        original = Path.replace
        def fail_first_binary(path, target):
            if path.name == bundle._BINARIES[0] and path.parent.name.startswith(".native-install-"):
                raise OSError("injected replacement failure")
            return original(path, target)
        with patch.object(Path, "replace", fail_first_binary):
            with self.assertRaisesRegex(OSError, "injected"):
                bundle.install_bundle(self.target, self.archive)
        self.assertFalse((self.target / ".moru/native/build.json").exists())
        self.assertIsNone(artifact_plan(self.target, self.base / "home/bin/moru-hook"))


class NativeBundleNativeProbeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="native-bundle-probe-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.source = self.base / "source"
        self.target = self.base / "target"
        for root in (self.source, self.target):
            package = root / "native/checkout-identity"
            (package / "src").mkdir(parents=True)
            for name in ("Cargo.toml", "Cargo.lock", "src/main.rs"):
                (package / name).write_text("same source\n")
        state = self.source / ".moru/native"
        (state / "bin").mkdir(parents=True)
        records = []
        self.payloads = {}
        for name in bundle._BINARIES:
            path = state / "bin" / name
            raw = f"RAW-BINARY-PAYLOAD-{name}".encode()
            path.write_bytes(raw)
            path.chmod(0o755)
            self.payloads[name] = raw
            records.append({"binary": str(path), "bytes": len(raw),
                            "sha256": hashlib.sha256(raw).hexdigest()})
        self.receipt = {**records[0], "launcher": records[1], "rustc": "rustc 1.85 한글",
                        "source_sha256": bundle._sources(self.source)}
        (state / "build.json").write_text(json.dumps(self.receipt))
        self.archive = self.base / "runtime.tar.gz"

    def _rust_validate_oracle(self, manifest, system, machine, expected_sources, observed):
        if set(manifest) != {"schema_version", "platform", "rustc", "source_sha256", "artifacts"}:
            return {"ok": False, "error": "invalid manifest fields"}
        if type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1:
            return {"ok": False, "error": "unsupported bundle schema"}
        os_name = {"Darwin": "macos", "Linux": "linux"}.get(system)
        arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x86_64", "amd64": "x86_64"}.get(machine.lower())
        if os_name is None or arch is None:
            return {"ok": False, "error": "native bundles support macOS/Linux arm64 and x86_64 only"}
        host = {"os": os_name, "arch": arch}
        if manifest["platform"] != host:
            return {"ok": False, "error": "bundle platform does not match this host"}
        if not isinstance(manifest["rustc"], str) or not 0 < len(manifest["rustc"]) <= 512:
            return {"ok": False, "error": "invalid compiler metadata"}
        if manifest["source_sha256"] != expected_sources:
            return {"ok": False, "error": "bundle sources do not match this checkout"}
        artifacts = manifest["artifacts"]
        if not isinstance(artifacts, dict) or set(artifacts) != set(bundle._BINARIES):
            return {"ok": False, "error": "invalid bundle artifacts"}
        for name in bundle._BINARIES:
            entry = artifacts[name]
            if not isinstance(entry, dict) or set(entry) != {"bytes", "sha256"}:
                return {"ok": False, "error": "invalid artifact metadata"}
            if (type(entry["bytes"]) is not int or entry["bytes"] <= 0
                    or entry["bytes"] != observed[name]["bytes"]
                    or entry["sha256"] != observed[name]["sha256"]):
                return {"ok": False, "error": "bundle artifact hash or size mismatch"}
        return {"ok": True, "platform": host}

    def test_native_probe_environment_isolates_bundle_operations(self):
        for op in ("native-bundle-validate-manifest", "native-bundle-pack-plan", "native-bundle-install-plan"):
            with patch.dict(os.environ, {"HOME": self.temp.name, "OPENROUTER_API_KEY": "secret"}, clear=True):
                env = _process_environment("--completion-probe", op)
            self.assertEqual({"HOME", "MORU_HOME"}, set(env))
            with patch.dict(os.environ, {"HOME": self.temp.name, "PYTHONPATH": "/evil"}, clear=True):
                self.assertIsNone(_process_environment("--completion-probe", op))

    def test_pack_install_and_validate_dispatch_without_sending_raw_binaries(self):
        seen_ops = []

        def responder(protocol, operation, body):
            self.assertEqual("--completion-probe", protocol)
            self.assertNotIn("RAW-BINARY-PAYLOAD-", repr(body))
            seen_ops.append((operation, set(body)))
            if operation == "native-bundle-pack-plan":
                host = {"os": "macos", "arch": "arm64"} if body["host_system"] == "Darwin" else {"os": "linux", "arch": "x86_64"}
                manifest = {
                    "schema_version": 1, "platform": host, "rustc": body["receipt"]["rustc"],
                    "source_sha256": body["receipt"]["source_sha256"],
                    "artifacts": {
                        bundle._BINARIES[0]: {"bytes": body["receipt"]["bytes"], "sha256": body["receipt"]["sha256"]},
                        bundle._BINARIES[1]: {"bytes": body["receipt"]["launcher"]["bytes"], "sha256": body["receipt"]["launcher"]["sha256"]},
                    },
                }
                return {"ok": True, "manifest": manifest, "manifest_json": json.dumps(manifest, sort_keys=True) + "\n"}
            if operation == "native-bundle-install-plan":
                m = body["manifest"]
                return {"ok": True, "receipt": {
                    "binary": body["binary_paths"][bundle._BINARIES[0]], **m["artifacts"][bundle._BINARIES[0]],
                    "launcher": {"binary": body["binary_paths"][bundle._BINARIES[1]], **m["artifacts"][bundle._BINARIES[1]]},
                    "rustc": m["rustc"], "source_sha256": m["source_sha256"],
                }}
            if operation == "native-bundle-validate-manifest":
                return self._rust_validate_oracle(
                    body["manifest"], body["host_system"], body["host_machine"],
                    body["expected_sources"], body["observed_artifacts"],
                )
            raise AssertionError(f"unexpected operation: {operation}")

        with patch.object(NativeProbe, "request", side_effect=responder):
            manifest = bundle.pack_bundle(self.source, self.archive)
            receipt = bundle.install_bundle(self.target, self.archive)
            bundle._validate_manifest(self.target, manifest, self.payloads)
        self.assertEqual([
            ("native-bundle-pack-plan", {"receipt", "host_system", "host_machine", "expected_sources", "observed_artifacts", "limits"}),
            ("native-bundle-install-plan", {"manifest", "host_system", "host_machine", "expected_sources", "observed_artifacts", "binary_paths"}),
            ("native-bundle-validate-manifest", {"manifest", "host_system", "host_machine", "expected_sources", "observed_artifacts"}),
        ], seen_ops)
        self.assertEqual("rustc 1.85 한글", receipt["rustc"])
        with tarfile.open(self.archive) as archive:
            manifest_bytes = archive.extractfile("manifest.json").read()
        self.assertIn(b"\\ud55c\\uae00", manifest_bytes)

    def test_parity_oracle_matches_python_across_hosts_unicode_and_error_precedence(self):
        sources = bundle._sources(self.source)
        observed = bundle._observed_artifacts(self.payloads)
        for system, machine, expected_host in (
            ("Darwin", "ARM64", {"os": "macos", "arch": "arm64"}),
            ("Darwin", "aarch64", {"os": "macos", "arch": "arm64"}),
            ("Linux", "x86_64", {"os": "linux", "arch": "x86_64"}),
            ("Linux", "AMD64", {"os": "linux", "arch": "x86_64"}),
            ("Windows", "x86_64", None),
            ("Linux", "riscv64", None),
        ):
            manifest = {
                "schema_version": 1, "platform": expected_host or {"os": "linux", "arch": "x86_64"},
                "rustc": "한" * 512, "source_sha256": sources, "artifacts": observed,
            }
            oracle = self._rust_validate_oracle(manifest, system, machine, sources, observed)
            with (self.subTest(system=system, machine=machine),
                  patch("support.native_bundle.platform.system", return_value=system),
                  patch("support.native_bundle.platform.machine", return_value=machine),
                  patch.object(NativeProbe, "request", return_value=None)):
                if oracle["ok"]:
                    bundle._validate_manifest(self.source, manifest, self.payloads)
                else:
                    with self.assertRaisesRegex(ValueError, re.escape(oracle["error"])):
                        bundle._validate_manifest(self.source, manifest, self.payloads)

        base = {"schema_version": 1, "platform": bundle._host(), "rustc": "ok",
                "source_sha256": sources, "artifacts": observed}
        bad_cases = [
            ({**base, "extra": 1}, "invalid manifest fields"),
            ({**base, "schema_version": True}, "unsupported bundle schema"),
            ({**base, "schema_version": 1.0}, "unsupported bundle schema"),
            ({**base, "platform": {"os": "other", "arch": "arm64"}}, "bundle platform does not match this host"),
            ({**base, "rustc": ""}, "invalid compiler metadata"),
            ({**base, "rustc": "한" * 513}, "invalid compiler metadata"),
            ({**base, "source_sha256": {}}, "bundle sources do not match this checkout"),
            ({**base, "artifacts": {}}, "invalid bundle artifacts"),
            ({**base, "artifacts": {**observed, bundle._BINARIES[0]: {"bytes": 1}}}, "invalid artifact metadata"),
            ({**base, "artifacts": {**observed, bundle._BINARIES[0]: {"bytes": True, "sha256": observed[bundle._BINARIES[0]]["sha256"]}}}, "bundle artifact hash or size mismatch"),
        ]
        for bad_manifest, expected_err in bad_cases:
            oracle = self._rust_validate_oracle(bad_manifest, platform.system(), platform.machine(), sources, observed)
            self.assertEqual({"ok": False, "error": expected_err}, oracle)
            with self.subTest(expected_err=expected_err), patch.object(NativeProbe, "request", return_value=None):
                with self.assertRaisesRegex(ValueError, re.escape(expected_err)):
                    bundle._validate_manifest(self.source, bad_manifest, self.payloads)

    def test_forged_and_malformed_native_replies_fail_closed_and_fallback_works(self):
        with patch.object(NativeProbe, "request", return_value=None):
            manifest = bundle.pack_bundle(self.source, self.archive)

        forged_pack = {"ok": True, "manifest": manifest, "manifest_json": "tampered\n"}
        with patch.object(NativeProbe, "request", return_value=forged_pack):
            packed = bundle.pack_bundle(self.source, self.archive)
        self.assertEqual(manifest, packed)
        with tarfile.open(self.archive) as archive:
            self.assertEqual(json.dumps(manifest, sort_keys=True) + "\n",
                             archive.extractfile("manifest.json").read().decode())

        tampered_receipt = {"ok": True, "receipt": {"binary": "/evil/bin", "rustc": "forged"}}
        for bad_reply in (None, {}, {"ok": 1, "receipt": {}}, {"ok": False, "error": "forged"}, tampered_receipt):
            with self.subTest(bad_reply=bad_reply), patch.object(NativeProbe, "request", return_value=bad_reply):
                installed = bundle.install_bundle(self.target, self.archive)
            self.assertEqual(str(self.target.resolve() / ".moru/native/bin" / bundle._BINARIES[0]), installed["binary"])

        bad_manifest = {**manifest, "schema_version": True}
        with patch.object(NativeProbe, "request", return_value={"ok": True, "platform": bundle._host()}):
            with self.assertRaisesRegex(ValueError, "unsupported bundle schema"):
                bundle._validate_manifest(self.target, bad_manifest, self.payloads)

        (self.target / "native/checkout-identity/src/main.rs").write_text("stale\n")
        forged_install = {"ok": True, "receipt": {"binary": "ok"}}
        with patch.object(NativeProbe, "request", return_value=forged_install):
            with self.assertRaisesRegex(ValueError, "bundle sources do not match this checkout"):
                bundle.install_bundle(self.target, self.archive)

    def test_missing_source_tree_preserves_error_precedence_without_probing(self):
        empty_root = self.base / "no-sources"
        empty_root.mkdir()
        with patch.object(NativeProbe, "request", side_effect=AssertionError("unexpected probe")):
            with self.assertRaisesRegex(ValueError, "invalid manifest fields"):
                bundle._validate_manifest(empty_root, {}, self.payloads)
            valid_shape = {
                "schema_version": 1, "platform": bundle._host(), "rustc": "rustc",
                "source_sha256": {}, "artifacts": bundle._observed_artifacts(self.payloads),
            }
            with self.assertRaisesRegex(ValueError, "native source tree is missing"):
                bundle._validate_manifest(empty_root, valid_shape, self.payloads)


if __name__ == "__main__":
    unittest.main()
