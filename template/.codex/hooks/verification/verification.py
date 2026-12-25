"""Personal Codex hooks. Standard library only; never execute project checks automatically."""
from __future__ import annotations
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shlex
import subprocess
import sys
import tempfile
import time
import uuid
from xml.etree import ElementTree

STORE = Path(os.environ.get('CODEX_VERIFICATION_STATE', str(Path(tempfile.gettempdir()) / 'CodexVerificationHooks-v1')))
SKIP = {'.git', 'Library', 'Temp', 'Logs', 'obj', 'bin', 'node_modules', '.venv', 'venv', '__pycache__', '.cache'}
LIMIT = 30000
CSHARP = {'.cs', '.asmdef', '.asmref', '.csproj', '.sln', '.slnx', '.props', '.targets'}
CODE = {'.py', '.js', '.cjs', '.mjs', '.jsx', '.ts', '.tsx', '.cpp', '.c', '.h', '.hpp', '.rs', '.go', '.java', '.kt', '.swift', '.sh', '.ps1', '.cmd', '.bat', '.shader', '.hlsl', '.cginc'}
UNITY = {'.unity', '.prefab', '.asset', '.mat', '.controller', '.anim', '.meta', '.uxml', '.uss'}
STRUCTURE = {'.md', '.txt', '.json', '.toml', '.yaml', '.yml', '.xml', '.ini', '.cfg'}
GUIDE = str(Path(__file__).resolve().with_name('README.md'))

KIND_CATEGORY = {
    'structure': 'structure', 'harness': 'structure', 'design': 'design', 'review': 'review',
    'compile': 'code', 'test': 'code', 'csharp-compile': 'csharp-code', 'csharp-test': 'csharp-code',
    'unity': 'unity', 'diff': 'diff',
}
CHECK_SCRIPTS = {'check-harness.ps1': 'structure', 'check-design.ps1': 'design'}
HARNESS_ROLES = {'.codex/agents/' + role + '.toml' for role in (
    'game_design_lead', 'game_art_lead', 'unity_development_lead', 'unity_explorer', 'unity_docs_researcher',
    'unity_reviewer', 'game_design_producer', 'game_art_producer', 'unity_developer', 'unity_validator',
)}
NON_CHECK_ARGS = {
    '--help', '-help', '/help', '-h', '-?', '/?', '--version', '-version', '/version', '--info',
    '--collect-only', '--collectonly', '--co', '--list-tests', '--listtests', '/listtests', '--list',
    '--no-run', '--dry-run', '--list-sdks', '--list-runtimes', '--markers', '--fixtures', '--setup-plan',
}

def norm(value):
    return os.path.normcase(os.path.abspath(value))

def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()

def session_state_path(root, session, turn):
    session_key = root + '\n' + session
    session_file = STORE / 'sessions' / (digest(session_key) + '.json')
    if not turn:
        return session_file
    # 기존 설치에서 진행 중인 같은 턴은 파일과 부모 토큰을 그대로 사용한다.
    try:
        if json.loads(session_file.read_text(encoding='utf-8')).get('turn') == turn:
            return session_file
    except (OSError, ValueError, AttributeError):
        pass
    return STORE / 'sessions' / (digest(session_key + '\n' + turn) + '.json')

def file_hash(path):
    try:
        with open(path, 'rb') as stream:
            h = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                h.update(chunk)
        return h.hexdigest()
    except FileNotFoundError:
        return 'missing'

def category(path, root=None):
    path = Path(path)
    if root is not None:
        if not path.is_relative_to(root):
            return 'review'
        path = path.relative_to(root)
    suffix = path.suffix.lower()
    parts = [part.lower() for part in path.parts]
    if suffix in CSHARP or (path.parent.name.lower() == 'packages' and
                            path.name.lower() in {'manifest.json', 'packages-lock.json'}):
        return 'csharp-code'
    design = ['docs', 'design']
    if suffix in {'.md', '.csv'} and (parts[:2] == design or
            (root is None and any(parts[i:i + 2] == design for i in range(len(parts) - 2)))):
        return 'design'
    if suffix in CODE:
        return 'code'
    if suffix in UNITY:
        return 'unity'
    if suffix in STRUCTURE or path.name.lower() in {'dockerfile', 'makefile'}:
        return 'structure'
    return 'review'

def in_scope(path, root, kind):
    if kind == 'diff':
        return True
    if category(path, root) != KIND_CATEGORY[kind]:
        return False
    if kind != 'harness':
        return True
    # 공통 check-harness.ps1이 읽는 문서만 인정한다. 프로젝트에서 추가한 경로는 별도로 확인한다.
    relative = Path(path).relative_to(root).as_posix().lower()
    if relative in HARNESS_ROLES:
        return (Path(root) / '.codex/agents/STUDIO_WORKFLOW.md').is_file()
    return (relative in {'agents.md', 'claude.md', '.claude/settings.local.json'} or
            (relative.endswith('.md') and relative.startswith(('docs/ai/', '.agents/skills/', '.codex/', '.claude/'))))

