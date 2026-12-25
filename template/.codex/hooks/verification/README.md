# 프로젝트 변경·검증 훅

두 기능을 [프로젝트 hooks.json](../../hooks.json)으로 등록한다. 코드: [verification.py](verification.py), 검사 실행기: [check.py](check.py), 재현 테스트: [test_verification.py](test_verification.py), Windows 실행기: [launch.ps1](launch.ps1).

## 동작과 기록

| 기능 | 이벤트 | 동작 |
|---|---|---|
| 변경·검증 기록 | PreToolUse/PostToolUse | 첫 호출의 기존 상태를 기준으로 이후 변경과 실제 검사 완료 결과를 기록 |
| 완료 전 누락 확인 | Stop | 최종 변경에 근거가 없으면 한 번 보완 요청, 이후 실패·불가·미검증을 보고하고 종료 |

훅은 검사를 자동 실행하지 않는다. 기존 사용자 변경은 첫 기준점에 포함하며 그 사실만으로 검사를 요구하지 않는다. Git 제외 파일과 Git 없는 프로젝트도 추적한다. 실제 프로젝트 절차·검사 범위는 메인이 선택한다.

상태와 영수증은 기본 `%TEMP%/CodexVerificationHooks-v1`에 남는다. `CODEX_VERIFICATION_STATE`로 임시 저장 위치를 지정할 수 있다. 상태는 세션과 정규화된 cwd로 구분하며, Codex에서는 `turn_id`도 사용해 같은 세션의 부모와 자식 작업을 분리한다. 영수증은 작업 run ID와 파일 해시를 대조한다. 명령/출력 원문·키·토큰은 별도 로그에 저장하지 않으며 파일 경로·해시·검사 종류·짧은 라벨은 저장한다. 로컬 파일 변조를 막는 보안 증명은 아니다.

Windows 명령은 cwd에서 상위 폴더를 탐색하여 가장 가까운 `.codex/hooks/verification/launch.ps1`을 찾는다. Windows PowerShell은 경로 탐색과 UTF-8 입력 전달에만 사용하고, 스크립트는 설치된 PowerShell 7로 실행한다. pwsh는 `CODEX_VERIFICATION_POWERSHELL`, PATH, 현재 사용자 Codex 번들 순서로 찾는다. 사용자 이름·현재 프로젝트 절대 경로는 설정에 넣지 않는다. launch.ps1은 `CODEX_VERIFICATION_PYTHON`이 지정됐으면 그 실행 파일만, 아니면 현재 사용자 Codex 번들 및 PATH의 python3/python 후보를 확인한다. Python 3.12 이상이 필요하다. 설치·등록·실행 정책 변경·신뢰 우회는 하지 않는다. 실행 불가는 경고를 출력하고 도구 호출을 막지 않는다.

추적 자체는 이벤트 cwd 아래에서 수행한다. Unity 루트에서 새 채팅을 시작하는 것이 전체 변경 추적에 적합하다. 일반 탐색은 수정 시각·크기를 비교하고 명시된 수정 경로/변경 파일은 SHA-256을 사용한다. Library/Temp/Logs/.git/node_modules/.venv/obj/bin 및 링크·junction을 제외한다. apply_patch나 path/file_path 등의 명시 경로는 cwd 밖도 추적한다. 탐색은 30,000파일/약 2초 제한이다. 작업 중 한 번이라도 탐색이 불완전하면 다음 탐색이 성공하거나 감지된 변경이 없어도 완료 시 경고한다. cwd 밖 간접 수정·시각/크기 유지 수정·외부 동시 작업은 직접 최종 확인이 필요하다.

## 실제 검사 실행

| 변경 종류 | 기록 종류 |
|---|---|
| C#과 컴파일 입력(`.cs`, `.asmdef`, `.asmref`, `.csproj`, `.sln`, `.slnx`, `.props`, `.targets`, `Packages/manifest.json`, `Packages/packages-lock.json`) | csharp-compile 또는 csharp-test |
| 그 밖의 코드·스크립트(`.cjs`, `.mjs` 포함)·셰이더 | compile 또는 test |
| 프로젝트 루트의 `docs/design/` 아래 Markdown·CSV | design |
| 그 밖의 문서·설정 | structure |
| 씬·프리팹·자산·meta·UI 자산 | unity |
| 그 밖의 파일 | review |
| 공백/충돌 표식 | diff, 보조 기록 |

훅 이벤트의 cwd를 프로젝트 루트로 삼는다. 도구의 작업 폴더와 로컬 영수증의 실행 폴더가 모두 이 루트와 일치해야 한다. 상대 작업 경로도 이 루트를 기준으로 해석한다. 다른 폴더에서 실행한 검사는 대상과 결과를 별도로 보고한다.

Bash·exec_command·PowerShell에서 완료 종료 코드가 확인된 단독 명령을 자동 인식한다. 배치·리다이렉션·파이프 명령은 자동 인식하지 않는다. 자동 기록과 직접·위임 실행 모두 도움말, 버전 표시, 테스트 목록·수집만 요청한 명령을 제외한다.

