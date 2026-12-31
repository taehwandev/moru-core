"""Text a command only carries is not a command; text it runs still is."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from claude_heredoc_bodies import split_heredocs  # noqa: E402
from claude_pretool_publication import open_run_publication_hold  # noqa: E402
from claude_process_guard import unsafe_termination  # noqa: E402

PROSE = "Rules: never run pkill -f worker, and git push needs approval."


class SplitHeredocsTests(unittest.TestCase):
    def test_carried_text_and_interpreter_code_are_told_apart(self) -> None:
        self.assertEqual(("cat  ", []), split_heredocs("cat <<'E'\ngit push\nE"))
        self.assertEqual(("python3 -  ", ["print(1)"]), split_heredocs("python3 - <<'E'\nprint(1)\nE"))

    def test_text_that_could_run_is_not_set_aside(self) -> None:
        for command in (
            "bash <<'E'\ngit push\nE",
            "cat <<'E' | sh\ngit push\nE",
            "cat <<'E' | sudo tee x\ngit push\nE",
            "B=$(cat <<'E'\ngit push\nE\n)\neval \"$B\"",
            "B=$(cat <<'E'\ngit push\nE\n)\n$B",
            "cat > x <<'E'\ngit push\nE\n. x",
            "cat > x <<'E'\ngit push\nE\nzsh x",
            "cat <<E\n$(git push)\nE",
            "cat <<E\n`git push`\nE",
            "cat <<'E'\ngit push",
            "ssh host <<'E'\ngit push\nE",
        ):
            with self.subTest(command=command):
                self.assertIsNone(split_heredocs(command))


class ProcessGuardTextTests(unittest.TestCase):
    def test_a_description_of_the_rule_is_not_a_signal(self) -> None:
        for command in (
            f"cat <<'E'\n{PROSE}\nE",
            f"B=$(cat <<'E'\n{PROSE}\nE\n)\nprintf '%s' \"$B\" | python3 send.py",
        ):
            with self.subTest(command=command):
                self.assertFalse(unsafe_termination(command))

    def test_a_signal_that_runs_is_still_refused(self) -> None:
        for command in (
            "pkill -f worker",
            f"cat <<'E'\n{PROSE}\nE\npkill -f worker",
            "bash <<'E'\npkill -f worker\nE",
            "cat <<'E' | sh\npkill -f worker\nE",
            "cat <<E\n$(pkill -f worker)\nE",
            "python3 - <<'E'\nimport os\nos.system('x'); pkill -f worker\nE",
            # The shell ends each of these texts earlier than a careless reader.
            "cat <<'E'\nx\\\nE\npkill -f worker\nE",
            "cat <<<E\npkill -f worker\nE",
            "echo \"\ncat <<'E'\n\"\npkill -f worker\nE\n\"",
            "true # cat <<'E'\npkill -f worker\nE",
        ):
            with self.subTest(command=command):
                self.assertTrue(unsafe_termination(command))


class OpenRunReleaseTests(unittest.TestCase):
    def test_publishing_words_in_data_do_not_hold(self) -> None:
        for command in (
            "python3 - <<'E'\nprint('release notes, upload, tag')\nE",
            'for f in a b; do grep -n "release" "$f"; done',
            "for r in 1 2; do (gh run view $r | tail -3); done",
            "for f in a b; do echo $f merge; done",
            "R=/x/git/app; (git -C $R log -3 --format=%s; echo release)",
            "U=/opt/Unity; ($U -quit); echo release",
            "(python3 ~/git/core/scripts/agent_shell_run.py wait --id $R); echo push",
            "git ls-files | grep release | xargs git diff | (head -3)",
            f"cat <<'E'\n{PROSE}\nE",
        ):
            with self.subTest(command=command):
                self.assertEqual("", open_run_publication_hold(command))

    def test_hidden_publication_stays_held(self) -> None:
        for command in (
            "(python3 - <<'E'\nimport subprocess\nsubprocess.run(['git', 'push', 'origin', 'main'])\nE\n)",
            "(node - <<'E'\nrequire('child_process').execSync('npm publish')\nE\n)",
            "(python3 - <<'E'\nimport shutil  # release\nshutil.rmtree('x')\nE\n)",
            "bash <<'E'\ngit push\nE",
            "for r in a b; do (git push $r main); done",
            "for r in a b; do (git \\\npush $r main); done",
            "for r in a; do (g'i't push origin); done",
            "for t in v1; do (gh release create $t); done",
            "(npm run deploy)",
            "(./scripts/release.sh)",
            "for x in a; do $cmd push; done",
            "C='git push'; ($C origin main)",
            "C=ls; C=$(cat x); ($C push)",
            "for C in git; do ($C push); done; C=ls",
            "R=/x; (git -C $R push)",
            "(git -C $R $action); echo push",
            "(/usr/bin/git push)",
            "(python3 scripts/agent_shell_run.py run -- $cmd push)",
            "git tag | xargs -n1 git push origin",
            "true\n(true); $cmd push",
            "B=$(cat <<'E'\ngit push\nE\n)\neval \"$B\"",
        ):
            with self.subTest(command=command):
                self.assertTrue(open_run_publication_hold(command))


if __name__ == "__main__":
    unittest.main()