def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        staging.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
        os.replace(staging, path)
    finally:
        staging.unlink(missing_ok=True)

@contextlib.contextmanager
def lock(path):
    """OS-backed lock releases on process death; supports concurrent tool callbacks."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a+b') as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b'0')
            stream.flush()
        start = time.monotonic()
        while True:
            try:
                stream.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() - start > 4:
                    raise TimeoutError('verification state lock timeout')
                time.sleep(.025)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == 'nt':
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

def scan(root, explicit=()):
    """Metadata scan includes ignored files; no dependency on Git/Unity root layout."""
    result = {}
    issues = []
    started = time.monotonic()
    def add(path, content=False):
        key = norm(path)
        try:
            info = os.stat(key)
            if not os.path.isfile(key):
                return
            result[key] = [info.st_mtime_ns, info.st_size, file_hash(key) if content else None]
        except FileNotFoundError:
            if content:
                result[key] = [0, 0, 'missing']
        except OSError:
            issues.append('읽을 수 없는 파일: ' + key)
    def walk_error(error):
        issues.append('읽을 수 없는 폴더: ' + str(error.filename))
    for folder, dirs, files in os.walk(root, onerror=walk_error, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in SKIP and not os.path.islink(os.path.join(folder, d)) and not Path(folder, d).is_junction())
        for name in sorted(files):
            if len(result) >= LIMIT or time.monotonic() - started > 2:
                issues.append('파일 탐색 한도 초과: 명시적 수정 경로 외에는 변경 누락 가능')
                dirs[:] = []
                break
            if not os.path.islink(os.path.join(folder, name)):
                add(os.path.join(folder, name))
        if issues and ('한도' in issues[-1]):
            break
    for path in explicit:
        add(path, True)
    return result, sorted(set(issues))[:5]

def tool_input(payload):
    value = payload.get('tool_input', {})
    if isinstance(value, dict):
        return value
    return {'command': value if isinstance(value, str) else ''}

def tool_cwd(payload):
    args = tool_input(payload)
    return norm(os.path.join(payload.get('cwd') or os.getcwd(), args.get('workdir') or args.get('cwd') or '.'))

def explicit_paths(payload):
    args = tool_input(payload)
    root = tool_cwd(payload)
    paths = []
    command = args.get('command', args.get('cmd', ''))
    if isinstance(command, str) and ('*** Begin Patch' in command):
        paths.extend(re.findall(r'^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$', command, re.M))
    for key in ('path', 'file_path', 'filePath', 'filename'):
        if isinstance(args.get(key), str):
            paths.append(args[key])
    return [norm(p if os.path.isabs(p) else os.path.join(root, p.strip())) for p in paths]

def fingerprints(state, kind=None):
    return {p: file_hash(p) for p in sorted(state['changed']) if kind is None or in_scope(p, state['root'], kind)}

def refresh(state, snapshot, issues):
    previous = state['snapshot']
    # Partial scans must not turn unseen files into apparent deletions.
    candidates = set(snapshot) | (set(previous) if not issues else set())
    changed = []
    for path in candidates:
        old, new = previous.get(path), snapshot.get(path)
        if old != new:
            # Adding explicit content hashes to an unchanged metadata entry is not a write.
            if old and new and old[:2] == new[:2] and (old[2] is None or new[2] is None):
                continue
            changed.append(path)
    state['changed'] = sorted(set(state['changed']) | set(changed))
    state['snapshot'] = {**previous, **snapshot} if issues else snapshot
    # 한 번 놓친 범위는 뒤의 전체 탐색만으로 검사 전 상태를 복원할 수 없다.
    state['issues'] = sorted(set(state['issues']) | set(issues))[:5]
    return changed

def response_text(response):
    return response if isinstance(response, str) else json.dumps(response, ensure_ascii=False)

def console_output(response):
    if isinstance(response, str):
        try:
            response_json = json.loads(response)
        except ValueError:
            return response
        return console_output(response_json) if isinstance(response_json, dict) else response
    if not isinstance(response, dict):
        return ''
    output = [response.get(key) for key in ('output', 'stdout', 'stderr', 'text')]
    output.extend(console_output(block) for block in (response.get('content') or ()))
    return '\n'.join(value for value in output if isinstance(value, str))

def exit_code(response):
    if isinstance(response, dict):
        value = response.get('exit_code')
        if isinstance(value, int):
            return value
        # Local function output can be nested in a text content block.
        for block in response.get('content', []):
            if isinstance(block, dict) and isinstance(block.get('text'), str):
                found = exit_code(block['text'])
                if found is not None:
                    return found
    if isinstance(response, str):
        try:
            parsed = json.loads(response)
            if isinstance(parsed, dict):
                return exit_code(parsed)
        except ValueError:
            pass
        match = re.search(r'(?:Process exited with code|Exit code:)\s*(-?\d+)', response)
        if match:
            return int(match.group(1))
    return None

def project_script(path, root):
    name = Path(path).name.lower()
    expected = Path(root).resolve() / 'scripts' / 'ai' / name
    if name in CHECK_SCRIPTS and (Path(root) / path).resolve() == expected:
        return CHECK_SCRIPTS[name]
    return None

def validate_arguments(args, root, unity):
    """실행기 경로는 제외하고 검사 인수의 상대·절대 경로와 옵션 값을 같은 기준으로 대조한다."""
    project = Path(root).resolve()
    project_target = False
    for i, arg in enumerate(args):
        option = re.fullmatch(r'(-{1,2}[\w-]+|/(?:p|t|property|target)(?=[:=]))(?:[=:](.*))?', arg, re.I)
        name = (option[1] if option else arg).lower()
        if name in NON_CHECK_ARGS or arg == '-V':
            raise ValueError('도움말·버전·목록·수집만 요청한 명령은 검사로 기록하지 않습니다.')
        value = option[2] if option else arg
        if name in {'-projectpath', '--projectpath', '-projectroot'}:
            if value is None and i + 1 < len(args):
                value = args[i + 1]
            if not value or (project / value).resolve() != project:
                raise ValueError('프로젝트 경로가 현재 루트와 다릅니다.')
            if name == '-projectpath':
                project_target = True
        if not value:
            continue
        # MSBuild 속성, 단축 옵션에 붙여 쓴 경로와 인용된 경로도 분리한다.
        if name in {'/p', '-p', '--property', '/property'} and '=' in value:
            value = value.split('=', 1)[1]
        value = re.sub(r'^-[sctC](?=\.|[/\\]|[A-Za-z]:)', '', value).strip('"\'')
        if value.startswith(('@', '~')) or '$' in value or re.search(r'%[^%]+%', value):
            raise ValueError('간접 경로나 응답 파일의 검사 범위를 확인할 수 없습니다.')
        windows = PureWindowsPath(value)
        if windows.drive and (os.name != 'nt' or not windows.is_absolute()):
            raise ValueError('확인할 수 없는 드라이브 경로입니다.')
        path = project / value.replace('\\', '/')
        if not path.resolve().is_relative_to(project):
            raise ValueError('프로젝트 밖의 경로가 포함된 검사입니다.')
    if unity and not project_target:
        raise ValueError('Unity 검사에는 현재 루트를 가리키는 -projectPath가 필요합니다.')

def has_vstest_target(arguments):
    for index, arg in enumerate(arguments):
        option = re.fullmatch(r'(?:-{1,2}|/)(?:t|target)(?:[:=](.*))?', arg, re.I)
        if option:
            value = option[1] or (arguments[index + 1] if index + 1 < len(arguments) else '')
            if any(target.strip().lower() == 'vstest' for target in re.split('[;,]', value)):
                return True
    return False

def execution_kind(kind, command, root):
    """명시한 검사도 알려진 실행 파일과 스크립트의 범위를 따른다."""
    if not command:
        return kind
    executable = Path(command[0]).name.lower().removesuffix('.exe')
    unity = executable in {'unity', 'unity-editor'}
    validate_arguments(command[1:], root, unity)
    for i, arg in enumerate(command):
        if Path(arg).name.lower() not in CHECK_SCRIPTS:
            continue
        if (project_script(arg, root) != kind or executable not in {'pwsh', 'powershell'} or
                i == 0 or command[i - 1].lower() != '-file'):
            raise ValueError('검사 스크립트 경로나 검사 종류가 현재 프로젝트와 다릅니다.')
        options = command[i + 1:]
        if options and not (len(options) == 2 and options[0].lower() == '-projectroot' and
                            norm(os.path.join(root, options[1])) == norm(root)):
            raise ValueError('현재 프로젝트 루트에서 실행한 검사만 기록할 수 있습니다.')
        return 'harness' if kind == 'structure' else kind
    if kind in {'compile', 'test', 'csharp-compile', 'csharp-test'}:
        action = kind.removeprefix('csharp-')
        if action == 'compile' and executable in {'dotnet', 'msbuild'} and has_vstest_target(command[1:]):
            raise ValueError('MSBuild VSTest 타깃은 C# 컴파일 검사로 기록할 수 없습니다.')
        if executable in {'dotnet', 'msbuild'} and any(
                Path(arg).suffix.lower() in {'.fsproj', '.vbproj', '.vcxproj'} for arg in command[1:]):
            raise ValueError('다른 언어의 프로젝트는 C# 검사로 기록할 수 없습니다.')
        if executable == 'dotnet':
            actions = {'build': 'compile', 'msbuild': 'compile', 'test': 'test', 'vstest': 'test'}
            if len(command) < 2 or actions.get(command[1].lower()) != action:
                raise ValueError('dotnet 명령과 검사 종류가 일치하지 않습니다.')
            return 'csharp-' + action
        if unity or executable in {'msbuild', 'csc', 'mcs'}:
            if unity:
                runs_tests = '-runtests' in {arg.lower() for arg in command[1:]}
                if runs_tests != (action == 'test'):
                    raise ValueError('Unity -runTests 실행과 검사 종류가 일치해야 합니다.')
            if not unity and action != 'compile':
                raise ValueError('컴파일러 실행은 테스트 결과로 기록하지 않습니다.')
            return 'csharp-' + action
        if kind.startswith('csharp-'):
            # 다른 언어의 실행기와 임의 셸 명령은 C# 검사로 재분류하지 않는다.
            if (executable not in {'pwsh', 'powershell'} or len(command) < 4 or
                    [arg.lower() for arg in command[1:3]] != ['-noprofile', '-file'] or
                    Path(command[3]).suffix.lower() != '.ps1' or not (Path(root) / command[3]).is_file()):
                raise ValueError('C# 검사에는 해당 도구나 현재 프로젝트의 PowerShell 검사 스크립트가 필요합니다.')
    return kind

def auto_check(command, root):
    """단독 명령을 인수 단위로 읽고 실행기와 같은 대상 검사를 거친다."""
    command = re.sub(r'^&\s+', '', command.strip())
    if not command or any(ch in command for ch in '\n\r;&|<>`$'):
        return None
    try:
        lexer = shlex.shlex(command, posix=True)
        lexer.escape = ''  # Windows 경로의 역슬래시는 보존한다.
        lexer.whitespace_split = True
        lexer.commenters = ''
        argv = list(lexer)
        if not argv:
            return None
        executable = Path(argv[0]).name.lower().removesuffix('.exe')
        args = [arg.lower() for arg in argv[1:]]
        if executable == 'pwsh' and len(args) == 3 and args[:2] == ['-noprofile', '-file']:
            return project_script(argv[3], root), argv
        if executable == 'git':
            if len(args) == 4 and argv[1] == '-C' and norm(os.path.join(root, argv[2])) == norm(root):
                args = args[2:]
            return ('diff', argv) if args == ['diff', '--check'] else None
        if executable == 'pytest' or (executable in {'python', 'python3'} and
                                     args[:2] in (['-m', 'pytest'], ['-m', 'unittest'])):
            kind = 'test'
        elif args and args[0] == 'test' and executable in {'dotnet', 'cargo', 'go', 'npm'}:
            kind = 'test'
        elif args and (executable, args[0]) in {('dotnet', 'build'), ('cargo', 'check')}:
            kind = 'compile'
        else:
            return None
        return execution_kind(kind, argv, root), argv
    except (OSError, ValueError, RuntimeError):
        return None

def auto_kind(command, root='.'):
    return (auto_check(command, root) or (None, ()))[0]

def dotnet_test_builds_current_source(command):
    if command[1].lower() != 'test':
        return False
    for index, arg in enumerate(command[2:], 2):
        option, _, value = arg.lower().replace('=', ':', 1).partition(':')
        if option in {'--no-build', '--test-modules'} or Path(arg).suffix.lower() in {'.dll', '.exe'}:
            return False
        if option in {'-p', '/p', '-property', '/property', '--property'}:
            if not value and index + 1 < len(command):
                value = command[index + 1].lower()
            if re.search(r'(?:^|[;,])\s*(?:(?:vstestnobuild|skipcompilerexecution)\s*[:=]\s*true|'
                         r'buildprojectreferences\s*[:=]\s*false)\s*(?:$|[;,])', value):
                return False
    return True

def dotnet_test_has_current_passes(output):
    # VSTest가 실행한 각 DLL이 같은 명령에서 먼저 빌드된 경로인지 확인한다.
    built = set()
    saw_test_run = False
    test_output = []
    for line in output.splitlines():
        built_dll = re.fullmatch(r'[ \t]+[^>]+ -> (.+\.dll)[ \t]*', line, re.I)
        if built_dll:
            built.add(norm(built_dll[1]))
            continue
        test_run = re.fullmatch(r'[ \t]*(?:Test run for (.+\.dll) \([^()]+\)'
                                r'|(.+\.dll)\([^()]+\)에 대한 테스트 실행)[ \t]*', line, re.I)
        if test_run:
            if norm(test_run[1] or test_run[2]) not in built:
                return False
            saw_test_run = True
        elif saw_test_run:
            test_output.append(line)

    # VSTest 기본 요약과 상세 요약에서 실제 통과 건수를 확인한다.
    return bool(re.search(
        r'^[ \t]*Passed![ \t]+-[ \t]+Failed:[ \t]*0,[ \t]*Passed:[ \t]*[1-9]\d*,'
        r'[ \t]*Skipped:[ \t]*\d+,[ \t]*Total:[ \t]*[1-9]\d*\b'
        r'|^[ \t]*Test Run Successful\.[ \t]*\r?\n[ \t]*Total tests:[ \t]*[1-9]\d*[ \t]*\r?\n'
        r'[ \t]*Passed:[ \t]*[1-9]\d*[ \t]*$'
        r'|^[ \t]*통과!?[ \t]+-[ \t]+실패:[ \t]*0,[ \t]*통과:[ \t]*[1-9]\d*,'
        r'[ \t]*건너뜀:[ \t]*\d+,[ \t]*전체:[ \t]*[1-9]\d*\b'
        r'|^[ \t]*테스트를 실행했습니다\.[ \t]*\n[ \t]*총 테스트 수:[ \t]*[1-9]\d*[ \t]*\n'
        r'[ \t]*통과:[ \t]*[1-9]\d*[ \t]*$', '\n'.join(test_output), re.MULTILINE))

def unity_test_report(command):
    if Path(command[0]).stem.lower() not in {'unity', 'unity-editor'}:
        return None
    paths = []
    for index, arg in enumerate(command[1:], 1):
        option, separator, value = arg.partition('=')
        if option.lower() == '-testresults':
            value = value if separator else (command[index + 1] if index + 1 < len(command) else '')
            if value and not value.startswith('-'):
                paths.append(Path(value))
    return paths[0] if len(paths) == 1 else None

def report_mtime(path):
    try:
        return path.stat().st_mtime_ns if path is not None else None
    except OSError:
        return None

def csharp_test_unavailable(command, output='', report=None, previous_mtime=None, started_ns=0):
    executable = Path(command[0]).stem.lower()
    if executable == 'dotnet':
        if not dotnet_test_builds_current_source(command):
            return '현재 수정본의 빌드를 확인할 수 없는 C# 테스트입니다.'
        if dotnet_test_has_current_passes(output):
            return None
    elif report is not None:
        mtime = report_mtime(report)
        if mtime is not None and mtime != previous_mtime and mtime >= started_ns:
            try:
                result = ElementTree.parse(report).getroot()
                if (result.tag == 'test-run' and result.get('result') == 'Passed' and
                        int(result.get('passed', '0')) > 0 and result.get('failed') == '0'):
                    return None
            except (OSError, ElementTree.ParseError, ValueError):
                pass
    return '이번 C# 테스트의 빌드와 실제 통과 건수를 확인할 수 없습니다.'

def run_dotnet_test(command):
    # 기존 실행기처럼 로그를 바로 전달하고, 통과 요약 판정에 사용한다.
    output = []
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          encoding='utf-8', errors='replace') as process:
        for line in process.stdout:
            print(line, end='', flush=True)
            output.append(line)
        return process.wait(), ''.join(output)

def is_legacy_csharp_pass(receipt):
    return (receipt['kind'] == 'csharp-test' and receipt['outcome'] == 'pass' and
            receipt.get('csharp_test_verified') is not True)

def record_check(state, kind, outcome, files, label, started, finished, receipt=None):
    results = state.setdefault('check_results', {})
    previous = results.get(kind)
    if previous and (previous['started'], previous['finished']) > (started, finished):
        return False
    record = {'kind': kind, 'outcome': outcome, 'files': files, 'label': label[:300], 'started': started, 'finished': finished}
    if receipt:
        record['receipt'] = receipt
    results[kind] = record
    state['checks'][KIND_CATEGORY[kind]] = record.copy()
    return True

def hook(payload):
    event = payload.get('hook_event_name')
    if event not in {'PreToolUse', 'PostToolUse', 'Stop'}:
        return {}
    root = norm(payload.get('cwd') or os.getcwd())
    session = payload.get('session_id')
    if not session:
        return {'systemMessage': '검증 훅: session_id가 없어 상태 기록을 건너뛰었습니다.'}
    turn = payload.get('turn_id') or ''
    state_path = session_state_path(root, session, turn)
    with lock(state_path.with_suffix('.lock')):
        state = json.loads(state_path.read_text(encoding='utf-8')) if state_path.exists() else None
        if state and state['closed'] and event == 'Stop':
            return {}
        fresh = not state or state['closed']
        if fresh and event != 'PreToolUse':
            # A missing pre baseline cannot distinguish pre-existing user work.
            return {'systemMessage': '검증 훅: 수정 전 기준점이 없어 이번 호출의 변경을 자동 판정하지 않았습니다.'} if event == 'PostToolUse' else {}
        paths = explicit_paths(payload) if event != 'Stop' else []
        tracked = list(set(paths) | set(state['changed'] if state and not fresh else []))
        snapshot, issues = scan(root, tracked)
        if fresh:
            state = {'root': root, 'run_id': uuid.uuid4().hex, 'turn': turn, 'snapshot': snapshot, 'changed': [], 'checks': {}, 'pending': {}, 'continued': False, 'closed': False, 'issues': issues}
        else:
            # Pre callbacks also catch changes made between tools by another process.
            refresh(state, snapshot, issues)
        output = {}
        if event == 'PreToolUse':
            check_cwd = tool_cwd(payload)
            state['pending'][payload.get('tool_use_id', 'latest')] = {'files': fingerprints(state), 'started': time.time(), 'cwd': check_cwd}
            if fresh:
                token = state_path.stem + ':' + state['run_id']
                output = {'hookSpecificOutput': {'hookEventName': event, 'additionalContext': '개인 검증 훅이 변경 추적을 시작했습니다. 부모 검증 토큰: ' + token + '. 위임 검사에는 check.py --parent-token <이 토큰> --kind <종류> -- <실제 명령>을 전달하고 완료 후 verification.py import-check --parent-token <토큰> --receipt <영수증 ID>로 승계하세요. 일반 검증은 check.py --kind structure|design|compile|test|csharp-compile|csharp-test|unity|review -- <실제 명령>으로 기록합니다. 사용 안내: ' + GUIDE + '. 훅은 검사를 자동 실행하지 않습니다.'}}
        elif event == 'PostToolUse':
            pending = state['pending'].pop(payload.get('tool_use_id', 'latest'), None)
            response = payload.get('tool_response')
            command = str(tool_input(payload).get('command', tool_input(payload).get('cmd', '')))
            # 다른 작업 폴더에서도 영수증의 cwd와 실행 cwd는 서로 일치할 수 있다.
            if not pending or pending['cwd'] != root or tool_cwd(payload) != root:
                atomic_json(state_path, state)
                return {}
            check = auto_check(command, root) if payload.get('tool_name') in {'Bash', 'exec_command', 'PowerShell'} else None
            kind, argv = check or (None, ())
            outcome, label = None, ''
            if kind and exit_code(response) is not None:
                if kind == 'structure':
                    kind = 'harness'
                outcome = 'pass' if exit_code(response) == 0 else 'fail'
                label = 'completed ' + kind + ' command'
                if kind == 'csharp-test' and outcome == 'pass':
                    reason = csharp_test_unavailable(argv, console_output(response))
                    if reason:
                        outcome, label = 'unavailable', reason
            # Runner receipts are local execution records, not model-written "pass" text.
            for receipt_id in re.findall(r'CODEX_VERIFICATION_RECEIPT=([a-f0-9]{32})', response_text(response)):
                receipt_path = STORE / 'receipts' / (receipt_id + '.json')
                if not receipt_path.exists():
                    continue
                receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
                if (not receipt.get('parent_token') and receipt['cwd'] == root and
                        pending['started'] <= receipt['started'] <= receipt.get('finished', 0) <= time.time()):
                    if is_legacy_csharp_pass(receipt):
                        continue
                    kind, outcome, label = receipt['kind'], receipt['outcome'], receipt['label']
                    break
            if kind and outcome:
                now = fingerprints(state, kind)
                before = {p: h for p, h in pending['files'].items() if in_scope(p, root, kind)}
                # If a check generates or changes relevant files, its previous state isn't verified.
                stable = before == now
                result = outcome if stable else 'stale'
                if not before and not now:
                    message = f'검증 훅: {kind} 검사 범위에 변경 파일이 없어 기록을 생략했습니다.'
                else:
                    recorded = record_check(state, kind, result, now if stable else before, label, pending['started'], time.time())
                    message = f'검증 기록: {kind} / {result if recorded else "older result ignored"}. 검사 실행 중 관련 파일이 달라지면 통과 기록은 무효입니다.'
                output = {'hookSpecificOutput': {'hookEventName': event, 'additionalContext': message}}
        else:
            files = fingerprints(state)
            missing = []
            for cat in sorted({category(p, root) for p in files}):
                needed = {p: h for p, h in files.items() if category(p, root) == cat}
                check = state['checks'].get(cat, {})
                results = {k: r for k, r in state.get('check_results', {}).items() if KIND_CATEGORY[k] == cat}
                # 좁은 하네스 검사를 나중에 실행해도 전체 문서 검사 근거는 유지한다.
                covered = any(r['outcome'] == 'pass' and r['files'] == needed for r in results.values())
                if check.get('outcome') != 'pass' or (check.get('files') != needed and not covered):
                    status = check.get('outcome', 'missing')
                    missing.append(cat + ':' + ('stale' if status == 'pass' else status))
                for kind, result in results.items():
                    if result['outcome'] == 'pass':
                        continue
                    scope = {p: h for p, h in needed.items() if in_scope(p, root, kind)}
                    if scope and result['files'] == scope:
                        note = cat + ':' + kind + ':' + result['outcome']
                        if note not in missing:
                            missing.append(note)
            if state['issues']:
                missing.append('tracking:partial')
            if files and missing and not payload.get('stop_hook_active', False) and not state['continued']:
                state['continued'] = True
                paths_note = ', '.join(Path(p).name for p in files)[:600]
                output = {'decision': 'block', 'reason': '개인 검증 훅: 최종 변경본의 검증 근거를 보완하세요 (' + ', '.join(missing) + '). 변경: ' + paths_note + '. 기존 프로젝트 절차에 맞는 필요한 검사만 실행하세요. 검증 기록 방법은 ' + GUIDE + '를 참고하세요. 실제 Unity/MCP 결과를 얻었다면 그 근거를 보고하고, 도구·환경 부족 또는 범위상 실행할 수 없으면 이유와 미검증 범위를 최종 답변에 명시하세요. 통과를 만들어 쓰거나 설치·설정 변경으로 확대하지 마세요. 이 훅은 한 번만 보완을 요청합니다.'}
            else:
                state['closed'] = True
                state['continued'] = False
                state['pending'] = {}
                state['snapshot'] = {}
                if missing:
                    output = {'systemMessage': '개인 검증 훅: 남은 검증 상태 ' + ', '.join(missing) + '. 실제 검증 결과와 실패·불가·미검증 범위를 최종 답변에 명시하세요. 추가 자동 재시도는 없습니다.'}
                    if state['issues']:
                        output['systemMessage'] += ' 파일 탐색이 불완전해 감지하지 못한 변경이 있을 수 있습니다. 작업 범위와 실제 변경을 직접 확인하세요.'
        atomic_json(state_path, state)
        return output

def parent_path(token):
    if not re.fullmatch(r'[a-f0-9]{64}:[a-f0-9]{32}', token):
        raise ValueError('invalid parent token')
    return STORE / 'sessions' / (token.split(':')[0] + '.json')

def read_parent(path, token):
    state = json.loads(path.read_text(encoding='utf-8'))
    if state.get('closed') or state.get('run_id') != token.split(':')[1]:
        raise ValueError('parent task has ended or changed')
    if state.get('root') != norm(os.getcwd()):
        raise ValueError('run from the exact parent project cwd')
    snapshot, issues = scan(state['root'], state['changed'])
    refresh(state, snapshot, issues)
    atomic_json(path, state)
    if state['issues']:
        raise ValueError('parent file tracking is incomplete')
    return state

def parent_fingerprints(token, kind):
    path = parent_path(token)
    with lock(path.with_suffix('.lock')):
        state = read_parent(path, token)
        return fingerprints(state, kind)

def import_check(argv):
    parser = argparse.ArgumentParser(description='Import a completed delegated check into its still-active parent task.')
    parser.add_argument('--parent-token', required=True)
    parser.add_argument('--receipt', required=True)
    args = parser.parse_args(argv)
    try:
        path = parent_path(args.parent_token)
        if not re.fullmatch(r'[a-f0-9]{32}', args.receipt):
            raise ValueError('invalid receipt ID')
        receipt = json.loads((STORE / 'receipts' / (args.receipt + '.json')).read_text(encoding='utf-8'))
        if receipt.get('parent_token') != args.parent_token or receipt.get('cwd') != norm(os.getcwd()):
            raise ValueError('receipt belongs to another project or task')
        kind = receipt['kind']
        if kind not in KIND_CATEGORY or receipt.get('outcome') not in {'pass', 'fail', 'unavailable'}:
            raise ValueError('unsupported check result')
        if is_legacy_csharp_pass(receipt):
            raise ValueError('C# 테스트의 실행·빌드 근거가 없는 이전 영수증입니다.')
        if not isinstance(receipt.get('finished'), (int, float)) or not receipt['started'] <= receipt['finished'] <= time.time():
            raise ValueError('check has not completed')
        if receipt['outcome'] == 'pass' and receipt.get('exit_code') != 0:
            raise ValueError('successful process exit is missing')
        with lock(path.with_suffix('.lock')):
            state = read_parent(path, args.parent_token)
            now = fingerprints(state, kind)
            if not now or receipt.get('before') != receipt.get('after') or receipt.get('after') != now:
                raise ValueError('check scope or final file hashes changed')
            if not record_check(state, kind, receipt['outcome'], now, receipt['label'], receipt['started'], receipt['finished'], args.receipt):
                raise ValueError('a newer result for this check kind is already recorded')
            atomic_json(path, state)
        print('Imported delegated check: ' + kind + ' / ' + receipt['outcome'])
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print('Delegated check rejected: ' + str(error), file=sys.stderr)
        return 2

def run_check(argv):
    parser = argparse.ArgumentParser(description='Execute an explicitly chosen check and emit an execution receipt.')
    parser.add_argument('--kind', required=True, choices=[kind for kind in KIND_CATEGORY if kind != 'harness'])
    parser.add_argument('--label', default='')
    parser.add_argument('--unavailable', metavar='REASON')
    parser.add_argument('--parent-token', help='Exact token emitted by the parent PreToolUse hook; execute from the parent cwd.')
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if args.unavailable and command:
        parser.error('--unavailable does not execute a command')
    if not command and not args.unavailable:
        parser.error('provide -- <command> or --unavailable <reason>')
    try:
        kind = execution_kind(args.kind, command, os.getcwd())
    except (ValueError, OSError, RuntimeError) as error:
        parser.error(str(error))
    receipt = {'kind': kind, 'started': time.time(), 'cwd': norm(os.getcwd()), 'label': args.label or (Path(command[0]).name if command else args.unavailable)}
    if args.parent_token:
        try:
            receipt['before'] = parent_fingerprints(args.parent_token, kind)
        except (OSError, ValueError, KeyError) as error:
            print('Delegated check rejected before execution: ' + str(error), file=sys.stderr)
            return 2
        receipt['parent_token'] = args.parent_token
    try:
        report = unity_test_report(command) if command and kind == 'csharp-test' else None
        previous_mtime = report_mtime(report)
        execution_started_ns = time.time_ns()
        output = ''
        if kind == 'csharp-test' and command and Path(command[0]).stem.lower() == 'dotnet':
            code, output = run_dotnet_test(command)
        else:
            code = subprocess.call(command) if command else 0
        receipt['outcome'] = 'unavailable' if args.unavailable else ('pass' if code == 0 else 'fail')
        if kind == 'csharp-test' and receipt['outcome'] == 'pass':
            reason = csharp_test_unavailable(command, output, report, previous_mtime, execution_started_ns)
            if reason:
                receipt['outcome'] = 'unavailable'
                receipt['label'] = reason
                print(reason, file=sys.stderr)
            else:
                receipt['csharp_test_verified'] = True
    except OSError as error:
        code = 127
        receipt['outcome'] = 'unavailable'
        receipt['label'] = str(error)
        print(str(error), file=sys.stderr)
    receipt['exit_code'] = code
    receipt['finished'] = time.time()
    if args.parent_token:
        try:
            receipt['after'] = parent_fingerprints(args.parent_token, kind)
        except (OSError, ValueError, KeyError) as error:
            receipt['after'] = None
            receipt['tracking_error'] = str(error)[:300]
    receipt_id = uuid.uuid4().hex
    atomic_json(STORE / 'receipts' / (receipt_id + '.json'), receipt)
    print('\nCODEX_VERIFICATION_RECEIPT=' + receipt_id, flush=True)
    return 2 if command and code == 0 and receipt['outcome'] == 'unavailable' else code

def main():
    if len(sys.argv) > 1 and sys.argv[1] == 'check':
        return run_check(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == 'import-check':
        return import_check(sys.argv[2:])
    sys.stdin.reconfigure(encoding='utf-8')
    try:
        payload = json.loads(sys.stdin.read())
        output = hook(payload)
    except Exception as error:
        # Bookkeeping failures cannot block unrelated tools or loop a Stop continuation.
        output = {'systemMessage': '개인 검증 훅 기록 실패: ' + type(error).__name__ + '. 실제 검사 결과를 직접 확인·보고하세요.'}
    print(json.dumps(output, ensure_ascii=True), flush=True)
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
