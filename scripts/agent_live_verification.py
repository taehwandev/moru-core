"""Owner: explicit live checks from request to delivery. Allowed imports: local ledger and stdlib.
Forbidden imports: providers and command runners. Callers/tests: preflight, finish, HQ inbox,
test_agent_live_verification. Verification: scoped evidence, negative controls and linked receipts.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

_MARK = re.compile(r"\[live-check:((?:android|ios|desktop|runtime)(?:,(?:android|ios|desktop|runtime))*)\]")
_REQUEST = re.compile(
    r"(?<!사)실\s*검증|(?:실기기|실제\s*(?:기기|동작|화면|앱|실행|환경|동기화|렌더링)|직접\s*실행|라이브)"
    r".{0,70}?(?:확인|검증|테스트|재현)|실제\s*(?:검증|테스트)|"
    r"\b(?:live|real[- ]device|on[- ]device|runtime)\s+(?:verification|checks?|tests?|testing)\b|"
    r"\b(?:verify|check|test)\b.{0,50}\bon (?:a |the )?(?:real |physical )device\b", re.I)
_EXCLUDE = re.compile(
    r"(?:없이|제외|생략|불필요|하지\s*(?:마|말|않)|하지마|금지|필요\s*없|안\s*해도|"
    r"\b(?:skip|without|no|do not|don't|not required)\b)", re.I)
# A command to install, not a question about it or a mention of an installer.
_INSTALL = re.compile(
    r"설치\s*(?:해\s*(?:줘|주|라|달|$)|하세요)|(?:후|하고|[·,+])\s*(?:에\s*)?재설치(?=\s*(?:$|[\"'”’)]))|"
    r"\b(?:re)?install the (?:app|apk|build)\b", re.I)
_TARGETS = {"android": r"android|안드로이드|픽셀|pixel|galaxy|갤럭시",
            "ios": r"\bios\b|아이폰|iphone|ipad|아이패드", "desktop": r"macos|데스크[톱탑]|desktop"}
_UNPROVEN = re.compile(r"(?:미확인|미검증|미완료|불가|실패|잠금|못\s*했|unverified|not verified|"
                       r"미확정|하지 못|unconfirmed|not tested|not run|unavailable|blocked|skipped|failed|\blocked\b)", re.I)


def _screen(path):
    with path.open("rb") as image:
        header = image.read(16)
    return (header.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff"))
            or (header.startswith(b"RIFF") and header[8:12] == b"WEBP"))


def _observed(text):
    action, sep, result = text.partition(" => ")
    return bool(sep and action.strip() and result.strip() and not _UNPROVEN.search(result)
                and result.strip().lower() not in {"done", "passed", "ok", "통과", "완료", "설치 완료",
                                                   "빌드 성공", "installed", "build passed"})

def _match(directory, target, value):
    digest, _, detail = value.partition(":")
    if not re.fullmatch("[0-9a-f]{64}", digest) or not _observed(detail) or len(detail) > 300:
        return False
    for ext in ("log", "png"):
        path = directory / f"live-{target}.{ext}"
        try:
            if not path.is_file() or path.resolve() != path:
                continue
            stat = path.stat()
            if stat.st_nlink != 1 or not 0 < stat.st_size <= 25 * 1024 * 1024:
                continue
            data = path.read_bytes()
            if ext == "png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
                continue
            if data.strip() and hashlib.sha256(data).hexdigest() == digest:
                return True
        except (OSError, RuntimeError):
            continue
    return False


class LiveVerification:
    @staticmethod
    def targets(text: str) -> list[str]:
        text = text if isinstance(text, str) else ""
        targets = {key for marker in _MARK.findall(text) for key in marker.split(",")}
        for clause in re.split(r"[\n.;!?。]|,\s+(?!iPhone|iOS|Pixel|Android|아이폰|안드로이드)", text, flags=re.I):
            if _REQUEST.search(clause) and not _EXCLUDE.search(clause):
                targets.update({k for k, pattern in _TARGETS.items() if re.search(pattern, clause, re.I)}
                               or {"runtime"})
        return sorted(targets - {"runtime"} if len(targets) > 1 else targets)

    @staticmethod
    def install_requested(text) -> bool:
        """An install is delivered only by running it, so closing one needs the observed result."""
        return isinstance(text, str) and any(_INSTALL.search(clause) and not _EXCLUDE.search(clause)
                                             for clause in re.split(r"[\n.;!?。]", text))

    @classmethod
    def carry(cls, prompt, prior=()):
        targets = cls.targets("\n".join(s for s in (*prior, prompt) if isinstance(s, str)))
        if not targets:
            return prompt
        marker = "[live-check:" + ",".join(targets) + "]"
        return prompt if prompt.startswith(marker) else marker + "\n" + prompt

    @staticmethod
    def instruction(targets):
        return ("Live verification required for " + ", ".join(targets) +
                ". For each TARGET save a sanitized live-TARGET.log or live-TARGET.png beside preflight.json. "
                "Include --field 'live_TARGET=SHA256:action => observed result' on the successful tests gate "
                "(SHA256 of that file). No extra authority. If blocked, report verification pending.")

    @classmethod
    def failures(cls, preflight, evidence: Path):
        if "tests" not in (preflight["route"].get("gates") or ()):
            return []
        targets = cls.targets((preflight.get("request_intake") or {}).get("request"))
        if not targets:
            return []
        from agent_gate_evidence import merge_gate_evidence_from_ledger
        _, diagnostics = merge_gate_evidence_from_ledger(route=preflight["route"], evidence_path=evidence)
        fields = diagnostics["entry_fields"].get("tests", {})
        missing = [target for target in targets
                   if not _match(evidence.parent, target, fields.get("live_" + target, ""))]
        return [cls.instruction(missing)] if missing else []

    @staticmethod
    def _worker_checks(project, runs, targets):
        """Use only current chain tails, in the registered checkout and the Core run HQ verified."""
        from agent_gate_evidence import merge_gate_evidence_from_ledger
        from agent_execution_capsule_state import read_json_object

        for chain, tail in runs.values():
            if not chain or not tail or tail.get("state") != "done" or tail.get("closeout") != "finished":
                continue
            finish = tail.get("coreFinish") or {}
            run_id = tail.get("coreRunId")
            if (not isinstance(finish, dict) or not isinstance(run_id, str) or not re.fullmatch("[a-f0-9]{32}", run_id)
                    or finish.get("verified") is not True or finish.get("coreRunId") != run_id):
                continue
            if any(tail.get(k) and not isinstance(tail[k], str) for k in ("targetRepo", "workDir")):
                continue
            root = Path(tail.get("targetRepo") or project)
            cwd = Path(tail.get("workDir") or root)
            if not root.is_absolute() or (cwd != root and cwd.parent != root / ".moru/worktrees"):
                continue
            path = cwd / ".moru/runs" / run_id / "preflight.json"
            if str(path) != tail.get("coreEvidence") or not path.is_file() or path.resolve() != path:
                continue
            start = read_json_object(path)
            if (not start or start.get("project") != str(cwd) or start.get("agent_run_id") != run_id
                    or start.get("hq_run_id") not in (None, chain[-1]) or not isinstance(start.get("route"), dict)):
                continue
            _, ledger = merge_gate_evidence_from_ledger(route=start["route"], evidence_path=path)
            fields = ledger["entry_fields"].get("tests", {})
            for key in targets:
                value = fields.get("live_" + key, "")
                if _match(path.parent, key, value):
                    yield key, value

    @classmethod
    def close(cls, record, targets, unfinished, project, runs):
        if not targets:
            return
        done = record["state"] == "done"
        record["liveVerification"] = {"targets": targets, "status": "passed" if done else "pending"}
        if not done:
            return
        if unfinished:
            raise ValueError("Live verification pending: finish the outstanding sub runs before delivery")
        proof = record.setdefault("proof", {"version": 1, "checks": [], "pairs": []})
        observed = dict(cls._worker_checks(project, runs, targets))
        for target in targets:
            name = "live:" + target
            rows = [c for c in proof.get("checks", []) if c["name"] == name]
            if not rows and target in observed and len(proof["checks"]) < 12:
                detail = observed[target].partition(":")[2]
                rows = [{"name": name, "result": "passed", "detail": detail}]
                proof["checks"].extend(rows)
            if (len(rows) != 1 or rows[0]["result"] != "passed"
                    or not _observed(rows[0].get("detail", ""))):
                raise ValueError(f"Live verification pending: require {name} on a verified worker, or --proof-file "
                                 "with a matching screenshot label and passed check, detail 'action => observed result'. "
                                 f"A worker records it when its brief carries [live-check:{target}].")
            if target in observed and observed[target].partition(":")[2] != rows[0]["detail"]:
                raise ValueError(f"Live verification pending: {name} conflicts with the observed result")
            if target not in observed:
                images = [Path(project) / p["after"] for p in proof["pairs"] if p["label"] == name]
                if len(images) != 1 or not _screen(images[0]):
                    raise ValueError(f"Live verification pending: {name} requires a matching screenshot or run log.")
