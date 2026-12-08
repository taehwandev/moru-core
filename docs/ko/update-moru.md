---
keyflow_id: docs_ko_update_moru
status: review
type: human-reviewed-needed
---

# 모루 코어 최신화 안내

이 문서는 한글 빠른 안내입니다. 모루 코어의 기준 정책은 `README.md`, `AGENTS.md`, `docs/skills/agent-bootstrap/SKILL.md`, `docs/skills/agent-runtime-integration/SKILL.md`에 있습니다.

## 기본 원칙

- 모루 코어는 복사해서 각 저장소에 붙여넣기보다, 하나의 root를 링크해서 쓰는 방식이 기본입니다.
- 개인이나 소수 사용자는 Git checkout 하나를 `git pull --ff-only`로 최신화하면 됩니다.
- 모루 코어를 링크한 대상 저장소는 별도 복사본을 업데이트할 필요가 없습니다. 다음 에이전트 작업 때 선택된 모루 코어 root의 최신 파일을 다시 읽으면 됩니다.
- 작업이 진행 중일 때 자동으로 pull하지 마세요. 지침이 중간에 바뀌면 작업 기준도 바뀝니다. 최신화는 작업 사이에 사람이 명시적으로 실행하는 것이 안전합니다.

## `moru` 런처로 쓰기

