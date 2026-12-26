"""Only answer_first affects the Claude hook's warm advisory bytes."""
import itertools
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from workflow_request import classify_request
from test_native_prompt_history import history
from test_native_prompt_submit import PromptFixture, SESSION


def corpus():
    cues = ("?", "언제", "무엇", "뭐", "어떻게", "왜", "어디", "어느", "누가", "인가", "맞아",
            "거야", "건가", "나요", "합니까", "할까", "What", "WHEN", "where", "why", "how", "which",
            "who", "should", "do\ti", "does", "is", "are", "can\x1cI")
    for cue, ending in itertools.product(cues, ("", " 적용", " explain", "  부탁해", " Please")):
        yield f" {cue}  demo{ending} "
    for action in ("can you", "could YOU", "would\nyou", "go ahead and", "해주세요", "해줄래",
                   "바꿔줘", "고쳐줘", "넣어줘", "담아줘", "작성하자", "정리하자", "만들어줘",
                   "해보자", "진행해줘", "파악좀", "설명", "다시 쓰하자", "다시\t작성하자"):
        yield f"예제 {action}?"
    for left, right in itertools.product(("", " ", "\x1f"), ("", "  ", "\u00a0")):
        yield f"이거 맞아? 작성{left}다시{right}하자"
    yield from ("What이야", "Can I도", "what_if", "can you", "do we", "can It", "my.is", "who2",
                "설정why", "what설정", "설정_why", "표시는 ‘what’", "WHY이래", "explain이건 왜?",
                "How-to", "why2인가", "잘돼?\x00", "ㄱwhy", "howㄱ", "my_please?", "please_why?",
                "why🙂?", "sí?", "中why", "can I中", "WHY•", "why日本語", "why—ok", "거야…?",
                "whý", "is it?", "문자열 Can I", "🎉 왜?", "이거 → 적용?", "どこ?", "이거는？")


class PromptQuestions(PromptFixture):
    def setUp(self):
        super().setUp()
        self.warm("claude")
        digest = json.loads((self.local / "cache/advisory-route.json").read_bytes())["deliveries"][0]["digest"]
        self.line = (f"Moru workflow route `triage`: read-only answer_first (unchanged; digest {digest[:12]}). "
                     "No lifecycle needed unless editing.\n").encode()

    def test_generated_response_mode_and_exact_bytes(self):
        modes = set()
        for prompt in corpus():
            with self.subTest(prompt=prompt):
                result = classify_request(prompt.strip(), continuation_scope="", conversation_first=True)
                answer = result["response_mode"] == "answer_first"
                modes.add(answer)
                self.assertEqual((0, self.line if answer else b"", b""),
                                 self.call("claude", self.raw(prompt), trap=True))
                self.assertEqual(prompt.strip(), json.loads(self.request.read_bytes())["prompt"])
        self.assertEqual({True, False}, modes)
        self.assertFalse((self.case / "calls").exists())

    def test_full_python_parity_and_uncertain_questions(self):
        history(self.project, 3)
        for prompt in ("What time?", "몇 시인가요?", "why이래", "Can\tI ask", "왜\n그런 거야?"):
            self.compare("claude", self.raw(prompt), native=True, stdout=self.line)
        for prompt in ("이유 설명해줘?", "왜? 작성 다시 하자", "Could you update it?", "what_id"):
            self.compare("claude", self.raw(prompt), native=True)
        for prompt in ("Fix it?", "Correct behavior is what?", "Correct or incorrect?", "fıx it?", "reviſe it?"):
            self.compare("claude", self.raw(prompt), native=False)
        row = history(self.project, 1, session=SESSION)[0]
        # workflow._print_advisory_once skips the completed-run hint only for answer_first.
        self.compare("claude", self.raw("What time?"), native=True, stdout=self.line)
        self.assertIn(b"--continue-from", self.compare("claude", self.raw("Explain why?"), native=False)[1])
        (self.local / "run-registry.json").write_text(json.dumps(
            dict(schema_version=1, runs=[dict(row, state="paused")])))
        self.compare("claude", self.raw("What time?"), native=False)
