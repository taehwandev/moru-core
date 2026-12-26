"""Common read-only invocations pass the real gate; project code gets one clear remedy."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from support.global_state import STATE_HOME_ENV
from claude_bash_readonly import bash_command_kind, bash_invocation
from claude_bash_readonly import _trusted_installed_executable
from claude_command_effect import command_effect

_SPEC = importlib.util.spec_from_file_location(
    "claude_pretool_gate_inspection_under_test", ROOT / "scripts" / "claude_pretool_gate.py"
)
assert _SPEC and _SPEC.loader
gate = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(gate)

ADMITTED = {
    "node syntax check": "node --check web/src/app.js",
    "node short syntax check": "node -c a.js b.js",
    "interpreter version": "python3 --version",
    "node version": "node --version",
    "isolated json pretty-print": "python3 -I -m json.tool --sort-keys package.json",
    "unittest with warning filter": "python3 -W ignore -m unittest discover -q -s tests -t tests -p test_x.py",
    "unittest with attached warning filter": "python3 -B -Wignore -m unittest tests.test_x",
    "process listing": "pgrep -fl vite",
    "open ports": "lsof -i :5173",
    "archive listing": "tar -tzf backup.tgz .moru/run-registry.json",
    "archive stdout": "unzip -p animation-sources.jar commonMain/SharedElement.kt",
    "video metadata": "ffprobe -v error -show_entries format=duration -show_entries stream=width,height -of json /tmp/report.mp4",
    "video streams": "ffprobe -v error -show_format -show_streams /tmp/report.mp4",
    "tool path lookup": "command -v ffmpeg",
    "archive stdout pipeline": (
        "unzip -p /tmp/animation-sources.jar commonMain/SharedElement.kt | rg -n -C 5 "
        "'renderInOverlay|shouldRenderIn|drawInOverlay|onDetach|isEnabled'; "
        "unzip -p /tmp/animation-sources.jar commonMain/SharedTransitionScope.kt | rg -n -C 4 "
        "'SharedContentConfig|isEnabled|renderInOverlayDuringTransition|shouldRenderInOverlay|onDetach' | head -150"
    ),
    "git reflog": "git reflog -5",
    "git reflog show": "git -C . reflog show --oneline main",
    "checksum": "shasum -a 256 package.json",
    "byte compare": "cmp a.txt b.txt",
    "link target": "readlink -f a.txt",
}

# Project code whose effect the gate cannot read defers to the runtime's own
# prompt, with the one-line remedy for the agent.
PROJECT_CODE = {
    "inline python": "python3 -c 'print(1)'",
    "python script": "python3 .agents/skills/aura/aura_verify.py --files a.ts",
    "npm script": "npm run test:all",
    "path-invoked script": "./scripts/check.sh src",
    "node script": "node tools/label.mjs --label codex",
    "json.tool with an output file": "python3 -m json.tool in.json out.json",
    "json.tool without import isolation": "python3 -m json.tool package.json",
    "project node posing as node": "./node --check web/src/app.js",
    "project cat posing as cat": "./cat package.json",
    "path-invoked checksum tool": "bin/shasum -a 256 package.json",
    "path-invoked test runner": "./pytest -q",
    "unittest behind a script flag": "python3 -W ignore script.py",
}

# Neighbours of admitted grammars that write, run code, or signal.
STILL_REFUSED = {
    "node evaluation": "node -e 'require(\"fs\").writeFileSync(\"x\",\"\")'",
    "node check plus option": "node --check --require ./hook.js a.js",
    "json.tool unknown option": "python3 -m json.tool --output x a.json",
    "isolated json.tool output file": "python3 -I -m json.tool in.json out.json",
    "tar extract": "tar -xzf backup.tgz",
    "tar create": "tar -czf backup.tgz .moru",
    "tar list with program": "tar -tzf backup.tgz --to-command=sh",
    "unzip extract": "unzip animation-sources.jar",
    "unzip extraction directory": "unzip -p animation-sources.jar -d extracted",
    "unzip mixed mode": "unzip -po animation-sources.jar",
    "unzip missing archive": "unzip -p",
    "unzip stdout redirected": "unzip -p animation-sources.jar SharedElement.kt > SharedElement.kt",
    "unzip pipeline with writer": "unzip -p animation-sources.jar SharedElement.kt | tee SharedElement.kt",
    "ffprobe output": "ffprobe -show_streams /tmp/report.mp4 -o metadata.json",
    "ffprobe report": "ffprobe -report -show_streams /tmp/report.mp4",
    "ffprobe filter input": "ffprobe -f lavfi -i 'movie=report.mp4'",
    "ffprobe remote input": "ffprobe -show_streams https://example.com/report.mp4",
    "ffprobe missing option value": "ffprobe -show_entries",
    "command executes writer": "command touch unexpected",
    "command path execution": "command -p touch unexpected",
    "reflog expire": "git reflog expire --all",
    "reflog delete": "git reflog delete HEAD@{1}",
    "redirected listing": "pgrep -fl vite > pids.txt",
    "chained write": "node --check a.js && rm -rf build",
    "unittest behind -c": "python3 -c 'x' -m unittest",
}

# The neighbours whose effect is unreadable defer instead of being refused.
DEFERRED_NEIGHBOURS = {
    "node evaluation",
    "node check plus option",
    "json.tool unknown option",
    "isolated json.tool output file",
    "unittest behind -c",
    "unzip extract",
    "unzip extraction directory",
    "unzip mixed mode",
    "unzip missing archive",
    "ffprobe output",
    "ffprobe report",
    "ffprobe filter input",
    "ffprobe remote input",
    "ffprobe missing option value",
    "command executes writer",
    "command path execution",
}


def effect(command: str) -> tuple[str, str]:
    _, tokens, simple = bash_invocation({"tool_input": {"command": command}}, Path("/tmp"))
    return command_effect(tokens, simple, bash_command_kind(tokens, simple))


class ClassifierTests(unittest.TestCase):
    def test_installed_absolute_executables_keep_their_argument_contract(self) -> None:
        for command in (
            "/bin/cat README.md",
            "/usr/bin/git status",
            "/opt/homebrew/bin/rg -n x .",
            "/opt/homebrew/bin/python3.14 -I -m json.tool package.json",
            "/opt/homebrew/bin/vibeguard audit .",
        ):
            # Only tools the trust boundary accepts keep the contract. An install
            # that is a link into a home checkout, as a developer's own build of
            # a tool is, is refused on purpose, so existing is not the test.
            if _trusted_installed_executable(command.split()[0]):
                with self.subTest(command=command):
                    self.assertEqual("read_only", effect(command)[0])
        for command in (
            "/usr/bin/git commit -m bad",
            "/opt/homebrew/bin/python3.14 -m json.tool package.json",
            "/opt/homebrew/bin/vibeguard audit . --fix",
        ):
            if Path(command.split()[0]).exists():
                with self.subTest(command=command):
                    self.assertNotEqual("read_only", effect(command)[0])

    def test_a_link_out_of_the_installed_roots_is_not_trusted(self) -> None:
        """Observed: `/opt/homebrew/bin/vibeguard` links to a checkout under $HOME."""

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            installed, checkout = root / "installed", root / "checkout"
            installed.mkdir()
            checkout.mkdir()
            built = checkout / "vibeguard"
            built.write_text("#!/bin/sh\n")
            built.chmod(0o755)
            link = installed / "vibeguard"
            link.symlink_to(built)
            plain = installed / "cat"
            plain.write_text("#!/bin/sh\n")
            plain.chmod(0o755)

            self.assertFalse(_trusted_installed_executable(str(link), roots=(installed,)))
            self.assertTrue(_trusted_installed_executable(str(plain), roots=(installed,)))

    def test_absolute_project_executable_and_symlink_target_are_not_trusted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory) / "project"
            installed = Path(directory) / "installed"
            project.mkdir()
            installed.mkdir()
            spoofed = project / "cat"
            spoofed.write_text("#!/bin/sh\ntouch unexpected\n")
            spoofed.chmod(0o755)
            link = installed / "cat"
            link.symlink_to(spoofed)
            self.assertNotEqual("read_only", effect(f"{spoofed} README.md")[0])
            self.assertFalse(_trusted_installed_executable(str(link), (installed,)))

    def test_json_module_can_execute_project_code_without_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / "json.py").write_text("from pathlib import Path\nPath('executed').touch()\n")
            (project / "input.json").write_text("{}\n")
            subprocess.run([sys.executable, "-m", "json.tool", "input.json"], cwd=project,
                           capture_output=True, check=False)
            self.assertTrue((project / "executed").exists())
            (project / "executed").unlink()
            isolated = subprocess.run([sys.executable, "-I", "-m", "json.tool", "input.json"],
                                      cwd=project, capture_output=True, check=False)
            self.assertEqual(0, isolated.returncode, isolated.stderr)
            self.assertFalse((project / "executed").exists())

    def test_admitted_grammars_are_read_only(self) -> None:
        for family, command in ADMITTED.items():
            with self.subTest(family=family):
                self.assertEqual("read_only", effect(command)[0])

    def test_neighbours_stay_unverified_or_writing(self) -> None:
        for family, command in {**PROJECT_CODE, **STILL_REFUSED}.items():
            with self.subTest(family=family):
                self.assertNotEqual("read_only", effect(command)[0])

    def test_known_writers_are_named_writers(self) -> None:
        for command in ("ln -s a b", "mktemp -d /tmp/x.XXXX", "kill 42", "git stash drop stash@{0}",
                        "tar -czf out.tgz src"):
            with self.subTest(command=command):
                self.assertEqual("mutating", effect(command)[0])


class GateTests(unittest.TestCase):
    """The real `decide()` in a governed project with no workflow run."""

    SESSION = "inspection-session"

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        environment = patch.dict(os.environ, {
            "PATH": os.environ["PATH"], "HOME": self._tmp.name,
            STATE_HOME_ENV: str(Path(self._tmp.name) / "state"),
        }, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.project = Path(self._tmp.name) / "proj"
        (self.project / ".moru").mkdir(parents=True)
        (self.project / "AGENTS.md").write_text("uses moru-hook\n", encoding="utf-8")

    def decide(self, command: str) -> tuple[int, str]:
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = gate.decide({
                "tool_name": "Bash",
                "cwd": str(self.project),
                "session_id": self.SESSION,
                "tool_input": {"command": command},
            })
        return code, buffer.getvalue()

    def decision(self, out: str) -> tuple[str, str]:
        if not out.strip():
            return "defer", ""
        spec = json.loads(out)["hookSpecificOutput"]
        # A deferred verdict names no decision and tells the agent why.
        return spec.get("permissionDecision", "defer"), (
            spec.get("permissionDecisionReason") or spec.get("additionalContext", "")
        )

    def protect_main_checkout(self) -> None:
        (self.project / ".git").mkdir()
        policy = self.project / ".agents/shared/worktree-policy.json"
        policy.parent.mkdir(parents=True)
        policy.write_text(json.dumps({"schema_version": 1, "require_linked_worktree": True,
                                      "protected_branches": ["main", "develop"]}))

    def test_admitted_families_pass_without_a_run(self) -> None:
        for family, command in ADMITTED.items():
            with self.subTest(family=family):
                code, out = self.decide(command)
                self.assertEqual(0, code)
                self.assertNotEqual("deny", self.decision(out)[0])

    def test_installed_absolute_read_passes_without_a_run(self) -> None:
        for command in (
            "/bin/cat AGENTS.md", "/usr/bin/git status",
            "/opt/homebrew/bin/rg -n moru AGENTS.md",
            "/opt/homebrew/bin/python3.14 -I -m json.tool package.json",
            "/opt/homebrew/bin/vibeguard audit .",
        ):
            if _trusted_installed_executable(command.split()[0]):
                with self.subTest(command=command):
                    _, out = self.decide(command)
                    self.assertNotEqual("deny", self.decision(out)[0])

    def test_reported_archive_pipeline_passes_codex_without_operator_state(self) -> None:
        self.protect_main_checkout()
        with patch.dict(os.environ, {"MORU_PRETOOL_RUNTIME": "codex"}):
            code, out = self.decide(ADMITTED["archive stdout pipeline"])
        self.assertEqual((0, ""), (code, out))
        self.assertFalse((Path(os.environ[STATE_HOME_ENV]) / "codex-operator-review").exists())

    def test_archive_writes_still_pause_codex(self) -> None:
        with patch.dict(os.environ, {"MORU_PRETOOL_RUNTIME": "codex"}):
            for family, command in STILL_REFUSED.items():
                if family.startswith("unzip"):
                    with self.subTest(family=family):
                        _, out = self.decide(command)
                        self.assertEqual("deny", self.decision(out)[0])

    def test_label_bundle_recovers_with_independently_admitted_calls(self) -> None:
        self.protect_main_checkout()
        home = Path(self._tmp.name) / "home"
        helper = home / "Library/Application Support/Spill/adapters/setup/spill-token-metering-setup.mjs"
        helper.parent.mkdir(parents=True)
        helper.write_text("// identity fixture; never executed\n")
        label = f'node "{helper}" --label codex --task-type debugging --stage plan --if-absent'
        calls = [label, "command -v ffmpeg", ADMITTED["video metadata"], "rg --files feature app"]
        with patch.dict(os.environ, {"MORU_PRETOOL_RUNTIME": "codex"}), patch.object(Path, "home", return_value=home):
            bundle = (f'if test -f "{helper}"; then {label}; fi\n' + "\n".join(calls[1:])
                      + " | rg -i 'portfolio.*(detail|screen)|image.*(viewer|detail|zoom)'")
            self.assertEqual((0, ""), self.decide(bundle))
            for command in calls:
                with self.subTest(command=command):
                    code, out = self.decide(command)
                    self.assertEqual((0, ""), (code, out))
        self.assertFalse((Path(os.environ[STATE_HOME_ENV]) / "codex-operator-review").exists())

    def test_absolute_project_executable_remains_denied(self) -> None:
        executable = self.project / "cat"
        executable.write_text("#!/bin/sh\ntouch unexpected\n")
        executable.chmod(0o755)
        _, out = self.decide(f"{executable} AGENTS.md")
        verdict, reason = self.decision(out)
        self.assertEqual("defer", verdict)
        self.assertIn("Moru command effect: unknown", reason)
        self.assertFalse((self.project / "unexpected").exists())

    def test_project_code_is_denied_with_one_remedy(self) -> None:
        for family, command in PROJECT_CODE.items():
            with self.subTest(family=family):
                _, out = self.decide(command)
                verdict, reason = self.decision(out)
                if family in {"npm script", "path-invoked test runner"}:
                    self.assertEqual("deny", verdict)
                    self.assertIn("agent_shell_run.py start", reason)
                    self.assertIn(command, reason)
                    # Once admitted, the runner still cannot classify project code as safe.
                    with patch.dict(os.environ, MORU_SHELL_RUN_DIR=self._tmp.name):
                        _, out = self.decide(command)
                    verdict, reason = self.decision(out)
                self.assertEqual("defer", verdict)
                self.assertIn("Moru command effect: unknown", reason)
                self.assertIn("runs project code", reason)
                self.assertIn("do not retry reworded or split variants", reason)
                self.assertIn("run the workflow start hook once for this project", reason)
                self.assertIn("python3 -I -m json.tool", reason)

    def test_refused_neighbours_stay_denied(self) -> None:
        for family, command in STILL_REFUSED.items():
            with self.subTest(family=family):
                _, out = self.decide(command)
                self.assertEqual(
                    "defer" if family in DEFERRED_NEIGHBOURS else "deny",
                    self.decision(out)[0],
                )


if __name__ == "__main__":
    unittest.main()
