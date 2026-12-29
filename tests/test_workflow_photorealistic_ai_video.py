"""Photorealistic AI video/image routing must load narrowly without UI/code false positives."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from workflow_route import resolve_docs


SKILL = "common/skills/photorealistic-ai-video/SKILL.md"
REFERENCE = "common/skills/photorealistic-ai-video/references/current-guidance.md"
MINIMAL_VISUAL = "common/skills/minimal-visual-design/SKILL.md"


class PhotorealisticAiVideoRoutingTests(unittest.TestCase):
    def route(self, request, *, platform=None, concerns=(), command="feature"):
        return resolve_docs(
            command,
            platform,
            list(concerns),
            request_classified=True,
            request_text=request,
        )

    def test_korean_and_english_photorealistic_ai_media_requests_require_entrypoint_only(self):
        cases = [
            "실사 이미지 만들어줘",
            "실사 영상 만들어 줘",
            "Create a photorealistic image",
            "실사 AI 영상 샷 프롬프트와 프레임 검수",
            "실사 AI 이미지 생성 프롬프트 작성해줘",
            "생성형 실사 영상 첫 프레임 검수 및 보정",
            "실사풍 AI 사진 제작 디렉팅 체크",
            "AI 영상 실사 퀄리티 검수해줘",
            "포토리얼 스틸 이미지 생성 프롬프트 작성",
            "photorealistic AI video shot generation and frame review",
            "Create a photorealistic AI image prompt for a street portrait",
            "Review the first frame of this AI-generated live-action video",
            "Generate photorealistic video clips with realistic skin and lighting",
            "Check hands, feet, and lens depth in generated photorealistic image stills",
            "Write a cinematography prompt for an AI live-action short film",
        ]
        for request in cases:
            with self.subTest(request=request):
                route = self.route(request)
                self.assertIn(SKILL, route["required_docs"])
                self.assertNotIn(REFERENCE, route["required_docs"])
                self.assertNotIn(MINIMAL_VISUAL, route["required_docs"])

    def test_explicit_concern_aliases_are_reachable(self):
        for concern in ("photorealistic-video", "photorealistic-media", "ai-video"):
            with self.subTest(concern=concern):
                route = self.route("Adjust the shot prompt", concerns=[concern])
                self.assertIn(SKILL, route["required_docs"])

    def test_applicable_commands_require_the_contract(self):
        for command in ("feature", "task", "small-change", "review", "test", "docs"):
            with self.subTest(command=command):
                route = self.route(
                    "Review photorealistic AI video first frame",
                    command=command,
                )
                self.assertIn(SKILL, route["required_docs"])

    def test_general_code_ui_non_photorealistic_and_excluded_requests_do_not_require_it(self):
        cases = [
            # General UI / media player / upload / layout
            (None, "비디오 플레이어 UI 재생 버튼 수정"),
            (None, "프로필 이미지 업로드 폼 구현"),
            ("web", "Fix video player controls and seek bar in React"),
            ("web", "Implement avatar image cropper and thumbnail card"),
            ("web", "Add hero banner image and CSS fade animation"),
            (None, "영상 썸네일 카드 레이아웃 패딩 조정"),
            (None, "실사 사진 업로드 폼과 썸네일 카드 구현"),
            (None, "실사 AI 영상 업로드 UI 구현"),
            ("web", "Build a photorealistic AI video upload UI"),
            ("web", "Upload and resize photorealistic product photos"),
            ("web", "Build a gallery page for photorealistic images"),
            # General code / backend / media processing
            ("server", "Add video transcoding worker in Python"),
            ("server", "Fix FFmpeg thumbnail extraction bug"),
            ("server", "Optimize image compression pipeline for S3 uploads"),
            ("server", "Parse video metadata JSON payload"),
            ("server", "영상 인코딩 파이프라인 오류 수정"),
            # Non-photorealistic / stylized / 2D / 3D / anime / illustration
            (None, "비실사 이미지 생성"),
            (None, "Generate non-photorealistic AI images"),
            (None, "Generate anime-style AI video clip"),
            (None, "애니메이션 스타일 AI 영상 프롬프트 작성"),
            (None, "Create pixel-art game sprite images with AI"),
            (None, "픽셀아트 AI 이미지 생성"),
            (None, "Design a 3D cartoon mascot render"),
            (None, "만화 일러스트 스타일 AI 이미지 생성"),
            ("web", "Create SVG app icon and vector illustration"),
            (None, "Blender 3D glTF model export"),
            # Subject exclusion
            ("web", "Fix the parser without touching photorealistic AI video prompts"),
        ]
        for platform, request in cases:
            with self.subTest(platform=platform, request=request):
                route = self.route(request, platform=platform)
                self.assertNotIn(SKILL, route["required_docs"])
                self.assertNotIn(SKILL, route["docs"])

    def test_skill_card_is_compact_english_and_provider_neutral(self):
        skill_text = (ROOT / SKILL).read_text(encoding="utf-8")
        ref_text = (ROOT / REFERENCE).read_text(encoding="utf-8")
        self.assertLess(len(skill_text.encode("utf-8")), 3500)
        for text in (skill_text, ref_text):
            self.assertIsNone(re.search(r"[가-힣]", text))
            self.assertIsNone(
                re.search(r"\b(?:veo|sora|runway|kling|midjourney|pika|luma)\b", text, re.I)
            )


if __name__ == "__main__":
    unittest.main()
