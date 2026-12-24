@AGENTS.md

# Claude Code·Codex 공통 하네스

위 `AGENTS.md`가 공통 지침이다. 이 파일에는 Claude Code에서 달라지는 대응만 둔다. Codex와 함께 쓰며, Codex 설정을 대체하지 않는다.
작업별 자료는 저장소 지침에 있는 조건으로 찾는다.

## 구성 대응

| Codex 원본 | Claude 생성본·설정 |
|---|---|
| `.agents/skills/<이름>/` | `.claude/skills/<이름>/` (같은 이름의 스킬로 호출) |
| `.codex/agents/<역할>.toml` | `.claude/agents/<역할>.md` (Agent 도구의 같은 역할 이름) |
| `.codex/hooks.json` | `.claude/settings.local.json` → `.claude/hooks/run-verification.sh` → 같은 `launch.ps1` |

- 설치와 별개로 공통 스킬·역할을 수정한 작업에서는 `scripts/ai/sync-claude.ps1`을 실행한 뒤 같은 명령에 `-Check`를 붙여 일치를 확인한다.
- 프로젝트 하네스를 수정할 때는 저장소 지침에 따라 적용 범위를 확인하고 생성본과 연결도 갱신한다.
- Git 제외는 설치 때 선택한 로컬 exclude를 따른다. 공유 `.gitignore`를 자동 수정하지 않는다. 이미 추적되는 파일은 제외로 숨겨지지 않으므로 실제 상태를 확인한다. 강제 추가·추적 해제·게임 저장소 커밋은 별도 요청을 따른다.
- 프로젝트의 `settings.local.json`에는 개인 권한·환경 변수·다른 훅이 섞일 수 있다. 전체 파일을 원본에 역반영하지 않고 공통 훅 변경만 원본에서 검토한다.

## Claude에서의 차이

- 역할 위임은 [협업 기준](.codex/agents/STUDIO_WORKFLOW.md)과 [역할 목록](.codex/agents/README.md)을 따른다. Codex와 같은 역할 이름을 사용한다. 메인이 리드와 제작자를 분리해 배정하고 주요 결과는 새 담당자가 독립 검수한다. 동시 최대 두 명, 재위임 금지, 파일·Editor별 쓰기 담당 한 명을 지킨다. 제작자의 쓰기 범위는 배정된 파일, 검증 담당은 검사 산출물로 제한한다.
- 읽기 전용 리드·조사·문서·리뷰의 쓰기 도구 차단은 Bash·PowerShell·MCP 쓰기까지 막는 파일 샌드박스가 아니다. 이 도구들도 읽기 전용 지침으로 제한한다.
- 도구 이름: Codex의 apply_patch는 Edit/Write, exec_command는 Bash 또는 PowerShell에 해당한다.
- 검증 기록: Claude의 도구 결과에는 종료 코드가 전달되지 않을 수 있으므로 자동 인식에 의존하지 않는다. 기록할 검사는 Bash 도구에서 `check.py`로 감싸 실행한다. PowerShell도 종료 코드가 전달된 경우에만 지원하는 단일 검사 명령을 자동 인식한다.

  ```bash
  PW="${CODEX_VERIFICATION_POWERSHELL:-$(command -v pwsh || echo "$USERPROFILE/.cache/codex-runtimes/codex-primary-runtime/dependencies/native/powershell/pwsh.exe")}"
  PY="$("$PW" -NoProfile -File .codex/hooks/verification/launch.ps1 -PrintPython | tr -d '\r')"
  "$PY" .codex/hooks/verification/check.py --kind structure --label '하네스 구조 검사' -- "$PW" -NoProfile -File scripts/ai/check-harness.ps1
  ```

- 실패한 도구 호출: Codex는 실패에도 `PostToolUse`를 보내지만 Claude는 `PostToolUseFailure`로 분리한다. `settings.local.json`이 이를 `run-verification.sh --failure` → `.claude/hooks/post-tool-failure.py`로 넘겨 `PostToolUse` 형식으로 바꾼 뒤 같은 `launch.ps1`에 전달한다. 실패한 `check.py` 검사도 fail로 기록된다.
- `pwsh`가 PATH에 없으면 위 Codex 번들 경로의 PowerShell 7을 사용한다. 훅의 Python 3.12+도 Codex 번들 또는 `CODEX_VERIFICATION_PYTHON`을 사용한다.
- Windows Git Bash·PowerShell 7·Python 3.12 이상이 필요하다. 기존 설치와 환경 변수로 지정한 실행기를 사용하며 자동 설치하지 않는다. Codex 번들이 없는 PC도 해당 런타임이 있으면 사용할 수 있다.
- Codex와 같은 작업·같은 Unity Editor를 동시에 수정하지 않는다. 다음 작업에 필요한 프로젝트 지식은 Claude 자동 메모리가 아니라 `docs/ai/`에 기록해 두 도구가 공유한다.
- 부모 토큰·완료 영수증 승계는 [검증 훅 안내](.codex/hooks/verification/README.md)를 따른다. 자식 완료 후 부모가 영수증을 가져오고 최종 Stop을 처리한다.

## 설치·활성화 확인

- 하네스 설치·업데이트는 기존 설정·훅을 보존하는 계획·충돌 병합·백업 절차를 따른다. 설치 도구가 프로젝트의 최종 공통 원본으로 Claude 생성본을 갱신하고 `-Check`를 통과한 뒤 완료한다. 생성본의 직접 수정과 충돌하면 해당 파일을 확인한 뒤 다시 적용한다.
- 실제 Unity 루트의 새 Claude 세션에서 지침·설치한 스킬·Unity 역할·훅을 확인한다. 제공되는 `/context`, `/agents`, `/hooks`, `/mcp` 화면과 스킬 목록을 사용하며 버전에 없는 명령을 가정하지 않는다.
- MCP 등록·인증·Unity Editor 연결은 PC별 확인 항목이다. 이 배포는 Unity MCP·Context7·Codex 전용 플러그인을 자동 등록하거나 인증을 복사하지 않는다.
- 파일 배치·구조 검사·로더 발견·실제 훅 검사·Editor 연결은 각각 구분한다. 미실행 항목을 통과로 보고하지 않는다.
