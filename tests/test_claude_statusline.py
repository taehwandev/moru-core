"""Claude Code's own end of the status line: how it is installed and invoked.

What the line is made of is shared with Antigravity and tested once, in
`test_statusline.py`. What is tested here is the part that is Claude's alone.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

class ExplicitEncodingTests(unittest.TestCase):
    def test_ambiguity_order_and_option_separator(self):
        for script in ("agy_statusline.py", "claude_statusline.py"):
            def run(*args):
                return subprocess.run(
                    [sys.executable, str(ROOT / "scripts" / script), *args],
                    input=b"", capture_output=True, timeout=10,
                    env={"COLUMNS": "80", "LC_ALL": "C", "NO_COLOR": "1"},
                )

            with self.subTest(script=script):
                ambiguous = run("--=first", "--=second")
                self.assertEqual((2, b""), (ambiguous.returncode, ambiguous.stdout))
                self.assertIn(b"ambiguous option: --=first could match --help, --chain", ambiguous.stderr)
                help_result = run("--help", "--", "--=first")
                self.assertEqual((0, b""), (help_result.returncode, help_result.stderr))
                self.assertIn(b"Render the Moru status line", help_result.stdout)
                # Python's parser either pre-scans all options or resolves
                # them in order. Never mix output from the two branches.
                both = run("--help", "--=first", "--=second")
                self.assertIn((both.returncode, both.stdout, both.stderr), (
                    (0, help_result.stdout, b""), (2, b"", ambiguous.stderr),
                ))

    def test_both_parsers_resolve_errors_and_help_before_running_a_chain(self):
        with tempfile.TemporaryDirectory() as temporary:
            marker = Path(temporary) / "unexpected"
            chain = f"--chain=printf ran > {shlex.quote(str(marker))}"
            missing = "argument --chain: expected one argument"
            for script in ("agy_statusline.py", "claude_statusline.py"):
                usage = f"usage: {script} [-h] [--chain CHAIN]\n"
                for args, error in (
                    ([chain, "--he", "--chain"], ""),
                    (["--unknown", chain, "-h"], ""),
                    ([chain, "--c", "--help"], missing),
                    ([chain, "--chain", "--other"], missing),
                    ([chain, "--cha", "--c=printf ignored"], missing),
                    ([chain, "--cha"], missing),
                    (["--bad", chain, "tail", "--other"], "unrecognized arguments: --bad tail --other"),
                ):
                    with self.subTest(script=script, args=args):
                        result = subprocess.run([sys.executable, str(ROOT / "scripts" / script), *args],
                            input=b'{"model":"unused"}', capture_output=True, timeout=10,
                            env={"COLUMNS": "80", "LC_ALL": "C", "NO_COLOR": "1"})
                        self.assertFalse(marker.exists())
                        if error:
                            self.assertEqual((2, b"", (usage + f"{script}: error: {error}\n").encode()),
                                             (result.returncode, result.stdout, result.stderr))
                        else:
                            self.assertEqual((0, b""), (result.returncode, result.stderr))
                            self.assertTrue(result.stdout.startswith(usage.encode()))

    def test_standalone_help_and_errors(self):
        for script in ("agy_statusline.py", "claude_statusline.py"):
            usage = f"usage: {script} [-h] [--chain CHAIN]\n"
            for flag, error in (("--he", ""), ("--cha", "argument --chain: expected one argument"),
                                ("--invalid", "unrecognized arguments: --invalid")):
                result = subprocess.run(
                    [sys.executable, str(ROOT / "scripts" / script), flag],
                    input=b'{"model":"must-not-print"}', capture_output=True, timeout=10,
                    env={"COLUMNS": "80", "LC_ALL": "C", "NO_COLOR": "1"},
                )
                if error:
                    self.assertEqual((2, b"", (usage + f"{script}: error: {error}\n").encode()),
                                     (result.returncode, result.stdout, result.stderr))
                else:
                    self.assertEqual((0, b""), (result.returncode, result.stderr))
                    self.assertTrue(result.stdout.startswith(usage.encode()))
                    self.assertTrue(result.stdout.endswith(
                        b"it is\n                 given the same payload and its output is kept\n"))

    def test_chain_receives_raw_input_and_keeps_nonzero_stdout(self):
        payload = '{\r\n"marker": "한글",\r\r\n"n": 5\n}\r'.encode()
        for script in ("agy_statusline.py", "claude_statusline.py"):
            for raw in (b"", payload):
                with self.subTest(script=script, raw=raw), tempfile.TemporaryDirectory() as tmp:
                    received = Path(tmp) / "received"
                    chain = f"/bin/cat > {shlex.quote(str(received))}; printf 'a\\r\\nb\\r\\r\\nc'; exit 9"
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "scripts" / script), "--chain", chain],
                        input=raw, env={"NO_COLOR": "1", "PYTHONUTF8": "1"},
                        capture_output=True, timeout=10, check=True,
                    )
                    # Capture before subprocess text mode can hide a CRLF mismatch.
                    self.assertEqual(raw, received.read_bytes())
                    self.assertEqual((b"a\nb\n\nc", b""), (result.stdout, result.stderr))

    def test_invalid_chain_output_never_replays_the_command(self):
        for script in ("agy_statusline.py", "claude_statusline.py"):
            for stream in ("", " >&2"):
                with self.subTest(script=script, stream=stream), tempfile.TemporaryDirectory() as tmp:
                    calls = Path(tmp) / "calls"
                    chain = f"printf x >> {shlex.quote(str(calls))}; printf '\\377'{stream}"
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "scripts" / script), "--chain", chain],
                        input=b'{"model":"unused"}', env={"NO_COLOR": "1", "PYTHONUTF8": "1"},
                        capture_output=True, timeout=10,
                    )
                    self.assertEqual((1, b"", b"x"), (result.returncode, result.stdout, calls.read_bytes()))

    def test_local_stream_profiles(self):
        for script in ("agy_statusline.py", "claude_statusline.py"):
            for encoding in ("UTF8", "UTF_8:strict", "UTF-8", "utf-8:strict", "ascii:ignore",
                             "utf8:ignore", "UTF-8:replace", "utf_8:surrogateescape", "utf8:backslashreplace"):
                with self.subTest(script=script, encoding=encoding):
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "scripts" / script)],
                        input=json.dumps({"model": "한글"}).encode(),
                        env={"NO_COLOR": "1", "PYTHONIOENCODING": encoding},
                        capture_output=True, timeout=10, check=True,
                    )
                    self.assertEqual(b"" if encoding == "ascii:ignore" else "한글".encode(), result.stdout)

    def test_invalid_bytes_depend_on_the_python_error_policy(self):
        for script in ("agy_statusline.py", "claude_statusline.py"):
            for policy, expected in (("ignore", "a�b".encode()), ("replace", "a��b�".encode()),
                                     ("strict", b""), ("backslashreplace", b"")):
                result = subprocess.run(
                    [sys.executable, str(ROOT / "scripts" / script)], input=b'{"model":"a\xef\xbf\xbd\xe2\x82b\xff"}',
                    env={"NO_COLOR": "1", "PYTHONIOENCODING": "utf8:" + policy},
                    capture_output=True, timeout=10, check=True,
                )
                self.assertEqual(expected, result.stdout)

    def test_backslash_replacement_after_literal_escape(self):
        for script in ("agy_statusline.py", "claude_statusline.py"):
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / script)], input=b'{"model":"a\\\xff"}',
                env={"NO_COLOR": "1", "PYTHONIOENCODING": "utf8:backslashreplace"},
                capture_output=True, timeout=10, check=True,
            )
            self.assertEqual(br"a\xff", result.stdout)


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from support.claude_setup import _STATUSLINE_MARKER, _merge_claude_statusline
from support.setup_config_files import _status_marker, read_json

RENDERER = ROOT / "scripts" / "claude_statusline.py"
ALIAS = "claude-statusline"
SCRIPT = "claude_statusline.py"
MERGE = staticmethod(_merge_claude_statusline)


def _render(payload: object, *arguments: str) -> tuple[int, str]:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    done = subprocess.run(
        [sys.executable, str(RENDERER), *arguments],
        input=text,
        capture_output=True,
        text=True,
        timeout=30,
        env={"PATH": "/usr/bin:/bin", "NO_COLOR": "1"},
    )
    return done.returncode, done.stdout


class EntryPointTests(unittest.TestCase):
    def test_the_script_draws_the_line_for_a_payload_on_stdin(self) -> None:
        # The renderer is reached as a program, not as an import, so the wiring
        # from stdin through to stdout is its own thing to check.
        code, out = _render({
            "cwd": "/nowhere",
            "rate_limits": {"five_hour": {"used_percentage": 65}},
        })

        self.assertEqual(0, code)
        self.assertEqual("/nowhere \u00b7 5h \u2588\u2588\u258a\u2591\u2591\u2591\u2591\u2591  35%", out)

    def test_it_never_fails_on_input_it_cannot_read(self) -> None:
        for payload in ("not json", "", "[]"):
            with self.subTest(payload=payload):
                code, out = _render(payload)
                self.assertEqual(0, code)
                self.assertEqual("", out)

    def test_the_chain_argument_reaches_the_renderer(self) -> None:
        code, out = _render({"cwd": "/nowhere"}, "--chain", "echo theirs")

        self.assertEqual(0, code)
        self.assertEqual("/nowhere  theirs", out)


class LauncherTests(unittest.TestCase):
    def test_the_renderer_is_reachable_through_the_stable_launcher(self) -> None:
        # The installed status-line entry names the alias, not a path, so the
        # launcher it is written into has to know that alias or every draw is a
        # soft failure.
        from support.stable_launcher import _launcher_script_text

        self.assertIn(f'"{ALIAS}": "{SCRIPT}"', _launcher_script_text())
        self.assertTrue(RENDERER.exists())


class InstallTests(unittest.TestCase):
    MANAGED = f"{_STATUSLINE_MARKER} '/moru/bin/moru-hook' claude-statusline"

    def _settings(self, root: Path, statusline: object | None) -> Path:
        target = root / "settings.json"
        config: dict = {"model": "opus"}
        if statusline is not None:
            config["statusLine"] = statusline
        target.write_text(json.dumps(config), encoding="utf-8")
        return target

    def test_an_empty_slot_is_filled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = self._settings(Path(tmp), None)

            self.assertEqual("installed", _merge_claude_statusline(target, "moru statusline", False))

            config = read_json(target)
            self.assertEqual(
                {"type": "command", "command": "moru statusline"}, config["statusLine"]
            )
            self.assertEqual("opus", config["model"])

    def test_another_tools_status_line_is_kept_and_chained(self) -> None:
        # Taking this slot would silently switch off whatever meter or terminal
        # integration was using it.
        with tempfile.TemporaryDirectory() as tmp:
            target = self._settings(
                Path(tmp), {"type": "command", "command": "node spill.mjs --chain 'orca.sh'"}
            )

            self.assertEqual("installed", _merge_claude_statusline(target, "moru statusline", False))

            self.assertEqual(
                "moru statusline --chain 'node spill.mjs --chain '\\''orca.sh'\\'''",
                read_json(target)["statusLine"]["command"],
            )

    def test_a_command_that_merely_mentions_the_alias_is_not_ours(self) -> None:
        # The terminal integration already in this slot chains a script called
        # `claude-statusline.sh`. Recognising a managed entry by the alias
        # matched it and dropped the meter in front of it -- the exact eviction
        # the chain exists to prevent.
        with tempfile.TemporaryDirectory() as tmp:
            theirs = "node spill.mjs --chain '/home/me/.orca/claude-statusline.sh'"
            target = self._settings(Path(tmp), {"type": "command", "command": theirs})

            _merge_claude_statusline(target, self.MANAGED, False)

            self.assertIn("spill.mjs", read_json(target)["statusLine"]["command"])

    def test_reinstalling_does_not_nest_a_second_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = self._settings(
                Path(tmp), {"type": "command", "command": "node spill.mjs"}
            )
            _merge_claude_statusline(target, self.MANAGED, False)
            first = read_json(target)["statusLine"]["command"]

            self.assertEqual("ok", _merge_claude_statusline(target, self.MANAGED, False))
            self.assertEqual(first, read_json(target)["statusLine"]["command"])
            self.assertEqual(1, first.count("--chain"))

    def test_a_moved_installation_is_repaired_without_losing_the_chain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = self._settings(
                Path(tmp),
                {
                    "type": "command",
                    "command": f"{_STATUSLINE_MARKER} '/old/moru' claude-statusline"
                    " --chain 'node spill.mjs'",
                },
            )

            self.assertEqual("installed", _merge_claude_statusline(target, self.MANAGED, False))

            self.assertEqual(
                f"{self.MANAGED} --chain 'node spill.mjs'",
                read_json(target)["statusLine"]["command"],
            )

    def test_a_dry_run_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = self._settings(Path(tmp), None)

            self.assertEqual(
                "would_update", _merge_claude_statusline(target, "moru statusline", True)
            )
            self.assertNotIn("statusLine", read_json(target))

    def test_an_entry_already_in_place_does_not_report_as_missing(self) -> None:
        # The report reads these words literally and prints anything it does
        # not recognise as MISSING. Returning "unchanged" for a correct entry
        # therefore told the operator to reinstall it, on every check.
        with tempfile.TemporaryDirectory() as tmp:
            target = self._settings(Path(tmp), None)
            _merge_claude_statusline(target, self.MANAGED, False)

            for dry_run in (False, True):
                with self.subTest(dry_run=dry_run):
                    status = _merge_claude_statusline(target, self.MANAGED, dry_run)
                    self.assertEqual("OK", _status_marker(status), status)

    def test_every_status_this_merger_returns_is_one_the_report_knows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = self._settings(Path(tmp), None)
            statuses = {
                _merge_claude_statusline(target, self.MANAGED, True),
                _merge_claude_statusline(target, self.MANAGED, False),
                _merge_claude_statusline(target, self.MANAGED, False),
            }

            for status in statuses:
                with self.subTest(status=status):
                    self.assertNotEqual("MISSING", _status_marker(status))


if __name__ == "__main__":
    unittest.main()
