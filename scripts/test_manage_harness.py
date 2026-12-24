"""Offline tests of real Git repositories and promotion transactions."""
from pathlib import Path
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import manage_harness as m
import setup_harness as h
REAL_VALIDATE_SOURCE = m.validate_source


class ManagementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='harness-management-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.original = m.PACKAGE
        self.original_installer = h.PACKAGE
        self.addCleanup(setattr, m, 'PACKAGE', self.original)
        self.addCleanup(setattr, h, 'PACKAGE', self.original_installer)
        self.package = self.base/'다른 사용자 Tools'/'Harness source'
        shutil.copytree(m.PACKAGE, self.package, ignore=shutil.ignore_patterns('.git', '__pycache__', '*.pyc'))
        m.PACKAGE = h.PACKAGE = self.package
        self.remote = self.base/'remote repository.git'
        self.run_git(self.base, 'init', '--bare', str(self.remote))
        (self.package/m.CONFIG).unlink()
        m.connect(str(self.remote), author_name='Fixture', author_email='fixture@example.invalid')
        self.project = self.base/'Unity 프로젝트 with spaces'
        (self.project/'ProjectSettings').mkdir(parents=True)
        (self.project/'Packages').mkdir()
        (self.project/'Assets').mkdir()
        (self.project/'ProjectSettings/ProjectVersion.txt').write_text('m_EditorVersion: 6000.3.6f1\n')
        (self.project/'Packages/manifest.json').write_text('{"dependencies":{}}')
        shutil.copytree(self.package/'template', self.project, dirs_exist_ok=True)
        self.backup = self.base/'backups'
        self.plan = self.base/'promotion.json'
        self.publish_plan = self.base/'publication.json'
        self.validation = patch.object(m, 'validate_source', return_value='offline fixture validation')
        self.validation.start()
        self.addCleanup(self.validation.stop)
        self.project_validation = patch.object(h, 'verify', return_value='offline fixture structure')
        self.project_validation.start()
        self.addCleanup(self.project_validation.stop)
        self.publish_initial()
        m.bind(self.project, self.backup)

    def run_git(self, root, *args):
        return subprocess.run(['git', '-C', str(root), *args], capture_output=True, check=True).stdout.decode('utf-8').strip()

    def source_paths(self):
        return [p.relative_to(self.package).as_posix() for p in self.package.rglob('*') if p.is_file() and '.git' not in p.relative_to(self.package).parts and '__pycache__' not in p.parts]

    def publish_initial(self):
        m.prepare_publish(self.source_paths(), 'Initial fixture', self.publish_plan)
        result = m.publish(self.publish_plan)
        self.assertEqual(result['commit'], m.remote_head())

    def edit(self, root, rel, text):
        path = root/rel
        path.write_text(path.read_text(encoding='utf-8')+text, encoding='utf-8')

    def promotion(self, rel='docs/ai/CODING_CONVENTIONS.md'):
        version = (self.package/'VERSION').read_text().strip().split('.')
        next_version = '.'.join(version[:2]+[str(int(version[2])+1)])
        return m.prepare_promote(self.project, [rel], next_version, self.plan)

    def test_claude_distribution_allowed_but_private_configuration_rejected(self):
        for rel in ('template/CLAUDE.md', 'template/.claude/.sync-claude.json',
                    'template/.claude/settings.local.json', 'template/.claude/agents/unity_explorer.md',
                    'template/.claude/hooks/run-verification.sh'):
            self.assertTrue(m.publish_path(rel), rel)
        for rel in ('.claude/settings.local.json', '.claude/.sync-claude.json', '.claude/agents/unity_explorer.md'):
            self.assertFalse(m.common_path(rel), rel)
        for rel in ('template/.claude/memory/user.md', 'template/.claude/.credentials.json',
                    'template/.claude/skills/bug-fix/auth.json', 'template/.claude/agents/sessions/private.md',
                    'template/.claude/skills/bug-fix/unmanaged.md'):
            self.assertFalse(m.publish_path(rel), rel)
        settings = self.package/'template/.claude/settings.local.json'
        data = json.loads(settings.read_text(encoding='utf-8'))
        data['env'] = {'PRIVATE_VALUE': 'fixture'}
        settings.write_text(json.dumps(data), encoding='utf-8')
        self.assertFalse(m.publish_path('template/.claude/settings.local.json'))

    def test_origin_maintenance_and_optional_skills_are_publishable_but_not_installed(self):
        for rel in ('.codex/config.toml', '.codex/agents/harness_reviewer.toml',
                    '.claude/agents/harness_reviewer.md', 'docs/harness-maintenance.md',
                    'optional/skills/game-design/SKILL.md', 'optional/skills/skill-test/cases.json',
                    'optional/skills/skill-test/core.json'):
            self.assertTrue(m.publish_path(rel), rel)
        inventory = h.inventory()
        self.assertNotIn('.codex/agents/harness_reviewer.toml', inventory)
        self.assertNotIn('.claude/agents/harness_reviewer.md', inventory)
        self.assertNotIn('.agents/skills/game-design/SKILL.md', inventory)
        self.assertFalse(m.publish_path('template/.codex/agents/harness_reviewer.toml'))
        self.assertFalse(m.publish_path('template/.claude/agents/harness_reviewer.md'))
        self.assertFalse(m.publish_path('optional/skills/game-design/.env'))
        self.assertFalse(m.publish_path('optional/skills/game-design/settings.json'))
        config = self.package/'.codex/config.toml'
        with config.open('a', encoding='utf-8') as config_file:
            config_file.write('\n[mcp_servers.private]\ncommand = "fixture"\n')
        self.assertFalse(m.publish_path('.codex/config.toml'))

    def test_skill_promotion_regenerates_claude_in_same_transaction(self):
        rel = '.agents/skills/bug-fix/SKILL.md'
        self.edit(self.project, rel, '\n공통 스킬 개선\n')
        self.promotion(rel)
        result = m.apply_promotion(self.plan, self.backup)
        derived = self.package/'template/.claude/skills/bug-fix/SKILL.md'
        self.assertIn('공통 스킬 개선', derived.read_text(encoding='utf-8'))
        self.assertIn('template/.claude/.sync-claude.json', result['files'])
        sync = subprocess.run([h.find_pwsh(), '-NoProfile', '-File', str(self.package/'template/scripts/ai/sync-claude.ps1'), '-Check'],
                              capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(0, sync.returncode, sync.stdout+sync.stderr)

    def test_failed_skill_promotion_restores_generated_files_and_manifest(self):
        rel = '.agents/skills/bug-fix/SKILL.md'
        self.edit(self.project, rel, '\n실패 시 복원할 변경\n')
        self.promotion(rel)
        paths = [self.package/'template'/rel, self.package/'template/.claude/skills/bug-fix/SKILL.md',
                 self.package/'template/.claude/.sync-claude.json', self.package/'VERSION']
        before = {p: p.read_bytes() for p in paths}
        with patch.object(m, 'validate_source', side_effect=ValueError('fixture validation failure')):
            with self.assertRaisesRegex(RuntimeError, r'rollback_pending=\[\]'):
                m.apply_promotion(self.plan, self.backup)
        self.assertEqual(before, {p: p.read_bytes() for p in paths})

    def test_source_binding_preserves_every_existing_project_file(self):
        before = {p.relative_to(self.project).as_posix():p.read_bytes() for p in self.project.rglob('*') if p.is_file()}
        m.bind(self.project, self.backup)
        for rel, data in before.items():
            self.assertEqual(data, (self.project/rel).read_bytes())
        state = json.loads((self.project/h.STATE).read_text())
        self.assertEqual(str(self.remote), state['repository']['repository'])
        self.assertEqual(m.head(), state['source_commit'])
        self.assertEqual('bound', state['mode'])

    def test_rebind_does_not_erase_pending_changes(self):
        rel = 'docs/ai/CODING_CONVENTIONS.md'
        self.edit(self.project, rel, '\nPending rule\n')
        m.bind(self.project, self.backup)
        self.assertEqual('update', self.promotion()[rel])

    def test_real_installer_records_published_source_and_installed_baselines(self):
        plan = h.inspect(self.project)
        h.apply(self.project, plan, 'no', self.backup)
        state = json.loads((self.project/h.STATE).read_text(encoding='utf-8'))
        self.assertEqual(m.head(), state['source_commit'])
        self.assertEqual(str(self.remote), state['repository']['repository'])
        self.assertFalse(state['repository']['dirty'])
        self.assertEqual((self.project/'AGENTS.md').read_bytes(), h.decode(state['files']['AGENTS.md']['installed']))

    def test_project_delta_preserves_initial_project_customization(self):
        rel = '.codex/config.toml'
        path = self.project/rel
        path.write_text(path.read_text(encoding='utf-8')+'\n# project-only initial setting\n', encoding='utf-8')
        state = json.loads((self.project/h.STATE).read_text())
        state['files'].pop(rel)
        (self.project/h.STATE).write_text(json.dumps(state))
        m.bind(self.project, self.backup)
        path.write_text('# approved common improvement\n'+path.read_text(encoding='utf-8'), encoding='utf-8')
        self.promotion(rel)
        result = m.apply_promotion(self.plan, self.backup)
        content = (self.package/'template'/rel).read_text(encoding='utf-8')
        self.assertNotIn('project-only initial setting', content)
        self.assertIn('approved common improvement', content)
        self.assertIn('project-only initial setting', path.read_text(encoding='utf-8'))
        self.assertEqual('promoted', result['status'])

    def test_conflict_requires_codex_resolution_and_is_read_only(self):
        rel = 'docs/ai/CODING_CONVENTIONS.md'
        source = self.package/'template'/rel
        project = self.project/rel
        source.write_text(source.read_text(encoding='utf-8').replace('개인 코딩 컨벤션', '원본 기준'), encoding='utf-8')
        project.write_text(project.read_text(encoding='utf-8').replace('개인 코딩 컨벤션', '프로젝트 개선'), encoding='utf-8')
        before = source.read_bytes()
        self.assertEqual('conflict', self.promotion()[rel])
        with self.assertRaisesRegex(ValueError, 'Unresolved'):
            m.apply_promotion(self.plan, self.backup)
        self.assertEqual(before, source.read_bytes())
        resolution = self.base/'approved.txt'
        resolution.write_bytes(before+b'\nApproved common merge\n')
        m.resolve_promotion(self.plan, rel, resolution)
        m.apply_promotion(self.plan, self.backup)
        self.assertEqual(resolution.read_bytes(), source.read_bytes())

    def test_independent_source_and_project_changes_merge(self):
        rel = 'docs/ai/CODING_CONVENTIONS.md'
        source = self.package/'template'/rel
        source.write_bytes(b'# source improvement\n'+source.read_bytes())
        self.edit(self.project, rel, '\nProject common improvement\n')
        self.promotion()
        m.apply_promotion(self.plan, self.backup)
        self.assertTrue(source.read_bytes().startswith(b'# source improvement'))
        self.assertIn(b'Project common improvement', source.read_bytes())

    def test_project_and_source_stale_plans_are_rejected(self):
        rel = 'docs/ai/CODING_CONVENTIONS.md'
        self.edit(self.project, rel, '\nRule\n')
        self.promotion()
        original = (self.package/'template'/rel).read_bytes()
        self.edit(self.project, rel, '\nConcurrent change\n')
        with self.assertRaisesRegex(ValueError, 'File changed'):
            m.apply_promotion(self.plan, self.backup)
        self.assertEqual(original, (self.package/'template'/rel).read_bytes())
        self.promotion()
        self.edit(self.package/'template', 'docs/ai/UNITY.md', '\nConcurrent source rule\n')
        with self.assertRaisesRegex(ValueError, 'baseline changed'):
            m.apply_promotion(self.plan, self.backup)

    def test_project_records_and_traversal_are_never_promoted(self):
        for rel in ('docs/ai/PROJECT.md', 'docs/ai/HANDOFF.md', 'docs/ai/COMMANDS.md', h.STATE, '.codex/auth.json', '.agents/skills/example/.env', '../secret.txt'):
            with self.subTest(rel=rel), self.assertRaises(ValueError):
                self.promotion(rel)

    def test_successful_validation_with_concurrent_edit_is_rejected(self):
        rel = 'docs/ai/CODING_CONVENTIONS.md'
        self.edit(self.project, rel, '\nRule\n')
        self.promotion()
        target = self.package/'template'/rel
        baseline = (self.project/h.STATE).read_bytes()
        version = (self.package/'VERSION').read_bytes()
        def concurrent_change(files):
            target.write_bytes(b'# external edit\n')
            return 'passed but source changed'
        with patch.object(m, 'validate_source', side_effect=concurrent_change):
            with self.assertRaisesRegex(RuntimeError, 'Source changed during verification'):
                m.apply_promotion(self.plan, self.backup)
        self.assertEqual(b'# external edit\n', target.read_bytes())
        self.assertEqual(baseline, (self.project/h.STATE).read_bytes())
        self.assertEqual(version, (self.package/'VERSION').read_bytes())

    def test_one_rollback_write_failure_does_not_stop_other_restores(self):
        rel = 'docs/ai/CODING_CONVENTIONS.md'
        self.edit(self.project, rel, '\nRule\n')
        self.promotion()
        target = self.package/'template'/rel
        original = target.read_bytes()
        version_path = self.package/'VERSION'
        version = version_path.read_bytes()
        real_write = h.atomic_write
        def locked_restore(path, data, created):
            if path == version_path and data == version:
                raise PermissionError('fixture locked version')
            return real_write(path, data, created)
        with patch.object(m, 'validate_source', side_effect=ValueError('fixture failure')), patch.object(h, 'atomic_write', side_effect=locked_restore):
            with self.assertRaisesRegex(RuntimeError, 'rollback_pending=.*VERSION'):
                m.apply_promotion(self.plan, self.backup)
        self.assertEqual(original, target.read_bytes())

    def test_hooks_registration_selects_existing_hook_tests(self):
        for changed in ('template/.codex/hooks.json', 'template/.codex/hooks/verification/verification.py',
                        'template/.claude/settings.local.json'):
            with self.subTest(changed=changed), patch.object(h, 'verify', return_value='structure'), \
                    patch.object(h, 'find_pwsh', return_value='fixture-pwsh'), patch.object(m.subprocess, 'run') as execute:
                execute.return_value.returncode = 0
                execute.return_value.stdout = 'fixture output'
                execute.return_value.stderr = ''
                REAL_VALIDATE_SOURCE([changed])
                commands = [call.args[0] for call in execute.call_args_list]
                scripts = [Path(command[1]).name for command in commands if command[1].endswith('.py')]
                self.assertEqual(['test_verification.py', 'test_portability.py', 'test_claude_harness.py'], scripts)
                self.assertTrue(any('-Check' in command and any('sync-claude.ps1' in part for part in command) for command in commands))

    def test_authentication_and_runtime_files_cannot_be_published(self):
        for rel in ('template/.codex/auth.json', 'template/.codex/sessions/session.json', 'template/.agents/skills/test/.env', 'scripts/secrets.pem'):
            self.assertFalse(m.publish_path(rel), rel)

    def test_older_installer_baseline_is_not_silently_reconstructed(self):
        rel = 'docs/ai/CODING_CONVENTIONS.md'
        state = json.loads((self.project/h.STATE).read_text())
        state['files'][rel].pop('installed')
        (self.project/h.STATE).write_text(json.dumps(state))
        self.edit(self.project, rel, '\nRule\n')
        with self.assertRaisesRegex(ValueError, 'Older state'):
            self.promotion()

    def test_validation_failure_restores_only_tool_changes(self):
        rel = 'docs/ai/CODING_CONVENTIONS.md'
        self.edit(self.project, rel, '\nRule\n')
        self.promotion()
        before = {p:(p.read_bytes()) for p in (self.package/'template'/rel, self.package/'VERSION', self.project/h.STATE)}
        with patch.object(m, 'validate_source', side_effect=ValueError('fixture validation failure')):
            with self.assertRaisesRegex(RuntimeError, r'rollback_pending=\[\]'):
                m.apply_promotion(self.plan, self.backup)
        for path, data in before.items():
            self.assertEqual(data, path.read_bytes())
        self.assertIn('Rule', (self.project/rel).read_text(encoding='utf-8'))

    def test_concurrent_external_edit_is_not_rolled_back(self):
        rel = 'docs/ai/CODING_CONVENTIONS.md'
        self.edit(self.project, rel, '\nRule\n')
        self.promotion()
        target = self.package/'template'/rel
        def edit_during_validation(files):
            target.write_bytes(b'# Someone else changed this\n')
            raise ValueError('fixture failure')
        with patch.object(m, 'validate_source', side_effect=edit_during_validation):
            with self.assertRaisesRegex(RuntimeError, r'rollback_pending=\['):
                m.apply_promotion(self.plan, self.backup)
        self.assertEqual(b'# Someone else changed this\n', target.read_bytes())

    def test_existing_staging_is_preserved_and_not_published(self):
        self.edit(self.package, 'README.md', '\nExisting user edit\n')
        self.run_git(self.package, 'add', 'README.md')
        staged = self.run_git(self.package, 'diff', '--cached')
        with self.assertRaisesRegex(ValueError, 'staged'):
            m.prepare_publish(['README.md'], 'not allowed', self.publish_plan)
        self.assertEqual(staged, self.run_git(self.package, 'diff', '--cached'))

    def test_unapproved_existing_ahead_commit_is_not_pushed(self):
        original_remote = m.remote_head()
        self.edit(self.package, 'README.md', '\nUser commit\n')
        self.run_git(self.package, 'add', 'README.md')
        self.run_git(self.package, 'commit', '-m', 'User unpushed commit')
        self.edit(self.package, 'VERSION', '\n')
        with self.assertRaisesRegex(ValueError, 'unpushed'):
            m.prepare_publish(['VERSION'], 'approved improvement', self.publish_plan)
        self.assertEqual(original_remote, m.remote_head())

    def test_unselected_dirty_files_are_not_staged(self):
        self.edit(self.package, 'README.md', '\nApproved\n')
        (self.package/'unrelated.txt').write_text('User file')
        with self.assertRaisesRegex(ValueError, 'outside'):
            m.prepare_publish(['README.md'], 'approved', self.publish_plan)
        self.assertEqual('', self.run_git(self.package, 'diff', '--cached', '--name-only'))

    def test_changed_publication_plan_cannot_commit(self):
        self.edit(self.package, 'README.md', '\nApproved\n')
        m.prepare_publish(['README.md'], 'approved', self.publish_plan)
        before = m.head()
        self.edit(self.package, 'README.md', '\nConcurrent\n')
        with self.assertRaisesRegex(ValueError, 'changed after'):
            m.publish(self.publish_plan)
        self.assertEqual(before, m.head())

    def test_failed_push_resumes_only_exact_approved_commit(self):
        self.edit(self.package, 'README.md', '\nApproved\n')
        m.prepare_publish(['README.md'], 'approved', self.publish_plan)
        real_git = m.git
        def fail_push(root, *args, **kwargs):
            if args[0] == 'push':
                raise RuntimeError('fixture network failure')
            return real_git(root, *args, **kwargs)
        with patch.object(m, 'git', side_effect=fail_push):
            with self.assertRaisesRegex(RuntimeError, 'network failure'):
                m.publish(self.publish_plan)
        commit = json.loads(self.publish_plan.read_text())['commit']
        self.assertEqual(commit, m.head())
        self.assertNotEqual(commit, m.remote_head())
        self.assertEqual(commit, m.publish(self.publish_plan)['commit'])
        self.assertEqual(commit, m.publish(self.publish_plan)['commit'])

    def test_remote_advance_stops_publication(self):
        self.edit(self.package, 'README.md', '\nApproved\n')
        m.prepare_publish(['README.md'], 'approved', self.publish_plan)
        clone = self.base/'Second user'
        m.fetch(str(self.remote), clone)
        self.run_git(clone, 'config', 'user.name', 'Other')
        self.run_git(clone, 'config', 'user.email', 'other@example.invalid')
        self.edit(clone, 'README.md', '\nOther user\n')
        self.run_git(clone, 'add', 'README.md')
        self.run_git(clone, 'commit', '-m', 'Other user')
        self.run_git(clone, 'push', 'origin', 'HEAD:main')
        before = m.head()
        with self.assertRaisesRegex(ValueError, 'remote changed'):
            m.publish(self.publish_plan)
        self.assertEqual(before, m.head())

    def test_fetch_account_selection_is_local_and_validated(self):
        clone = self.base/'New account cache'
        m.fetch(str(self.remote), clone, username='ShimJitae')
        self.assertEqual('ShimJitae', self.run_git(clone, 'config', '--local', 'credential.username'))
        m.fetch(str(self.remote), clone, username='ReversePI78')
        self.assertEqual('ReversePI78', self.run_git(clone, 'config', '--local', 'credential.username'))
        config = (clone/'.git/config').read_bytes()
        with self.assertRaises(ValueError):
            m.fetch(str(self.remote), clone, username='token@example.com')
        self.assertEqual(config, (clone/'.git/config').read_bytes())
        self.edit(clone, 'README.md', '\nLocal customization\n')
        with self.assertRaisesRegex(ValueError, 'Local source changes'):
            m.fetch(str(self.remote), clone, username='ShimJitae')
        self.assertEqual(config, (clone/'.git/config').read_bytes())

    def test_fetch_fast_forward_and_preserve_dirty_clone(self):
        clone = self.base/'Another PC 도구'/'Source'
        first = m.fetch(str(self.remote), clone)['commit']
        self.edit(self.package, 'README.md', '\nNew source\n')
        m.prepare_publish(['README.md'], 'update', self.publish_plan)
        m.publish(self.publish_plan)
        updated = m.fetch(str(self.remote), clone)['commit']
        self.assertNotEqual(first, updated)
        self.edit(clone, 'README.md', '\nLocal customization\n')
        before = (clone/'README.md').read_bytes()
        with self.assertRaisesRegex(ValueError, 'Local source changes'):
            m.fetch(str(self.remote), clone)
        self.assertEqual(before, (clone/'README.md').read_bytes())

    def test_wrong_origin_push_url_and_credential_urls_are_rejected(self):
        self.run_git(self.package, 'remote', 'set-url', '--push', 'origin', str(self.base/'wrong.git'))
        with self.assertRaisesRegex(ValueError, 'remote differs'):
            m.source_repository()
        for url in ('https://token@github.com/a/b', 'https://github.com/a/b?token=secret', 'https://example.com/a/b'):
            with self.assertRaises(ValueError):
                m.repository_id(url)


if __name__ == '__main__':
    unittest.main(verbosity=2)
