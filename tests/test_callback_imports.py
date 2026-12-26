"""A stale Python policy must not undo a native decline, even through runpy."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from support.stable_launcher import _launcher_script_text


CALLBACKS = {
    "claude-continuation-hook": "claude_continuation_hook",
    "claude-prompt-hook": "claude_prompt_hook",
    "claude-stop-gate": "claude_stop_gate",
    "codex-stop-gate": "codex_stop_gate",
    "mailbox-hook": "agent_mailbox_hook",
    "agy-hook": "agy_hook_adapter",
    "grok-hook": "grok_hook_adapter",
    "claude-statusline": "claude_statusline",
    "agy-statusline": "agy_statusline",
    "grok-statusline": "grok_statusline",
}


class CallbackImports(unittest.TestCase):
    def test_adapter_inprocess_entry_uses_checked_loader(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            scripts = root / "scripts"
            scripts.mkdir()
            for marker in (root / "AGENTS.md", root / "index.md", scripts / "workflow.py"):
                marker.touch()
            launcher = root / "moru-hook"
            launcher.write_text(_launcher_script_text(native=True))
            (scripts / "agent_inprocess.py").write_bytes((Path(__file__).resolve().parents[1] /
                                                         "scripts/agent_inprocess.py").read_bytes())
            entry = scripts / "agent-entry.py"
            for alias in ("agy-hook", "grok-hook"):
                (scripts / (CALLBACKS[alias] + ".py")).write_text(
                    "from agent_inprocess import run_hook_script_inprocess\n"
                    "from pathlib import Path\n"
                    "def main():\n"
                    "    path = Path(__file__).with_name('agent-entry.py')\n"
                    "    print(run_hook_script_inprocess(path, [], ''), end='')\n")
                env = dict(PATH=os.environ["PATH"], HOME=str(root), MORU_HOME=str(root),
                           MORU_LAUNCHER_BACKEND="python", PYTHONPYCACHEPREFIX=str(root / alias))
                entry.write_text("def main(): print('allow')\n")
                stamp = entry.stat()
                for value in ("allow", "deny!"):
                    entry.write_text(f"def main(): print('{value}')\n")
                    os.utime(entry, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                    p = subprocess.run(["python3", launcher, alias], cwd=root, input=b"{}",
                                       env=env, capture_output=True, timeout=20)
                    self.assertEqual((0, value.encode() + b"\n", b""), (p.returncode, p.stdout, p.stderr))

    def test_replaced_policy_invalidates_timestamp_and_checked_cache_for_each_alias(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            scripts = root / "scripts"
            support = scripts / "support"
            support.mkdir(parents=True)
            for marker in (root / "AGENTS.md", root / "index.md", scripts / "workflow.py", support / "__init__.py"):
                marker.touch()
            launcher = root / "moru-hook"
            launcher.write_text(_launcher_script_text(native=True))
            env = dict(PATH=os.environ["PATH"], HOME=str(root), MORU_HOME=str(root),
                       MORU_LAUNCHER_BACKEND="python", PYTHONPYCACHEPREFIX=str(root / "cache"))
            for alias, module in CALLBACKS.items():
                with self.subTest(alias=alias):
                    policy = support / (module + "_policy.py")
                    policy.write_text("answer = 'allow'\n")
                    stamp = policy.stat()
                    subprocess.run(["python3", "-c", "import py_compile,sys; py_compile.compile(sys.argv[1], "
                                    "doraise=True, invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)",
                                    str(policy)], env=env, cwd=root, check=True)
                    # Include the second execution via runpy used by argument-taking hooks.
                    (scripts / (module + ".py")).write_text(
                        "import sys, os\n"
                        "def watch(event, args):\n"
                        "    if event == 'compile' and args[1] == __file__: raise RuntimeError('recompiled')\n"
                        "if __name__ != '__main__' and os.environ.get('WARM'): sys.addaudithook(watch)\n"
                        f"from support.{module}_policy import answer\n"
                        "def main(argv): print(answer)\n"
                        "if __name__ == '__main__': raise SystemExit(main(sys.argv))\n")
                    for index, value in enumerate(("deny!", "block", "block")):
                        policy.write_text(f"answer = '{value}'\n")
                        os.utime(policy, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                        self.assertEqual(stamp.st_size, policy.stat().st_size)
                        self.assertEqual(stamp.st_mtime_ns, policy.stat().st_mtime_ns)
                        cmd = ["python3", "-c", f"from support.{module}_policy import answer; print(answer)"]
                        if value == "deny!":
                            old = subprocess.check_output(cmd, cwd=scripts, env=env)
                            self.assertEqual(b"allow\n", old)
                        p = subprocess.run(["python3", launcher, alias], cwd=root, input=b"{}",
                                           env={**env, "WARM": str(index) if index else ""}, capture_output=True, timeout=20)
                        self.assertEqual((0, value.encode() + b"\n", b""), (p.returncode, p.stdout, p.stderr))