- 모루 지침은 이제 [`moru`](https://github.com/taehwandev/moru-cli) 런처가 에이전트를 켤 때 넣어 줍니다. `moru`를 설치하고(`moru-cli` README의 빠른 시작) `moru setup`을 한 번 실행한 뒤, `moru` 또는 `moru <claude|codex|agy|gemini|grok>`으로 에이전트를 시작합니다.
- `moru setup`이 만든 `~/.moru/core` 복사본은 `moru update`로 최신화합니다. 직접 받은 checkout은 아래처럼 `git pull --ff-only`로 최신화합니다.
- 최신화 뒤 `python3 scripts/setup-agent-hooks.py`를 다시 돌리면 훅과 권한만 고칩니다. `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, `~/.gemini/GEMINI.md`, `~/.grok/rules`에는 더 이상 지침을 쓰지 않습니다.

### 예전 브리지 설정 정리 (레거시)

예전 설정은 각 에이전트의 전역 지침 파일에 "Moru Core Runtime Bridge" 블록을 넣었습니다. `moru`와 함께 쓰면 지침이 두 번 들어가므로, 먼저 미리 보고 모루가 관리하던 블록만 지웁니다. 파일의 나머지 내용은 한 바이트도 바뀌지 않습니다.

```bash
python3 scripts/setup-agent-hooks.py --cleanup-runtime-bridges --dry-run
python3 scripts/setup-agent-hooks.py --cleanup-runtime-bridges
```

## 경로 표기 원칙

- Git에 커밋되는 `AGENTS.md`, `CLAUDE.md`, `CODEX.md`, `.agents/README.md`같은 repo-local 지침에는 `/Users/.../moru-core` 같은 개인 절대 경로를 넣지 마세요.
- 개인 로컬 공유 설치는 환경변수 `${MORU_HOME}`으로 가리키고, 팀 고정 설치는 `.agents/moru-core` 같은 repo-relative 경로를 사용하세요.
- 개인 절대 경로는 shell 환경변수 설정, 커밋하지 않는 로컬 설정(`~/.moru/moru-root` 등), 또는 한 번만 붙여넣는 one-shot 프롬프트에서만 허용합니다.
- 기존에 커밋된 지침에서 개인 절대 경로를 발견하면 push 전에 portable reference로 바꿔야 합니다.

## 개인 로컬 설치 최신화

```bash
cd "${MORU_HOME}"
git pull --ff-only
python3 scripts/workflow.py validate
vibeguard audit . --rules .
```

`MORU_HOME`을 쓰지 않는다면 실제 모루 코어 경로로 이동해서 같은 명령을 실행하면 됩니다.

## 실행 근거 강제

최신화 후 여러 단계 작업을 맡길 때는 에이전트가 wrapper evidence를 만들게 하는 것이 안전합니다. 지침을 읽었다는 말만으로는 충분하지 않습니다.

작업 전에는 설치된 `<MORU_LAUNCHER> start`를 한 번만 실행합니다. 이 명령이 라우팅과
preflight를 함께 수행하므로 성공 뒤에 `<MORU_LAUNCHER> workflow route`나
`<MORU_LAUNCHER> agent-preflight`를 따로 반복하지 않습니다:

에이전트 런타임에서 실행할 때는 `${MORU_HOME}`을 먼저 실제 절대 경로로 치환하세요. 승인 민감 명령에는 `$HOME`, `${HOME}`, `~`, 상대 경로를 남기지 않습니다.

```bash
<MORU_LAUNCHER> start \
  --project . \
  --rules "${MORU_HOME}" \
  --command task \
  --request "<USER_REQUEST>"
```

start가 만든 route의 `required_docs`를 수정이나 검토 전에 직접 읽습니다.
의미 있는 수정 뒤에는 `<MORU_LAUNCHER> review` review hook을 실행하고,
실제 route가 요구한 gate만 구조화된 근거로 기록한 다음 마무리 전에는
`<MORU_LAUNCHER> finish` finish hook을 실행합니다. 고정된 gate 목록을 복사해 제출하지
않습니다. 런처는 새 설치의 `~/.moru/bin/moru-hook` 또는 기존 설치의
`~/.moru/bin/moru-hook`처럼 실제로 설치된 절대 경로를 사용합니다.

`finish`는 gate ledger를 쓰거나 덮어쓰지 않습니다. gate 상태 수정은
`gate`/`gate-batch`로만 기록하며, 각 gate의 가장 최신 구조 상태가 기준입니다.

`<MORU_LAUNCHER> workflow route`, `<MORU_LAUNCHER> agent-preflight`, `<MORU_LAUNCHER> agent-finish-check` 직접 호출은
hook이 unavailable인 경우의 하위(lower-level) 진단 또는 호환성 fallback일 뿐이며 같은
작업에서 두 번째 lifecycle로 실행하지 않습니다.

이 스크립트들은 대상 저장소의 `.moru/` 아래에 로컬 JSON 근거를 남깁니다. 보통 이 디렉터리는 커밋하지 않고 `.gitignore`에 둡니다. preflight 근거, finish-check 근거, route gate 근거가 없으면 결과물이 맞아 보여도 모루 코어 기준으로는 non-compliant입니다. 사람이 보는 보고에는 두 가지 고양이 신호 배지만 씁니다: `🐱🟢 SUCCESS`는 근거와 함께 실행됨, `🐱🔴 FAIL`은 차단, 실패, 누락 또는 근거 없음입니다. 제3의 gate 상태는 보고하지 않습니다. `--request-classified`를 쓸 때는 `--classification-evidence`를 함께 남겨야 합니다. 다만 근거만으로는 이 플래그가 적용되지 않습니다. 이 플래그는 부모가 남긴 ready 상태의 유효한 execution capsule을 가진 위임 워커에게만 적용되며, 요청도 capsule도 없는 형태는 거부됩니다. 그 외의 호출자는 `--request "<USER_REQUEST>"`로 실제 사용자 요청을 넘기고 분류기가 판단하게 해야 합니다. 문서 목록과 라벨 컨텍스트만 필요하고 요청 인테이크를 주장하지 않는 호출자는 `--advisory`를 쓰며, 이는 어떤 다운스트림 게이트도 충족하지 않습니다. "그릴미"처럼 질문 드릴을 요청한 경우 드릴 근거가 없으면 `🐱🔴 FAIL`입니다.

VibeGuard가 `Needs review`이면 완료가 아닙니다. 그 상태를 명시 보고하고, 받아들일 수 있는 사유가 있을 때만 `--allow-vibeguard-review "<사유>"`로 finish check를 통과시킵니다.

## 팀 고정 버전 최신화

팀이 submodule이나 repo-pinned copy로 특정 버전을 고정했다면, 대상 저장소의 일반 리뷰 흐름으로 pinned commit을 올립니다.

```bash
cd <target-repo>
git submodule update --remote .agents/moru-core
python3 .agents/moru-core/scripts/workflow.py validate
git add .agents/moru-core
```

팀 저장소의 커밋, PR, 검증 정책은 대상 저장소 규칙을 따릅니다.

## 링크

- 모루 코어 사이트: `https://getmoru.com/core`
- 모루 코어 저장소: `https://github.com/taehwandev/moru-core`
- VibeGuard 사이트: `https://vibeguard.thdev.app/`