실행 파일은 프로젝트 밖에 있어도 된다. 검사 인수는 따옴표와 옵션 값을 분리해 대조한다. `../` 또는 절대 경로 등으로 루트 밖을 가리키는 인수, 범위를 확인할 수 없는 변수·응답 파일은 인정하지 않는다. 출력 경로도 이 제한을 받는다. 실행기가 검사 종류나 대상을 거부하면 명령 실행과 영수증 발급 전에 종료 코드 2를 반환한다. 실제 검사가 필요하다면 프로젝트 절차에 따라 직접 실행하고 범위와 결과를 보고한다.

- `dotnet build`와 `dotnet test`는 C# 범위에 기록한다. 실행기의 `--kind compile`과 `--kind test`도 대응하는 dotnet 명령을 직접 실행하면 C# 검사로 기록한다. MSBuild·csc·mcs 직접 실행은 컴파일에만 해당한다. 위 컴파일 입력을 바꾸면 이전 C# 검사 근거도 다시 대조한다.
- `dotnet test`의 C# 테스트 통과는 이번 실행의 빌드 출력과 VSTest 테스트 대상이 일치하고, 영어·한국어 요약에서 성공 1건 이상이 확인될 때 기록한다. `--no-build`, `dotnet vstest`, DLL·EXE 및 `--test-modules`로 기존 산출물을 지정한 실행과 명시적으로 컴파일을 생략한 실행은 미검증으로 남긴다. 테스트 0건, 스킵만 한 결과, 빌드 출력이나 요약을 확인할 수 없는 결과도 미검증이다. 판정은 명령 인수와 실행 출력에 근거하며 프로젝트의 사용자 정의 빌드 단계나 환경 설정까지 해석하지 않는다.
- 실행기로 Unity를 직접 사용하려면 현재 루트의 `-projectPath`를 명시한다. 테스트는 `-runTests`와 `-testResults`를 사용하며, 이번 실행에서 생성·갱신된 NUnit XML에 통과 1건 이상이 있어야 한다. 결과 파일은 추적에서 제외되는 `Temp/` 아래에 둘 수 있다.
- 프로젝트 내부 PowerShell 컴파일 스크립트는 `--kind csharp-compile`에 `pwsh -NoProfile -File <스크립트 경로>`로 실행할 수 있다. 테스트 래퍼 내부의 빌드와 테스트 건수는 직접 결과를 보고한다. Python·npm 검사는 각 실행기의 테스트 범위로 기록한다. 실행 불가 사유는 해당 검사 종류에 `--unavailable`로 남긴다.
- `pytest`, `python -m pytest`, `python -m unittest`, `cargo check/test`, `go test`, `npm test`는 C#과 분리해 기록한다. 두 범위를 함께 수정하면 각각 관련 검사가 필요하다. `git diff --check`는 보조 기록이다.
- `pwsh -NoProfile -File scripts/ai/check-design.ps1`은 기획 문서와 CSV, `pwsh -NoProfile -File scripts/ai/check-harness.ps1`은 하네스 구조 검사로 기록한다. 절대 경로도 현재 프로젝트의 같은 스크립트를 가리켜야 한다. 실행기로 감싼 경우에도 스크립트의 경로와 검사 종류를 대조한다. 이때 `-ProjectRoot`를 지정한다면 현재 루트만 허용한다.
- 공통 하네스 검사에서 인정하는 파일은 루트의 `AGENTS.md`·`CLAUDE.md`, `docs/ai/`·`.agents/skills/`·`.codex/`·`.claude/` 아래 Markdown, `.claude/settings.local.json`이다. `.codex/agents/STUDIO_WORKFLOW.md`가 있으면 공통 스크립트가 확인하는 역할 10개의 TOML도 인정한다. 사용자 추가 역할은 제외한다. 이 범위 밖의 문서와 설정도 바꿨다면 해당 파일까지 실제로 확인하는 검사를 `--kind structure`로 기록한다.

다음 예시는 **Unity 루트 cwd** 기준이며 실제 프로젝트의 검사 실행 파일/인수를 사용한다.

```powershell
$verificationPython = & ./.codex/hooks/verification/launch.ps1 -PrintPython
$verificationCheck = './.codex/hooks/verification/check.py'
& $verificationPython $verificationCheck --kind structure --label '하네스 구조 검사' -- pwsh -NoProfile -File scripts/ai/check-harness.ps1
& $verificationPython $verificationCheck --kind test --label '훅 재현 테스트' -- $verificationPython ./.codex/hooks/verification/test_verification.py
```

