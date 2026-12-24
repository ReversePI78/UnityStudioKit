"""Git source management and explicitly approved common-harness promotion.

Python 3.12+, Git and PowerShell 7. No watcher, global settings or credential storage.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import uuid
from urllib.parse import urlsplit

import setup_harness as installer

PACKAGE = Path(__file__).resolve().parents[1]
CONFIG = 'harness-repository.json'


def git(root, *args, optional=False):
    env = os.environ.copy()
    env.update(GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never', GIT_LITERAL_PATHSPECS='1')
    result = subprocess.run(['git', '-C', str(root), *args], env=env, capture_output=True)
    if result.returncode and not optional:
        detail = result.stderr.decode('utf-8', errors='replace').strip()
        raise RuntimeError(f'Git {args[0]} failed: {detail}')
    return result


def output(root, *args, optional=False):
    return git(root, *args, optional=optional).stdout.decode('utf-8').strip()


def repository_id(value):
    if Path(value).is_absolute():
        return str(Path(value).resolve()).casefold()
    if value.startswith('git@github.com:'):
        name = value[len('git@github.com:'):]
        if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?', name):
            raise ValueError('Invalid GitHub SSH URL.')
        return 'github.com/'+name.removesuffix('.git').casefold()
    parsed = urlsplit(value)
    if parsed.scheme:
        if parsed.scheme != 'https' or parsed.hostname != 'github.com' or parsed.username or parsed.password or parsed.port or parsed.query or parsed.fragment:
            raise ValueError('Use a credential-free GitHub HTTPS or SSH URL.')
        name = parsed.path.strip('/').removesuffix('.git')
        if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', name):
            raise ValueError('Invalid GitHub repository URL.')
        return 'github.com/'+name.casefold()
    # Absolute local Git remotes support offline verification and local reuse.
    raise ValueError('Local repository paths must be absolute.')


def configuration(root= None):
    root = Path(root or PACKAGE)
    value = json.loads((root/CONFIG).read_text(encoding='utf-8'))
    if value.get('schema') != 1:
        raise ValueError('Unsupported source repository configuration.')
    repository_id(value['repository'])
    if git(root, 'check-ref-format', '--branch', value['branch'], optional=True).returncode:
        raise ValueError('Invalid source branch.')
    return value


def source_repository(root=None):
    root = Path(root or PACKAGE).resolve()
    if Path(output(root, 'rev-parse', '--show-toplevel')).resolve() != root:
        raise ValueError('Use the separate harness repository root.')
    config = configuration(root)
    for verb in ('--all',):
        urls = output(root, 'remote', 'get-url', verb, 'origin').splitlines()
        pushes = output(root, 'remote', 'get-url', '--push', verb, 'origin').splitlines()
        if len(urls) != 1 or len(pushes) != 1 or any(repository_id(u) != repository_id(config['repository']) for u in urls+pushes):
            raise ValueError('Source fetch/push remote differs from the approved repository.')
    if output(root, 'symbolic-ref', '--short', 'HEAD') != config['branch']:
        raise ValueError('Source branch differs from the configured branch.')
    return config


def head(root= None):
    result = git(root or PACKAGE, 'rev-parse', '--verify', 'HEAD', optional=True)
    return result.stdout.decode().strip() if result.returncode == 0 else None


def remote_head(root= None):
    root = Path(root or PACKAGE)
    config = source_repository(root)
    ref = 'refs/heads/'+config['branch']
    text = output(root, 'ls-remote', '--heads', 'origin', ref)
    if not text:
        return None
    rows = text.splitlines()
    if len(rows) != 1 or rows[0].split()[1] != ref:
        raise ValueError('Ambiguous remote branch.')
    commit = rows[0].split()[0]
    git(root, 'fetch', '--no-tags', 'origin', ref)
    if output(root, 'rev-parse', 'FETCH_HEAD') != commit:
        raise ValueError('Remote changed during fetch; inspect again.')
    return commit


def changed_paths(root= None):
    root = root or PACKAGE
    staged = git(root, 'diff', '--cached', '--name-only', '-z').stdout
    if staged:
        raise ValueError('Existing staged changes must be preserved; resolve scope before publishing.')
    unstaged = git(root, 'diff', '--name-only', '-z').stdout
    untracked = git(root, 'ls-files', '--others', '--exclude-standard', '-z').stdout
    return {p.decode('utf-8') for p in (unstaged+untracked).split(b'\0') if p}


def connect(repository, branch='main', username=None, author_name=None, author_email=None):
    repository_id(repository)
    if git(PACKAGE, 'check-ref-format', '--branch', branch, optional=True).returncode:
        raise ValueError('Invalid branch.')
    existing = git(PACKAGE, 'rev-parse', '--show-toplevel', optional=True)
    if existing.returncode == 0:
        if Path(existing.stdout.decode().strip()).resolve() != PACKAGE.resolve():
            raise ValueError('Source is inside an unrelated Git repository.')
        current = output(PACKAGE, 'remote', 'get-url', 'origin', optional=True)
        if current and repository_id(current) != repository_id(repository):
            raise ValueError('Existing origin is different; do not overwrite it.')
        if output(PACKAGE, 'symbolic-ref', '--short', 'HEAD') != branch:
            raise ValueError('Existing branch is different; do not switch it automatically.')
    else:
        git(PACKAGE, 'init', '-b', branch)
    if not output(PACKAGE, 'remote', 'get-url', 'origin', optional=True):
        git(PACKAGE, 'remote', 'add', 'origin', repository)
    if username:
        git(PACKAGE, 'config', '--local', 'credential.username', username)
    if author_name:
        git(PACKAGE, 'config', '--local', 'user.name', author_name)
    if author_email:
        git(PACKAGE, 'config', '--local', 'user.email', author_email)
    value = {'schema': 1, 'repository': repository, 'branch': branch}
    path = installer.safe(PACKAGE, CONFIG)
    if path.exists() and json.loads(path.read_text(encoding='utf-8')) != value:
        raise ValueError('Existing repository configuration differs.')
    if not path.exists():
        installer.atomic_write(path, json.dumps(value, indent=2).encode()+b'\n', [])
    return {'source': str(PACKAGE), **value, 'remote_commit': remote_head()}


def fetch(repository, destination, branch='main', username=None):
    repository_id(repository)
    if username is not None and not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})', username):
        raise ValueError('Use a GitHub account name, not a credential.')
    root = Path(destination).resolve()
    if root.exists() and any(root.iterdir()):
        config = source_repository(root)
        if repository_id(config['repository']) != repository_id(repository) or config['branch'] != branch:
            raise ValueError('Destination belongs to a different source.')
        if output(root, 'status', '--porcelain'):
            raise ValueError('Local source changes exist; do not overwrite them with an update.')
        if username:
            git(root, 'config', '--local', 'credential.username', username)
        remote = remote_head(root)
        if remote is None:
            raise ValueError('Remote source has not been published yet.')
        if git(root, 'merge-base', '--is-ancestor', head(root), remote, optional=True).returncode:
            raise ValueError('Local source is ahead or diverged; reconcile before updating.')
        git(root, 'merge', '--ff-only', remote)
    else:
        root.parent.mkdir(parents=True, exist_ok=True)
        account = ['--config', 'credential.username='+username] if username else []
        git(root.parent, 'clone', *account, '--single-branch', '--branch', branch, repository, str(root))
        config = source_repository(root)
        if repository_id(config['repository']) != repository_id(repository) or config['branch'] != branch:
            raise ValueError('Cloned package configuration does not match the requested source.')
    return {'source': str(root), 'repository': repository, 'branch': branch, 'commit': head(root)}


def private_path(rel):
    """원본 게시와 역반영에 동일한 개인 파일 제외 기준을 적용한다."""
    forbidden = {'.git', '__pycache__', 'auth.json', 'credentials.json', 'credentials', 'history.jsonl', 'sessions',
                 'logs', 'state', 'backups', 'receipts', 'id_rsa', 'id_ed25519'}
    return any(part.casefold() in forbidden or part.startswith(('.harness-', '.env')) for part in Path(rel).parts) or Path(rel).suffix.casefold() in {'.pem', '.key', '.pfx', '.p12', '.db', '.sqlite', '.sqlite3'}


def common_path(rel):
    if private_path(rel) or rel == '.codex/agents/harness_reviewer.toml':
        return False
    if rel in {'AGENTS.md', 'CLAUDE.md'}:
        return True
    if rel.startswith('.codex/'):
        return rel in {'.codex/AGENTS.md', '.codex/README.md', '.codex/config.toml', '.codex/hooks.json', '.codex/agents/.gitkeep'} or (
            rel.startswith(('.codex/agents/', '.codex/hooks/')) and Path(rel).suffix.casefold() in {'.md', '.toml', '.py', '.ps1', '.json'})
    if rel.startswith('.claude/'):
        # 개인 설정과 생성본은 프로젝트에서 통째로 역반영하지 않는다.
        return rel in {'.claude/hooks/run-verification.sh', '.claude/hooks/post-tool-failure.py'}
    return rel.startswith(('.agents/skills/', 'scripts/ai/')) or rel in {
        'docs/ai/CODING_CONVENTIONS.md', 'docs/ai/CODING_EXAMPLES.md', 'docs/ai/UNITY.md', 'docs/ai/PLANS.md'}


def source_files():
    installer.PACKAGE = PACKAGE
    return installer.inventory()


def backup_files(before, backup_root=None, project=None):
    base = Path(backup_root) if backup_root else Path(os.environ.get('LOCALAPPDATA') or tempfile.gettempdir())/'CodexHarness/backups/source'
    base = base.resolve()
    if base.is_relative_to(PACKAGE.resolve()) or (project and base.is_relative_to(Path(project).resolve())):
        raise ValueError('Backups must be outside both source and project.')
    backup = base/uuid.uuid4().hex
    backup.mkdir(parents=True)
    journal = []
    for i, (path, data) in enumerate(before):
        if data is not None:
            (backup/f'{i}.before').write_bytes(data)
        journal.append({'path': str(path), 'backup': f'{i}.before' if data is not None else None})
    (backup/'journal.json').write_text(json.dumps(journal, ensure_ascii=False, indent=2), encoding='utf-8')
    return backup


def bind(project, backup_root=None):
    """Record existing project content without installing or rewriting its harness."""
    config = source_repository()
    installer.PACKAGE = PACKAGE
    root = installer.project_root(project)
    state_path = installer.safe(root, installer.STATE)
    original = installer.read(state_path)
    if original is not None:
        state = json.loads(original)
        if state.get('project') != str(root) or state.get('schema') != 1:
            raise ValueError('Existing project state does not match.')
        old = state.get('repository')
        if old and repository_id(old['repository']) != repository_id(config['repository']):
            raise ValueError('Existing source binding differs.')
    else:
        state = {'schema': 1, 'project': str(root), 'files': {}, 'mode': 'bound', 'git_exclude': None}
    files = source_files()
    snapshot = {}
    # Existing baselines survive rebinds; otherwise pending project changes would disappear.
    for rel, data in files.items():
        current = installer.read(installer.safe(root, rel))
        snapshot[rel] = installer.sha(current) if current is not None else None
        if current is not None and rel not in state['files']:
            state['files'][rel] = {'source': installer.encode(data), 'installed': installer.encode(current), 'installed_hash': installer.sha(current)}
    state.update(source=str(PACKAGE), repository=config)
    state.setdefault('version', (PACKAGE/'VERSION').read_text().strip())
    state.setdefault('source_commit', head())
    desired = json.dumps(state, ensure_ascii=False, indent=2).encode()
    backup = backup_files([(state_path, original)], backup_root, root)
    if installer.read(state_path) != original or any(installer.digest(installer.safe(root, p)) != h for p, h in snapshot.items()):
        raise ValueError('Project changed during binding; inspect again.')
    installer.atomic_write(state_path, desired, [])
    return {'project': str(root), 'source': str(PACKAGE), 'backup': str(backup), 'status': 'bound', 'changed': [installer.STATE]}


def plan_path(path, project=None):
    path = Path(path).resolve()
    if path.is_relative_to(PACKAGE.resolve()) or (project and path.is_relative_to(Path(project).resolve())):
        raise ValueError('Prepared plans must be outside project and source.')
    return path


def save_plan(path, plan):
    installer.atomic_write(Path(path), json.dumps(plan, ensure_ascii=False, indent=2).encode(), [])


def prepare_promote(project, files, version, plan):
    config = source_repository()
    installer.PACKAGE = PACKAGE
    root = installer.project_root(project)
    path = installer.safe(root, installer.STATE)
    state = json.loads(path.read_text(encoding='utf-8'))
    if state.get('schema') != 1 or state.get('project') != str(root):
        raise ValueError('Missing or mismatched installed baseline; bind before making changes.')
    old_repo = state.get('repository')
    if old_repo and repository_id(old_repo['repository']) != repository_id(config['repository']):
        raise ValueError('Project belongs to another harness source.')
    current_version = (PACKAGE/'VERSION').read_text().strip()
    if not re.fullmatch(r'\d+\.\d+\.\d+', version) or tuple(map(int, version.split('.'))) <= tuple(map(int, current_version.split('.'))):
        raise ValueError('Specify a new, higher semantic version.')
    entries = {}
    for rel in sorted(set(files)):
        installer.safe(root, rel)
        target = installer.safe(PACKAGE/'template', rel)
        if not common_path(rel):
            raise ValueError(f'Project records/runtime data cannot be promoted: {rel}')
        local = installer.read(installer.safe(root, rel))
        if local is None:
            raise ValueError('Automatic promotion does not delete source files.')
        original = installer.read(target)
        record = state['files'].get(rel)
        if record and 'installed' not in record:
            raise ValueError('Older state lacks installed content. Supply a reviewed baseline before changing this file.')
        baseline = installer.decode(record['installed']) if record else None
        if baseline is None and original is not None:
            raise ValueError('Existing file has no installed baseline; do not export the whole project file.')
        if local == baseline:
            candidate = original
        elif baseline is None:
            candidate = local
        else:
            # A Windows editor may rewrite LF/CRLF without changing policy content.
            # Compare text consistently, then keep the canonical source newline style.
            try:
                normalized = [data.decode('utf-8').replace('\r\n', '\n').encode('utf-8') for data in (baseline, local, original or b'')]
                candidate = installer.merge_lines(*normalized)
                if candidate is not None and original and b'\r\n' in original:
                    candidate = candidate.replace(b'\n', b'\r\n')
            except UnicodeError:
                candidate = None
        if candidate is not None:
            installer.syntax(rel, candidate)
        entries[rel] = {'project_hash': installer.sha(local), 'source_hash': installer.sha(original) if original is not None else None,
                        'status': 'conflict' if candidate is None else ('unchanged' if candidate == original else 'update'),
                        'content': installer.encode(candidate) if candidate is not None else None}
    value = {'schema': 1, 'kind': 'promotion', 'source': str(PACKAGE), 'project': str(root), 'repository': config,
             'source_commit': head(), 'source_id': installer.source_id(source_files()), 'state_hash': installer.digest(path),
             'old_version': current_version, 'new_version': version, 'files': entries}
    save_plan(plan_path(plan, root), value)
    return {p: e['status'] for p, e in entries.items()}


def load_plan(path, kind):
    value = json.loads(Path(path).read_text(encoding='utf-8'))
    if value.get('schema') != 1 or value.get('kind') != kind or value.get('source') != str(PACKAGE):
        raise ValueError('Plan does not belong to this source or operation.')
    if source_repository() != value['repository']:
        raise ValueError('Source connection changed; inspect again.')
    return value


def resolve_promotion(plan, rel, content_file):
    value = load_plan(plan, 'promotion')
    if rel not in value['files'] or value['files'][rel]['status'] != 'conflict':
        raise ValueError('Resolve only listed conflicts.')
    data = Path(content_file).read_bytes()
    installer.syntax(rel, data)
    value['files'][rel].update(status='resolved', content=installer.encode(data))
    save_plan(plan, value)


def claude_derivatives(changes):
    """격리된 복사본에서 파생 파일을 만들고 원본 변경 트랜잭션에 포함한다."""
    trigger = ('template/.agents/skills/', 'template/.codex/agents/', 'template/scripts/ai/sync-claude.ps1')
    if not (PACKAGE/'template/scripts/ai/sync-claude.ps1').is_file() or not any(
            p.relative_to(PACKAGE).as_posix().startswith(trigger) for p in changes):
        return {}
    with tempfile.TemporaryDirectory(prefix='harness-claude-derive-') as folder:
        staged = Path(folder)/'template'
        shutil.copytree(PACKAGE/'template', staged, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        for path, content in changes.items():
            if path.is_relative_to(PACKAGE/'template'):
                target = installer.safe(staged, path.relative_to(PACKAGE/'template').as_posix())
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
        result = subprocess.run([installer.find_pwsh(), '-NoProfile', '-File', str(staged/'scripts/ai/sync-claude.ps1')],
                                capture_output=True, text=True, encoding='utf-8', errors='replace')
        if result.returncode:
            raise ValueError('Claude 파생 파일을 준비하지 못했습니다:\n'+result.stdout+result.stderr)
        manifest = json.loads((staged/'.claude/.sync-claude.json').read_text(encoding='utf-8'))
        prior = json.loads((PACKAGE/'template/.claude/.sync-claude.json').read_text(encoding='utf-8'))
        if set(prior['files'])-set(manifest['files']):
            raise ValueError('파생 파일 삭제가 필요한 변경은 자동 역반영하지 않습니다.')
        derived = {}
        for rel in [*manifest['files'], '.claude/.sync-claude.json']:
            data = installer.safe(staged, rel).read_bytes()
            target = installer.safe(PACKAGE/'template', rel)
            if installer.read(target) != data:
                derived[target] = data
        return derived


def apply_promotion(plan, backup_root=None):
    value = load_plan(plan, 'promotion')
    installer.PACKAGE = PACKAGE
    root = installer.project_root(value['project'])
    state_path = installer.safe(root, installer.STATE)
    if head() != value['source_commit'] or installer.source_id(source_files()) != value['source_id'] or installer.digest(state_path) != value['state_hash'] or (PACKAGE/'VERSION').read_text().strip() != value['old_version']:
        raise ValueError('Source or project baseline changed; prepare again.')
    desired = {}
    for rel, entry in value['files'].items():
        if not common_path(rel) or entry['status'] not in {'unchanged', 'update', 'resolved'} or entry['content'] is None:
            raise ValueError(f'Unresolved or disallowed promotion: {rel}')
        target = installer.safe(PACKAGE/'template', rel)
        if installer.digest(target) != entry['source_hash'] or installer.digest(installer.safe(root, rel)) != entry['project_hash']:
            raise ValueError(f'File changed after preparation: {rel}')
        data = installer.decode(entry['content'])
        installer.syntax(rel, data)
        if installer.read(target) != data:
            desired[target] = data
    if not desired:
        return {'status': 'unchanged', 'files': []}
    desired.update(claude_derivatives(desired))
    if installer.source_id(source_files()) != value['source_id']:
        raise ValueError('파생 파일 준비 중 원본이 바뀌었습니다. 다시 준비하세요.')
    desired[PACKAGE/'VERSION'] = (value['new_version']+'\n').encode()
    before = [(p, installer.read(p)) for p in [*desired, state_path]]
    backup = backup_files(before, backup_root, root)
    lock = Path(output(PACKAGE, 'rev-parse', '--absolute-git-dir'))/'harness-promote.lock'
    handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    written = []
    try:
        for p, old in before:
            if installer.read(p) != old:
                raise ValueError('Concurrent change during backup.')
        for rel, entry in value['files'].items():
            if installer.digest(installer.safe(root, rel)) != entry['project_hash']:
                raise ValueError('Project changed during backup.')
        for p, data in desired.items():
            old = installer.read(p)
            written.append((p, old, data))
            installer.atomic_write(p, data, [])
        validation = validate_source([p.relative_to(PACKAGE).as_posix() for p in desired])
        installer.verify(root)
        if head() != value['source_commit'] or source_repository() != value['repository'] or any(installer.read(p) != data for p, data in desired.items()):
            raise ValueError('Source changed during verification.')
        state = json.loads(state_path.read_text(encoding='utf-8'))
        for rel in value['files']:
            local = installer.read(installer.safe(root, rel))
            if installer.sha(local) != value['files'][rel]['project_hash']:
                raise ValueError('Project changed during verification.')
            state['files'][rel] = {'source': installer.encode(installer.read(installer.safe(PACKAGE/'template', rel))),
                                   'installed': installer.encode(local), 'installed_hash': installer.sha(local)}
        state.update(source=str(PACKAGE), repository=value['repository'], version=value['new_version'])
        encoded = json.dumps(state, ensure_ascii=False, indent=2).encode()
        original = before[-1][1]
        if installer.read(state_path) != original:
            raise ValueError('Project state changed during verification.')
        written.append((state_path, original, encoded))
        installer.atomic_write(state_path, encoded, [])
        return {'status': 'promoted', 'files': [p.relative_to(PACKAGE).as_posix() for p in desired], 'backup': str(backup), 'validation': validation}
    except BaseException as error:
        pending = []
        for p, old, new in reversed(written):
            try:
                if installer.read(p) == old:
                    continue
                if installer.read(p) != new:
                    pending.append(str(p))
                elif old is None:
                    p.unlink()
                else:
                    installer.atomic_write(p, old, [])
            except OSError:
                pending.append(str(p))
        raise RuntimeError(f'{error}; rollback_pending={pending}; backup={backup}') from error
    finally:
        os.close(handle)
        lock.unlink()


def validate_source(files):
    installer.PACKAGE = PACKAGE
    results = [installer.verify(PACKAGE/'template')]
    if (PACKAGE/'template/scripts/ai/sync-claude.ps1').is_file():
        synced = subprocess.run([installer.find_pwsh(), '-NoProfile', '-File',
                                 str(PACKAGE/'template/scripts/ai/sync-claude.ps1'), '-Check'],
                                capture_output=True, text=True, encoding='utf-8', errors='replace')
        if synced.returncode:
            raise ValueError('Claude 생성본이 공통 원본과 일치하지 않습니다:\n'+synced.stdout+synced.stderr)
        results.append(synced.stdout.strip())
    tests = []
    if any(p.startswith(('scripts/', 'template/scripts/')) and p.endswith(('.py', '.ps1')) for p in files):
        tests += ['scripts/test_setup_harness.py', 'scripts/test_manage_harness.py']
    if any(p in {'template/.codex/hooks.json', 'template/.claude/settings.local.json'} or
           p.startswith(('template/.codex/hooks/', 'template/.claude/hooks/')) and p.endswith(('.py', '.ps1', '.json', '.sh')) for p in files):
        tests += ['template/.codex/hooks/verification/test_verification.py', 'template/.codex/hooks/verification/test_portability.py']
    if any(p.startswith(('template/.claude/', 'template/scripts/ai/', 'template/.codex/hooks/')) or
           p in {'template/CLAUDE.md', 'template/.codex/hooks.json', 'scripts/setup_harness.py', 'scripts/manage_harness.py', 'scripts/test_claude_harness.py'} for p in files):
        tests += ['scripts/test_claude_harness.py']
    for rel in tests:
        env = os.environ.copy()
        env.update(PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1')
        result = subprocess.run([sys.executable, str(PACKAGE/rel)], cwd=PACKAGE, env=env, capture_output=True, text=True, encoding='utf-8', errors='replace')
        if result.returncode:
            raise ValueError(f'Source validation failed: {rel}\n'+result.stdout+result.stderr)
        results.append(rel+': passed')
    return '\n'.join(results)


def portable_claude_settings(value):
    """배포용 설정에는 고정된 공통 훅만 허용한다."""
    events = {'PreToolUse', 'PostToolUse', 'PostToolUseFailure', 'Stop'}
    if not isinstance(value, dict) or set(value) != {'hooks'} or not isinstance(value['hooks'], dict) or set(value['hooks']) != events:
        return False
    for event, entries in value['hooks'].items():
        if not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], dict):
            return False
        entry = entries[0]
        if set(entry) != ({'hooks'} if event == 'Stop' else {'matcher', 'hooks'}):
            return False
        if event != 'Stop' and entry['matcher'] != '^(Bash|PowerShell|Edit|MultiEdit|Write|NotebookEdit|mcp__.*)$':
            return False
        hooks = entry['hooks']
        if not isinstance(hooks, list) or len(hooks) != 1 or not isinstance(hooks[0], dict):
            return False
        command = 'bash "$CLAUDE_PROJECT_DIR/.claude/hooks/run-verification.sh"'
        if event == 'PostToolUseFailure':
            command += ' --failure'
        if hooks[0] != {'type': 'command', 'command': command, 'timeout': 30 if event == 'PostToolUseFailure' else 15}:
            return False
    return True


def publish_path(rel):
    installer.safe(PACKAGE, rel)
    if private_path(rel):
        return False
    if rel.startswith('template/'):
        item = rel[len('template/'):]
        if item == '.claude/agents/harness_reviewer.md':
            return False
        if item == '.claude/settings.local.json':
            # 개인 권한·환경 변수·다른 서버를 배포 설정에 섞지 않는다.
            value = json.loads(installer.safe(PACKAGE, rel).read_text(encoding='utf-8'))
            return portable_claude_settings(value)
        if item == '.claude/.sync-claude.json':
            return True
        if item.startswith(('.claude/skills/', '.claude/agents/')):
            manifest = json.loads((PACKAGE/'template/.claude/.sync-claude.json').read_text(encoding='utf-8'))
            expected = manifest.get('files', {}).get(item)
            return expected is not None and expected == installer.digest(installer.safe(PACKAGE, rel))
        return common_path(item) or item in {'docs/ai/PROJECT.md', 'docs/ai/HANDOFF.md', 'docs/ai/COMMANDS.md', 'docs/ai/plans/.gitkeep', 'docs/ai/decisions/.gitkeep', 'docs/ai/unity/FOLDER_LAYOUT.md'}
    if rel == '.codex/config.toml':
        with installer.safe(PACKAGE, rel).open('rb') as config_file:
            config = tomllib.load(config_file)
        agents = config.get('agents')
        return (
            set(config) == {'agents'} and isinstance(agents, dict)
            and set(agents) <= {'enabled', 'max_concurrent_threads_per_session'}
            and type(agents.get('enabled', True)) is bool
            and type(agents.get('max_concurrent_threads_per_session', 2)) is int
            and agents.get('max_concurrent_threads_per_session', 2) > 0
        )
    if rel.startswith('optional/skills/'):
        if rel in {'optional/skills/skill-test/cases.json', 'optional/skills/skill-test/core.json'}:
            return True
        return len(Path(rel).parts) >= 4 and Path(rel).suffix.casefold() in {'.md', '.py', '.yaml'}
    return rel in {
        'README.md', 'VERSION', '.gitignore', '.gitattributes', CONFIG, 'AGENTS.md', 'CLAUDE.md',
        '.codex/agents/harness_reviewer.toml', '.claude/agents/harness_reviewer.md',
        'docs/harness-maintenance.md', 'optional/README.md',
        'optional/assets/portfolio-design-template.xlsx',
    } or rel.startswith('scripts/') and Path(rel).suffix in {'.py', '.ps1', '.md'}


def prepare_publish(files, message, plan):
    config = source_repository()
    files = sorted(set(files))
    if not files or any(not publish_path(p) for p in files):
        raise ValueError('Select explicit source package files only.')
    dirty = changed_paths()
    if not dirty or not dirty <= set(files):
        raise ValueError('Source has no changes or includes changes outside the approved file list.')
    local, remote = head(), remote_head()
    if local != remote:
        raise ValueError('Existing unpushed commits or remote updates require reconciliation before publishing.')
    snapshots = {p: installer.digest(installer.safe(PACKAGE, p)) for p in files}
    if any(v is None for v in snapshots.values()):
        raise ValueError('Automatic publication does not delete source files.')
    value = {'schema': 1, 'kind': 'publication', 'source': str(PACKAGE), 'repository': config, 'head': local,
             'remote_head': remote, 'files': snapshots, 'dirty': sorted(dirty), 'message': message,
             'version': (PACKAGE/'VERSION').read_text().strip(), 'commit': None}
    save_plan(plan_path(plan), value)
    return {'status': 'prepared', 'files': sorted(dirty), 'remote_commit': remote}


def verify_commit(value, commit):
    parents = output(PACKAGE, 'rev-list', '--parents', '-n', '1', commit).split()[1:]
    if parents != ([value['head']] if value['head'] else []):
        raise ValueError('Publication commit has an unexpected parent/range.')
    paths = {p.decode() for p in git(PACKAGE, 'diff-tree', '--root', '--no-commit-id', '--name-only', '-r', '-z', commit).stdout.split(b'\0') if p}
    if paths != set(value['dirty']):
        raise ValueError('Publication commit includes unexpected changes.')
    for rel, expected in value['files'].items():
        raw = git(PACKAGE, 'show', commit+':'+rel).stdout
        if installer.sha(raw) != expected:
            raise ValueError('Committed content differs from the validated snapshot.')


def publish(plan):
    value = load_plan(plan, 'publication')
    installer.PACKAGE = PACKAGE
    git_dir = Path(output(PACKAGE, 'rev-parse', '--absolute-git-dir'))
    lock = git_dir/'harness-publish.lock'
    handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        if (PACKAGE/'VERSION').read_text().strip() != value['version'] or any(installer.digest(installer.safe(PACKAGE, p)) != h for p, h in value['files'].items()):
            raise ValueError('Source changed after publication preparation.')
        validation = validate_source(value['dirty'])
        commit = value['commit']
        if commit:
            if head() != commit:
                raise ValueError('Source HEAD changed after the prepared publication commit.')
            verify_commit(value, commit)
        else:
            if head() != value['head'] or changed_paths() != set(value['dirty']) or remote_head() != value['remote_head']:
                raise ValueError('Source/index/remote changed; prepare publication again.')
            # Specific paths and --only prevent an unrelated concurrent staged file joining the commit.
            git(PACKAGE, 'add', '--', *value['dirty'])
            if any(installer.digest(installer.safe(PACKAGE, p)) != h for p, h in value['files'].items()):
                raise ValueError('Concurrent edit before commit; preserve index and inspect again.')
            git(PACKAGE, 'commit', '--only', '-m', value['message'], '--', *value['dirty'])
            commit = head()
            value['commit'] = commit
            save_plan(plan, value)  # A failed push can resume only this exact approved commit.
            verify_commit(value, commit)
        current_remote = remote_head()
        if current_remote not in (value['remote_head'], commit):
            raise ValueError('Remote changed; do not force-push. Publication commit retained locally.')
        if current_remote != commit:
            if head() != commit or any(installer.digest(installer.safe(PACKAGE, p)) != h for p, h in value['files'].items()):
                raise ValueError('Source changed before push; publication commit retained locally.')
            git(PACKAGE, 'push', 'origin', commit+':refs/heads/'+value['repository']['branch'])
        if remote_head() != commit:
            raise ValueError('Remote publication could not be confirmed.')
        return {'status': 'published', 'repository': value['repository']['repository'], 'branch': value['repository']['branch'],
                'commit': commit, 'version': value['version'], 'files': value['dirty'], 'validation': validation}
    finally:
        os.close(handle)
        lock.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    connection = commands.add_parser('connect')
    connection.add_argument('--repository', required=True)
    connection.add_argument('--branch', default='main')
    connection.add_argument('--username')
    connection.add_argument('--author-name')
    connection.add_argument('--author-email')
    get = commands.add_parser('fetch')
    get.add_argument('--repository', required=True)
    get.add_argument('--destination', required=True)
    get.add_argument('--branch', default='main')
    get.add_argument('--username')
    association = commands.add_parser('bind')
    association.add_argument('--project', required=True)
    association.add_argument('--backup-root')
    promotion = commands.add_parser('prepare-promote')
    promotion.add_argument('--project', required=True)
    promotion.add_argument('--files', nargs='+', required=True)
    promotion.add_argument('--version', required=True)
    promotion.add_argument('--plan', required=True)
    resolve = commands.add_parser('resolve-promote')
    resolve.add_argument('--plan', required=True)
    resolve.add_argument('--file', required=True)
    resolve.add_argument('--content-file', required=True)
    apply = commands.add_parser('apply-promote')
    apply.add_argument('--plan', required=True)
    apply.add_argument('--backup-root')
    publication = commands.add_parser('prepare-publish')
    publication.add_argument('--files', nargs='+', required=True)
    publication.add_argument('--message', required=True)
    publication.add_argument('--plan', required=True)
    send = commands.add_parser('publish')
    send.add_argument('--plan', required=True)
    args = parser.parse_args()
    if sys.version_info < (3, 12):
        raise ValueError('Python 3.12+ required.')
    if args.command == 'connect':
        result = connect(args.repository, args.branch, args.username, args.author_name, args.author_email)
    elif args.command == 'fetch':
        result = fetch(args.repository, args.destination, args.branch, args.username)
    elif args.command == 'bind':
        result = bind(args.project, args.backup_root)
    elif args.command == 'prepare-promote':
        result = prepare_promote(args.project, args.files, args.version, args.plan)
    elif args.command == 'resolve-promote':
        resolve_promotion(args.plan, args.file, args.content_file)
        result = {'status': 'resolved', 'project_and_source_unchanged': True}
    elif args.command == 'apply-promote':
        result = apply_promotion(args.plan, args.backup_root)
    elif args.command == 'prepare-publish':
        result = prepare_publish(args.files, args.message, args.plan)
    else:
        result = publish(args.plan)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
