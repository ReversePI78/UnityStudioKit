"""임시 프로젝트에서 Claude 동기화와 실제 훅 실행·검사 영수증을 확인한다."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import manage_harness as manager
import setup_harness as installer

PACKAGE = Path(__file__).resolve().parents[1]


class ClaudeHarnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pwsh = installer.find_pwsh()
        cls.bash = shutil.which('bash')
        if os.name == 'nt':
            git_bash = Path(os.environ.get('ProgramFiles', 'C:/Program Files'))/'Git/bin/bash.exe'
            if git_bash.is_file():
                cls.bash = str(git_bash)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='claude-harness-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.root = self.base/'다른 사용자 Unity project'
        shutil.copytree(PACKAGE/'template', self.root, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        self.store = self.base/'verification-state'
        self.env = {**os.environ, 'CLAUDE_PROJECT_DIR': str(self.root),
                    'CODEX_VERIFICATION_STATE': str(self.store),
                    'CODEX_VERIFICATION_POWERSHELL': self.pwsh,
                    'CODEX_VERIFICATION_PYTHON': sys.executable,
                    'PYTHONUTF8': '1', 'PYTHONDONTWRITEBYTECODE': '1'}

    def sync(self, *args):
        return subprocess.run([self.pwsh, '-NoProfile', '-File', str(self.root/'scripts/ai/sync-claude.ps1'), *args],
                              cwd=self.base, env=self.env, capture_output=True, text=True, encoding='utf-8')

    def test_distributed_generated_files_are_current(self):
        result = self.sync('-Check')
        self.assertEqual(0, result.returncode, result.stdout+result.stderr)
        for name in ('game_design_lead', 'game_art_lead', 'unity_development_lead'):
            self.assertTrue((self.root/'.codex/agents'/f'{name}.toml').is_file(), name)
            instructions = (self.root/'.claude/agents'/f'{name}.md').read_text(encoding='utf-8')
            self.assertIn(f'name: {name}\n', instructions)
            for tool in ('Write', 'Edit', 'Agent'):
                self.assertRegex(instructions, rf'(?m)^disallowedTools:.*\b{tool}\b')
        for name in ('game_design_producer', 'game_art_producer', 'unity_developer'):
            source = (self.root/'.codex/agents'/f'{name}.toml').read_text(encoding='utf-8')
            self.assertIn('sandbox_mode = "workspace-write"', source)
            self.assertRegex(source, r'(?m)^\[agents\]\s+enabled = false$')
            generated = (self.root/'.claude/agents'/f'{name}.md').read_text(encoding='utf-8')
            self.assertRegex(generated, r'(?m)^disallowedTools: Agent$')
        for role in (self.root/'.claude/agents').glob('*.md'):
            self.assertIn('model: inherit', role.read_text(encoding='utf-8'))
            self.assertRegex(role.read_text(encoding='utf-8'), r'disallowedTools:.*\bAgent\b')

    def test_structural_check_rejects_role_privilege_drift(self):
        source = self.root/'.codex/agents/game_design_lead.toml'
        source.write_text(source.read_text(encoding='utf-8').replace('read-only', 'workspace-write'), encoding='utf-8')
        generated = self.root/'.claude/agents/unity_developer.md'
        generated.write_text(generated.read_text(encoding='utf-8').replace('disallowedTools: Agent', 'disallowedTools: Edit, Agent'), encoding='utf-8')
        result = subprocess.run([self.pwsh, '-NoProfile', '-File', str(self.root/'scripts/ai/check-harness.ps1')],
                                cwd=self.root, env=self.env, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(1, result.returncode, result.stdout+result.stderr)
        self.assertIn('game_design_lead.toml', result.stdout)
        self.assertIn('unity_developer.md', result.stdout)

    def test_source_update_regenerates_and_preserves_user_settings(self):
        source = self.root/'.agents/skills/bug-fix/SKILL.md'
        source.write_text(source.read_text(encoding='utf-8')+'\n추가한 프로젝트 규칙\n', encoding='utf-8')
        settings = self.root/'.claude/settings.local.json'
        before = settings.read_bytes()
        self.assertEqual(1, self.sync('-Check').returncode)
        result = self.sync()
        self.assertEqual(0, result.returncode, result.stdout+result.stderr)
        self.assertIn('추가한 프로젝트 규칙', (self.root/'.claude/skills/bug-fix/SKILL.md').read_text(encoding='utf-8'))
        self.assertEqual(before, settings.read_bytes())
        self.assertEqual(0, self.sync('-Check').returncode)

    def test_direct_generated_edit_blocks_all_writes(self):
        target = self.root/'.claude/agents/unity_explorer.md'
        target.write_text(target.read_text(encoding='utf-8')+'\n사용자 직접 변경\n', encoding='utf-8')
        before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(1, self.sync().returncode)
        self.assertEqual(before, {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob('*') if p.is_file()})

    def test_removed_source_only_removes_owned_generated_file(self):
        (self.root/'.codex/agents/unity_explorer.toml').unlink()
        extra = self.root/'.claude/agents/personal.md'
        extra.write_text('개인 에이전트', encoding='utf-8')
        result = self.sync()
        self.assertEqual(0, result.returncode, result.stdout+result.stderr)
        self.assertFalse((self.root/'.claude/agents/unity_explorer.md').exists())
        self.assertEqual('개인 에이전트', extra.read_text(encoding='utf-8'))

    def test_private_settings_and_memory_are_not_promoted(self):
        self.assertTrue(manager.common_path('CLAUDE.md'))
        for rel in ('.claude/settings.local.json', '.claude/.sync-claude.json',
                    '.claude/agents/unity_explorer.md', '.claude/memory/private.md', '.claude/.credentials.json'):
            self.assertFalse(manager.common_path(rel), rel)
        settings = json.loads((self.root/'.claude/settings.local.json').read_text(encoding='utf-8'))
        self.assertTrue(manager.portable_claude_settings(settings))
        settings['env'] = {'PRIVATE_VALUE': 'fixture'}
        self.assertFalse(manager.portable_claude_settings(settings))
        del settings['env']
        settings['hooks']['Stop'][0]['hooks'][0]['command'] = 'echo private'
        self.assertFalse(manager.portable_claude_settings(settings))

    def payload(self, event, id_='tool-1', agent=None, **extra):
        payload = {'session_id': 'claude-session', 'cwd': str(self.root), 'hook_event_name': event,
                   'tool_name': 'Bash', 'tool_use_id': id_, 'tool_input': {'command': 'check.py --kind structure'}, **extra}
        if agent:
            payload['agent_id'] = agent
        return payload

    def hook(self, payload):
        if not self.bash:
            self.fail('실제 Claude 훅 재현에는 Git Bash가 필요합니다.')
        args = [self.bash, str(self.root/'.claude/hooks/run-verification.sh')]
        if payload['hook_event_name'] == 'PostToolUseFailure':
            args.append('--failure')
        result = subprocess.run(args, input=json.dumps(payload, ensure_ascii=True), cwd=self.root,
                                env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=35)
        self.assertEqual(0, result.returncode, result.stdout+result.stderr)
        output = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertNotIn('systemMessage', output, output)
        return output

    def check(self, code=0, token=None):
        args = [sys.executable, str(self.root/'.codex/hooks/verification/check.py')]
        if token:
            args += ['--parent-token', token]
        args += ['--kind', 'structure', '--label', '실제 임시 프로세스', '--', sys.executable, '-c', f'raise SystemExit({code})']
        return subprocess.run(args, cwd=self.root, env=self.env, capture_output=True, text=True, encoding='utf-8')

    def state(self):
        return json.loads(next((self.store/'sessions').glob('*.json')).read_text(encoding='utf-8'))

    def test_success_and_failure_receipts_through_real_launchers(self):
        self.hook(self.payload('PreToolUse'))
        (self.root/'docs/ai/fixture.md').write_text('변경 추적 대상', encoding='utf-8')
        self.hook(self.payload('PostToolUse', tool_response={'output': '파일 변경'}))
        self.hook(self.payload('PreToolUse', id_='failed-check'))
        failed = self.check(7)
        self.assertEqual(7, failed.returncode)
        output = self.hook(self.payload('PostToolUseFailure', id_='failed-check', error='Exit code 7\n'+failed.stdout))
        self.assertEqual('PostToolUseFailure', output['hookSpecificOutput']['hookEventName'])
        self.assertEqual('fail', self.state()['checks']['structure']['outcome'])
        self.hook(self.payload('PreToolUse', id_='passed-check'))
        passed = self.check()
        self.assertEqual(0, passed.returncode, passed.stderr)
        self.hook(self.payload('PostToolUse', id_='passed-check', tool_response={'stdout': passed.stdout}))
        self.assertEqual('pass', self.state()['checks']['structure']['outcome'])
        self.assertEqual({}, self.hook(self.payload('Stop')))

    def test_same_session_parallel_children_and_parent_receipt_import(self):
        start = self.hook(self.payload('PreToolUse'))
        token = re.search(r'[a-f0-9]{64}:[a-f0-9]{32}', json.dumps(start)).group()
        (self.root/'docs/ai/fixture.md').write_text('부모 변경', encoding='utf-8')
        self.hook(self.payload('PostToolUse', tool_response={'output': '파일 변경'}))
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda n: self.hook(self.payload('PreToolUse', id_=n, agent=n)), ['child-a', 'child-b']))
        self.assertEqual({'child-a', 'child-b'}, set(self.state()['pending']))
        result = self.check(token=token)
        self.assertEqual(0, result.returncode, result.stdout+result.stderr)
        receipt = re.search(r'CODEX_VERIFICATION_RECEIPT=([a-f0-9]{32})', result.stdout).group(1)
        self.hook(self.payload('PostToolUse', id_='child-a', agent='child-a', tool_response={'output': result.stdout}))
        self.hook(self.payload('PostToolUse', id_='child-b', agent='child-b', tool_response={'output': '조회 완료'}))
        self.assertNotIn('structure', self.state()['checks'])
        imported = subprocess.run([sys.executable, str(self.root/'.codex/hooks/verification/verification.py'), 'import-check',
                                   '--parent-token', token, '--receipt', receipt], cwd=self.root, env=self.env,
                                  capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(0, imported.returncode, imported.stdout+imported.stderr)
        self.assertEqual('pass', self.state()['checks']['structure']['outcome'])
        self.assertEqual({}, self.hook(self.payload('Stop')))


if __name__ == '__main__':
    unittest.main(verbosity=2)