실행기는 인수 배열 그대로 실제 프로세스를 실행하고 완료 후 영수증 ID를 출력한다. 비정상 종료는 fail, 실행 파일 부재·명시적 불가·C# 테스트 근거 부족은 unavailable로 기록한다. C# 테스트 프로세스가 0을 반환했어도 통과 근거가 부족하면 영수증에 실제 종료 코드 0을 보존하고 실행기는 2를 반환한다. 자동 기록과 직접·위임 영수증에 같은 C# 테스트 기준을 적용한다. 검사 종류는 테스트 필터와 사용자 래퍼 내부의 실행 범위를 보증하지 않으므로 결과와 대상을 함께 확인한다. 단순 출력·파일 읽기·준비 상태를 compile/test로 감싸 기록을 만들지 않는다.

```powershell
& $verificationPython $verificationCheck --kind unity --unavailable '현재 세션에 Unity 검증 도구가 없음'
```

불가·실패는 통과를 대신하지 않는다. Stop 보완은 한 번만 따르며 최종 답변에 이유·미검증 범위를 보고한다. 검증 기록을 만들기 위한 설치·연결 변경으로 범위를 확대하지 않는다.

## 부모 작업으로 승계

첫 PreToolUse에 나오는 `<상태 파일 해시 64자리>:<run ID 32자리>` 부모 토큰을 검증 담당에게 전달한다. 같은 채팅도 새 작업의 토큰은 다르다. 토큰이 없다면 실제 결과와 기록 한계를 보고한다.

자식은 부모의 **정확한 cwd**에서 기존 검사를 실행하고 완료 영수증 ID를 반환한다. 메인이 같은 cwd에서 가져온다.

```powershell
$parentVerificationToken = '<부모 PreToolUse의 토큰>'
& $verificationPython $verificationCheck --parent-token $parentVerificationToken --kind test --label '관련 기존 검사' -- <실제 검사 실행 파일과 인수>
& $verificationPython ./.codex/hooks/verification/verification.py import-check --parent-token $parentVerificationToken --receipt '<반환된 32자리 영수증 ID>'
```

프로젝트·작업·완료·검사 전후·현재 최종 파일 해시가 일치할 때만 반영한다. 잘못된 토큰/프로젝트/종료 작업/불완전 추적은 실행 전에 거부한다. 실패·불가는 그 상태로 기록한다. 시작/완료 시각을 비교해 오래된 같은 종류의 결과가 최신 결과를 덮지 못한다. compile과 test도 별도로 보존하므로 컴파일 성공이 같은 최종 상태의 테스트 실패를 지우지 않는다. 잠금·원자적 저장으로 병렬 결과를 보존한다.

Stop은 최종 파일 해시를 다시 대조한다. 이후 영향받는 수정은 무효이며 문서만 바뀌면 코드 검증을 반복하지 않는다. 거부는 코드 2이며 임의 성공 영수증을 만들어 우회하지 않는다. 역할 범위는 [역할 안내](../../agents/README.md)를 따른다.

## Codex·Claude 작업 인수인계

다른 도구로 넘길 때 [HANDOFF](../../../docs/ai/HANDOFF.md)에 변경 경로, 실행한 검사와 결과, 남은 검사를 적는다. 받는 도구는 수정하기 전에 Unity 루트에서 `git status --short`, `git diff`, `git diff --cached`를 확인하고 Git이 없으면 기록된 파일을 직접 읽는다. 이어받은 변경에 필요한 검사를 실행하고 실행하지 못한 이유를 보고한다. 새 세션의 초기 상태에는 이전 변경이 포함되므로 새 세션의 훅 경고 유무로 이전 작업의 검증 여부를 판단하지 않는다.

## MCP·신뢰·검증 한계

Claude Code는 `.claude/settings.local.json`과 `.claude/hooks/run-verification.sh`로 같은 코드를 실행한다. `PostToolUseFailure`는 어댑터가 변환하며 검사는 `check.py`로 감싼다. 자식의 `SubagentStop`은 연결하지 않고 부모가 결과를 승계한 뒤 최종 Stop을 처리한다. 같은 session_id의 도구 호출은 tool_use_id별로 기록한다. 자세한 실행 차이는 [Claude 안내](../../../CLAUDE.md)를 따른다.

- 서버별 MCP 결과는 자동 통과로 해석하지 않는다. ready·compiling=false·빈 Console·임의 success 필드는 실제 컴파일 성공이 아니다. 실제 MCP 실행 ID·완료·성공 결과는 별도로 보고한다. 이미 완료한 검사를 Stop 보완 때문에 무조건 반복하지 않는다.
- 프로젝트 설정과 hooks.json의 발견·신뢰·실제 자동 호출은 서로 다른 확인이다. 새 세션의 `/hooks`에서 정확한 정의를 검토·신뢰한다. 이동/복사/정의 변경 후 신뢰 해시를 직접 쓰거나 우회하지 않는다.
- 재현 테스트는 실제 임시 파일·프로세스로 변경 추적·실패/오래된 결과 거부·종류별 무효화·단일 보완·부모 승계·병렬 기록을 확인한다. Unity 컴파일·게임 동작·역할의 향후 행동 검증은 아니다.

복사·사용 절차: [하네스 안내](../../README.md). 공식 근거: [OpenAI Hooks](https://learn.chatgpt.com/docs/hooks).
