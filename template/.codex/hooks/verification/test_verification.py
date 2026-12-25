"""Behavior tests against real temporary files and process results."""
import concurrent.futures
from contextlib import chdir, redirect_stderr, redirect_stdout
import importlib.util
from io import StringIO
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).with_name('verification.py')
TEST_ASSEMBLY = 'C:/Project Space/Tests/bin/Debug/net10.0/Tests.dll'
VSTEST_BUILD = f'  Tests -> {TEST_ASSEMBLY}'
VSTEST_RUN = f'Test run for {TEST_ASSEMBLY} (.NETCoreApp,Version=v10.0)'
VSTEST_SUMMARY = 'Passed!  - Failed: 0, Passed: 2, Skipped: 0, Total: 2, Duration: 4 ms'
VSTEST_SUCCESS = f'{VSTEST_BUILD}\n{VSTEST_RUN}\n{VSTEST_SUMMARY}'
spec = importlib.util.spec_from_file_location('verification', SCRIPT)
v = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v)

class VerificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='codex-hook-test-')
        self.base = Path(self.temp.name)
        self.root = self.base / 'UnityProject'
        self.root.mkdir()
        self.store = self.base / 'state'
        v.STORE = self.store
        self.env = {**os.environ, 'CODEX_VERIFICATION_STATE': str(self.store)}
        self.turn = 'turn-1'
        self.counter = 0

    def tearDown(self):
        self.temp.cleanup()

    def call(self, event, **args):
        return v.hook({'session_id': 'session-1', 'turn_id': self.turn, 'cwd': str(self.root), 'hook_event_name': event, **args})

    def pre(self, command='echo read', tool='Bash', **args):
        self.counter += 1
        id_ = str(self.counter)
        self.call('PreToolUse', tool_name=tool, tool_use_id=id_, tool_input={'command': command, **args})
        return id_

    def post(self, id_, command='echo read', response=None, tool='Bash', **args):
        return self.call('PostToolUse', tool_name=tool, tool_use_id=id_, tool_input={'command': command, **args}, tool_response=response or {'exit_code': 0, 'output': 'read'})

    def edit(self, name='docs/guide.md', value='changed'):
        path = self.root / name
        patch = '*** Begin Patch\n*** Update File: ' + name + '\n*** End Patch'
        id_ = self.pre(patch, 'apply_patch')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding='utf-8')
        self.post(id_, patch, {'output': 'Success'}, 'apply_patch')
        return path

    def check(self, kind='structure', code=0, mutate=None, cwd=None, args=None):
        command = 'python check.py --kind ' + kind
        workdir = str(cwd or self.root)
        id_ = self.pre(command, workdir=workdir)
        if mutate:
            mutate()
        args = args or [sys.executable, '-c', 'raise SystemExit(' + str(code) + ')']
        process = subprocess.run([sys.executable, str(SCRIPT), 'check', '--kind', kind, '--', *args], cwd=workdir, env=self.env, capture_output=True, text=True)
        return self.post(id_, command, {'exit_code': process.returncode, 'output': process.stdout}, workdir=workdir)

    def auto(self, command, response=None, **args):
        id_ = self.pre(command, 'exec_command', **args)
        return self.post(id_, command, response, tool='exec_command', **args)

    def run_csharp_check(self, command, delegated=False):
        args = ['--kind', 'csharp-test']
        if delegated:
            args.extend(['--parent-token', self.parent_token()])
        stdout = StringIO()
        with chdir(self.root), redirect_stdout(stdout), redirect_stderr(StringIO()):
            code = v.run_check([*args, '--', *command])
        output = stdout.getvalue()
        receipt = re.search(r'CODEX_VERIFICATION_RECEIPT=([a-f0-9]{32})', output).group(1)
        return code, output, receipt

    def state(self):
        path = v.session_state_path(v.norm(self.root), 'session-1', self.turn)
        return json.loads(path.read_text(encoding='utf-8'))

    def test_read_only_and_preexisting_changes(self):
        (self.root / 'existing.cs').write_text('user work')
        id_ = self.pre()
        self.post(id_)
        self.assertEqual({}, self.call('Stop'))
        self.assertEqual([], self.state()['changed'])

    def test_ignored_harness_edit_and_one_retry(self):
        subprocess.run(['git', 'init', '-q', str(self.base)], check=True)
        (self.base / '.git/info/exclude').write_text('/UnityProject/docs/')
        self.edit()
        self.assertEqual('block', self.call('Stop')['decision'])
        id_ = self.pre()
        self.post(id_)
        self.assertIn('structure:missing', self.call('Stop', stop_hook_active=True)['systemMessage'])
        self.assertEqual({}, self.call('Stop', stop_hook_active=False))

    def test_success_invalidated_by_final_edit(self):
        self.edit()
        self.check()
        self.assertEqual('pass', self.state()['checks']['structure']['outcome'])
        self.edit(value='new final text')
        self.assertEqual('block', self.call('Stop')['decision'])

    def test_success_no_unnecessary_retry(self):
        self.edit()
        self.check()
        self.assertEqual({}, self.call('Stop'))

    def test_affected_category_only(self):
        self.edit('src/code.py')
        self.check('test')
        self.edit()
        self.check('structure')
        self.assertEqual({}, self.call('Stop'))

    def test_design_documents_need_design_check(self):
        self.edit('docs/design/systems/turn.md')
        self.check('structure')
        self.assertIn('design:missing', self.call('Stop')['reason'])
        self.edit('docs/design/systems/turn.md', 'changed again')
        self.edit('docs/ai/PROJECT.md')
        self.check('structure')
        self.check('design')
        self.assertEqual({}, self.call('Stop'))

    def test_design_check_command_auto_recognized(self):
        self.assertEqual('design', v.auto_kind('pwsh -NoProfile -File scripts/ai/check-design.ps1'))
        self.assertEqual('structure', v.auto_kind('pwsh -NoProfile -File scripts/ai/check-harness.ps1'))
        self.assertIsNone(v.auto_kind('pwsh -NoProfile -File scripts/ai/check-design.ps1 | Out-Null'))
        self.assertEqual('design', v.category(str(self.root / 'docs' / 'design' / 'README.md')))
        self.assertEqual('structure', v.category(str(self.root / 'docs' / 'ai' / 'PROJECT.md')))

    def test_auto_and_receipt_must_run_in_event_root(self):
        self.edit('docs/ai/guide.md')
        other = self.base / 'Another Project'
        other.mkdir()
        command = 'pwsh -NoProfile -File scripts/ai/check-harness.ps1'
        self.auto(command, workdir=str(other))
        self.auto(command, cwd='../Another Project')
        self.check(cwd=other)
        self.assertNotIn('structure', self.state()['checks'])
        self.assertIn('structure:missing', self.call('Stop')['reason'])
        self.auto(command, workdir='.')
        self.assertEqual({}, self.call('Stop'))

    def test_auto_requires_project_checker_path(self):
        self.edit('docs/ai/guide.md')
        self.edit('docs/design/systems/rules.md')
        for name in ('harness', 'design'):
            script = 'scripts/ai/check-' + name + '.ps1'
            for path in ('../other/' + script, str(self.base / 'Other Project' / script), 'tools/' + script):
                self.auto('pwsh -NoProfile -File "' + path + '"')
        self.assertEqual({}, self.state()['checks'])
        self.auto('pwsh -NoProfile -File ./scripts/ai/check-harness.ps1')
        self.auto("& 'C:/Program Files/PowerShell/7/pwsh.exe' -NoProfile -File '" + str(self.root / 'scripts/ai/check-design.ps1') + "'")
        self.assertEqual({}, self.call('Stop'))

    def test_wrapped_checker_cannot_target_other_project(self):
        self.edit('docs/ai/guide.md')
        for kind, name in [('structure', 'harness'), ('design', 'design')]:
            script = 'scripts/ai/check-' + name + '.ps1'
            for args in (['../other/' + script], [script, '-ProjectRoot', '..']):
                process, receipt = self.delegated(kind, command=['pwsh', '-NoProfile', '-File', *args])
                self.assertEqual(2, process.returncode, process.stderr)
                self.assertIsNone(receipt)

    def test_harness_excludes_unchecked_documents(self):
        self.edit('docs/ai/guide.md')
        path = self.edit('Source/Characters/Design/Selections.md')
        self.auto('pwsh -NoProfile -File scripts/ai/check-harness.ps1')
        self.assertNotIn(v.norm(path), self.state()['checks']['structure']['files'])
        self.assertIn('structure:', self.call('Stop')['reason'])
        self.check('structure')
        self.auto('pwsh -NoProfile -File scripts/ai/check-harness.ps1')
        self.assertEqual({}, self.call('Stop'))

    def test_narrow_harness_failure_survives_broader_document_check(self):
        self.edit('docs/ai/guide.md')
        self.edit('Source/Design/Selections.md')
        command = 'pwsh -NoProfile -File scripts/ai/check-harness.ps1'
        self.post(self.pre(command), command, {'exit_code': 1})
        self.check('structure')
        self.assertIn('structure:harness:fail', self.call('Stop')['reason'])
        self.auto(command)
        self.assertEqual({}, self.call('Stop'))

    @unittest.skipUnless(shutil.which('pwsh'), 'PowerShell 7 필요')
    def test_wrapped_harness_does_not_verify_other_documents(self):
        script = self.root / 'scripts/ai/check-harness.ps1'
        script.parent.mkdir(parents=True)
        script.write_text('exit 0')
        self.edit('Source/Design/Selections.md')
        self.check('structure', args=['pwsh', '-NoProfile', '-File', str(script)])
        self.assertNotIn('structure', self.state()['checks'])
        process, receipt = self.delegated('structure', command=['pwsh', '-NoProfile', '-File', str(script)])
        self.assertEqual(0, process.returncode, process.stderr)
        self.assertEqual(2, self.import_receipt(receipt).returncode)
        self.assertIn('structure:missing', self.call('Stop')['reason'])

    def test_renamed_document_tree_does_not_count_as_root_design(self):
        self.edit('Archive/docs/design/README.md')
        self.auto('pwsh -NoProfile -File scripts/ai/check-design.ps1')
        self.assertIn('structure:missing', self.call('Stop')['reason'])

    def test_script_checks_cannot_cover_csharp(self):
        self.edit('Assets/Code.cs')
        self.edit('tools/check.py')
        for command in ('pytest', 'python -m unittest', 'npm test', 'go test', 'cargo check'):
            self.auto(command)
        self.check('test')
        _, receipt = self.delegated('test')
        self.assertEqual(0, self.import_receipt(receipt).returncode)
        self.assertIn('code:missing', self.call('Stop')['reason'])
        self.auto('dotnet build')
        self.assertEqual({}, self.call('Stop'))

    def test_script_and_csharp_test_failures_are_independent(self):
        self.edit('Assets/Code.cs')
        self.edit('tools/check.py')
        command = 'dotnet test'
        self.post(self.pre(command), command, {'exit_code': 3})
        self.auto('dotnet build')
        self.auto('pytest')
        self.assertIn('test:fail', self.call('Stop')['reason'])
        self.auto('dotnet test', response={'exit_code': 0, 'output': VSTEST_SUCCESS})
        self.assertEqual({}, self.call('Stop'))

    def test_csharp_auto_requires_a_nonzero_completed_test_run(self):
        self.edit('Assets/Code.cs')
        for summary in ('', 'Passed: 2', 'No test matches the given testcase filter.',
                        'Passed!  - Failed: 0, Passed: 0, Skipped: 0, Total: 0',
                        'Passed!  - Failed: 0, Passed: 0, Skipped: 2, Total: 2'):
            output = f'{VSTEST_BUILD}\n{VSTEST_RUN}\n{summary}'
            with self.subTest(output=output):
                self.auto('dotnet test', response={'exit_code': 0, 'output': output})
                self.assertEqual('unavailable', self.state()['check_results']['csharp-test']['outcome'])
        self.assertIn('csharp-code:unavailable', self.call('Stop')['reason'])
        self.auto('dotnet test', response={
            'content': [{'type': 'text', 'text': 'Process exited with code 0\n' + VSTEST_SUCCESS + '\n'}]})
        self.assertEqual('pass', self.state()['check_results']['csharp-test']['outcome'])
        self.assertEqual({}, self.call('Stop', stop_hook_active=True))

    def test_csharp_auto_does_not_mix_build_output_with_unbuilt_test_assemblies(self):
        self.edit('Assets/Code.cs')
        unbuilt_run = VSTEST_RUN.replace('net10.0/Tests.dll', 'net9.0/Tests.dll')
        for output in (VSTEST_SUMMARY, f'{VSTEST_RUN}\n{VSTEST_SUMMARY}',
                       f'{VSTEST_BUILD}\n{unbuilt_run}\n{VSTEST_SUMMARY}',
                       f'{VSTEST_BUILD}\n{VSTEST_RUN}\n{VSTEST_SUMMARY}\n{unbuilt_run}'):
            with self.subTest(output=output):
                self.auto('dotnet test', response={'exit_code': 0, 'output': output})
                self.assertEqual('unavailable', self.state()['check_results']['csharp-test']['outcome'])

    def test_korean_vstest_summary_reports_executed_tests(self):
        self.edit('Assets/Code.cs')
        run = f'{TEST_ASSEMBLY}(.NETCoreApp,Version=v10.0)에 대한 테스트 실행'
        for summary, outcome in (
            ('통과! - 실패: 0, 통과: 0, 건너뜀: 0, 전체: 0, 기간: 4 ms', 'unavailable'),
            ('통과! - 실패: 0, 통과: 2, 건너뜀: 0, 전체: 2, 기간: 4 ms', 'pass'),
            ('테스트를 실행했습니다.\n총 테스트 수: 2\n     통과: 2', 'pass'),
        ):
            with self.subTest(summary=summary):
                self.auto('dotnet test', response={'exit_code': 0, 'output': f'{VSTEST_BUILD}\n{run}\n{summary}'})
                self.assertEqual(outcome, self.state()['check_results']['csharp-test']['outcome'])

    def test_dotnet_test_pipe_uses_utf8_independent_of_default_encoding(self):
        expected = '테스트를 실행했습니다.\n'
        payload = expected.encode('utf-8') + b'\xff'
        source = f'import sys; sys.stdout.buffer.write({payload!r})'
        real_popen = v.subprocess.Popen
        def popen_with_ascii_default(*args, **kwargs):
            return real_popen(*args, **{'encoding': 'ascii', **kwargs})

        echoed = StringIO()
        with patch.object(v.subprocess, 'Popen', side_effect=popen_with_ascii_default), redirect_stdout(echoed):
            code, output = v.run_dotnet_test([sys.executable, '-c', source])
        self.assertEqual(0, code)
        self.assertEqual(expected + '\ufffd', output)
        self.assertEqual(output, echoed.getvalue())

    def test_csharp_auto_rejects_reused_binaries_even_with_passing_tests(self):
        self.edit('Assets/Code.cs')
        for command in ('dotnet test --no-build', 'dotnet test bin/Code.Tests.dll',
                        'dotnet test --test-modules TestRunner',
                        'dotnet test -p:VSTestNoBuild=True',
                        'dotnet test -p:SkipCompilerExecution=true',
                        'dotnet test --property VSTestNoBuild=true',
                        'dotnet test /p:BuildProjectReferences=false'):
            with self.subTest(command=command):
                self.auto(command, response={'exit_code': 0, 'output': VSTEST_SUCCESS})
                self.assertEqual('unavailable', self.state()['check_results']['csharp-test']['outcome'])
        self.assertIn('csharp-code:unavailable', self.call('Stop')['reason'])

    def test_msbuild_test_targets_do_not_count_as_compilation(self):
        self.edit('Assets/Code.cs')
        self.auto('dotnet build -t:VSTest -p:VSTestNoBuild=true Tests.csproj')
        self.assertEqual({}, self.state()['checks'])
        for command in (
            ['dotnet', 'build', '/t:VSTest'],
            ['dotnet', 'msbuild', '-t:VSTest', '-p:VSTestNoBuild=true', 'Tests.csproj'],
            ['dotnet', 'msbuild', '-target:Clean;VSTest'],
            ['msbuild', '/target:Build,VSTest'],
            ['msbuild', '-target', 'VSTest'],
        ):
            with self.subTest(command=command), self.assertRaisesRegex(ValueError, 'VSTest'):
                v.execution_kind('csharp-compile', command, self.root)
        self.auto('dotnet build -t:Build Tests.csproj')
        self.assertEqual('pass', self.state()['check_results']['csharp-compile']['outcome'])
        self.assertEqual({}, self.call('Stop'))

    def test_direct_and_delegated_csharp_test_use_the_same_evidence(self):
        self.edit('Assets/Code.cs')
        for flags, code, output, expected_code, expected in (
            (['test'], 0, 'No test is available.', 2, 'unavailable'),
            (['test', '--no-build'], 0, VSTEST_SUCCESS, 2, 'unavailable'),
            (['vstest', 'bin/Code.Tests.dll'], 0, VSTEST_SUCCESS, 2, 'unavailable'),
            (['test', '--no-build'], 7, '', 7, 'fail'),
            (['test'], 0, VSTEST_SUCCESS, 0, 'pass'),
        ):
            with self.subTest(flags=flags, expected=expected):
                with patch.object(v, 'run_dotnet_test', return_value=(code, output)):
                    direct_id = self.pre('python check.py --kind csharp-test')
                    direct_code, direct_output, _ = self.run_csharp_check(['dotnet', *flags])
                    self.post(direct_id, 'python check.py --kind csharp-test',
                              {'exit_code': direct_code, 'output': direct_output})
                    self.assertEqual(expected, self.state()['check_results']['csharp-test']['outcome'])
                    delegated_code, _, receipt = self.run_csharp_check(['dotnet', *flags], delegated=True)
                self.assertEqual(expected_code, direct_code)
                self.assertEqual(expected_code, delegated_code)
                self.assertEqual(0, self.import_receipt(receipt).returncode)
                self.assertEqual(expected, self.state()['check_results']['csharp-test']['outcome'])
        self.assertEqual({}, self.call('Stop'))

    def test_legacy_csharp_pass_receipts_cannot_satisfy_current_changes(self):
        self.edit('Assets/Code.cs')
        command = 'python check.py --kind csharp-test'
        id_ = self.pre(command)
        with patch.object(v, 'run_dotnet_test', return_value=(0, VSTEST_SUCCESS)):
            _, output, direct = self.run_csharp_check(['dotnet', 'test'])
            _, _, delegated = self.run_csharp_check(['dotnet', 'test'], delegated=True)
        for receipt in (direct, delegated):
            path = self.store / 'receipts' / (receipt + '.json')
            data = json.loads(path.read_bytes())
            data.pop('csharp_test_verified')
            path.write_text(json.dumps(data))
        self.post(id_, command, {'exit_code': 0, 'output': output})
        self.assertEqual({}, self.state()['checks'])
        self.assertEqual(2, self.import_receipt(delegated).returncode)
        self.assertIn('csharp-code:missing', self.call('Stop')['reason'])

    def test_unity_receipt_requires_a_fresh_report_with_passing_tests(self):
        self.edit('Assets/Code.cs')
        report = self.root / 'Temp' / 'editmode.xml'
        report.parent.mkdir()
        passed = '<test-run result="Passed" passed="1" failed="0" />'
        report.write_text(passed)
        earlier = time.time() - 60
        os.utime(report, (earlier, earlier))
        command = ['Unity.exe', '-projectPath', '.', '-runTests', '-testResults', 'Temp/editmode.xml']
        for result, expected_code, expected in (
            (None, 2, 'unavailable'),
            ('<test-run result="Passed" passed="0" failed="0" />', 2, 'unavailable'),
            (passed, 0, 'pass'),
        ):
            with self.subTest(result=result):
                def run_unity(_):
                    if result is not None:
                        report.write_text(result)
                    return 0
                with patch.object(v.subprocess, 'call', side_effect=run_unity):
                    code, _, receipt = self.run_csharp_check(command, delegated=True)
                self.assertEqual(expected_code, code)
                self.assertEqual(0, self.import_receipt(receipt).returncode)
                self.assertEqual(expected, self.state()['check_results']['csharp-test']['outcome'])

    def test_unity_compile_inputs_invalidate_code_evidence(self):
        for index, name in enumerate(('Assets/Logic.asmdef', 'Assets/Tests.asmref', 'Packages/manifest.json', 'Packages/packages-lock.json')):
            with self.subTest(path=name):
                self.turn = 'compile-' + str(index)
                self.edit('Assets/Code.cs', 'v' + str(index))
                self.auto('dotnet build')
                self.edit(name)
                self.check('structure')
                self.auto('python -m pytest')
                self.assertEqual('block', self.call('Stop')['decision'])
                self.auto('dotnet build')
                self.assertEqual({}, self.call('Stop'))

    @unittest.skipUnless(shutil.which('pwsh'), 'PowerShell 7 필요')
    def test_delegated_csharp_check_ignores_script_edits_but_not_assembly_edits(self):
        # 독립 실행기의 종료 코드로 승계 범위만 검사한다. 실제 C# 컴파일은 실행하지 않는다.
        wrapper = self.root / 'check-csharp.ps1'
        wrapper.write_text('exit 0')
        self.edit('Assets/Code.cs')
        process, receipt = self.delegated('csharp-compile', command=['pwsh', '-NoProfile', '-File', str(wrapper)])
        self.assertEqual(0, process.returncode, process.stderr)
        self.edit('Tools/check.py')
        self.assertEqual(0, self.import_receipt(receipt).returncode)
        self.edit('Assets/Logic.asmdef')
        self.assertEqual(2, self.import_receipt(receipt).returncode)
        self.assertEqual('block', self.call('Stop')['decision'])

    def test_auto_checks_reject_external_targets_and_non_checks(self):
        self.edit('Assets/Code.cs')
        self.edit('tools/check.py')
        other = self.base / 'Other Project'
        for command in (
            'dotnet test C:/Other/Other.csproj', 'pytest C:/Other/tests',
            r'dotnet build ..\Other\Other.slnx', 'python -m unittest discover -s ../other',
            'dotnet test --project="' + str(other / 'Other.csproj') + '"',
            "dotnet test --solution '../Other Project/A.sln'", 'dotnet build --project=../x.csproj',
            r'pytest --rootdir=..\Other', 'pytest "' + str(other) + '"',
            'cargo test --manifest-path ../other/Cargo.toml', 'npm test --prefix=../other',
            'go test ../other/...', 'dotnet test --help', 'python -m pytest "--collect-only"', 'pytest --co',
            'dotnet test --project=Logic.fsproj', 'dotnet build Another.vbproj',
            'dotnet build -?', 'dotnet test @args.rsp', 'pytest "$OTHER/tests"',
            'dotnet test --project ../other.csproj --filter "Name=X"',
        ):
            with self.subTest(command=command):
                self.auto(command)
                self.assertEqual({}, self.state()['checks'])
        self.auto('dotnet test --project="' + str(self.root / 'Local App' / 'Tests.csproj') + '" -c Debug',
                  response={'exit_code': 0, 'output': VSTEST_SUCCESS})
        self.auto('pytest --rootdir=. "local tests" -q')
        self.assertEqual({}, self.call('Stop'))

    def test_direct_and_delegated_kind_reject_other_languages_and_help(self):
        self.edit('Assets/Code.cs')
        self.edit('tools/check.py')
        for kind, command in (
            ('csharp-test', [sys.executable, '-m', 'unittest']),
            ('test', [sys.executable, '-m', 'unittest', '--help']),
            ('test', [sys.executable, '-m', 'unittest', 'discover', '-s', '../other']),
        ):
            self.check(kind, args=command)
            self.assertEqual({}, self.state()['checks'])
            process, receipt = self.delegated(kind, command=command)
            self.assertEqual(2, process.returncode, process.stderr)
            self.assertIsNone(receipt)
        self.assertFalse(list((self.store / 'receipts').glob('*.json')))
        self.assertEqual('block', self.call('Stop')['decision'])

    def test_explicit_command_scope(self):
        for kind, command in (
            ('csharp-test', ['python', '-m', 'pytest']),
            ('csharp-test', ['npm', 'test']),
            ('csharp-compile', ['cargo', 'check']),
            ('csharp-test', ['dotnet', 'build']),
            ('test', ['dotnet', 'test', '--list-tests']),
            ('compile', ['dotnet', 'build', '--help']),
            ('compile', ['dotnet', '--info']),
            ('test', ['dotnet', 'test', '--project', '../Elsewhere/Other.csproj']),
            ('test', ['dotnet', 'test', '--project=C:/Other/Other.csproj']),
            ('test', ['pytest', str(self.base / 'Other tests')]),
            ('test', ['python', '-m', 'pytest', '--rootdir=../x']),
            ('test', ['Unity.exe', '-runTests', '-projectPath', '../other']),
            ('test', ['Unity.exe', '-batchmode', '-quit', '-projectPath', '.']),
            ('csharp-test', ['Unity.exe', '-batchmode', '-quit', '-projectPath', '.']),
            ('csharp-compile', ['Unity.exe', '-projectPath', '.', '-runTests']),
            ('unity', ['Unity', '-projectPath=' + str(self.base / 'Other Project')]),
            ('compile', ['Unity', '-projectPath', 'NestedProject']),
            ('compile', ['Unity', '-batchmode', '-quit']),
        ):
            with self.subTest(command=command), self.assertRaises(ValueError):
                v.execution_kind(kind, command, self.root)
        self.assertEqual('csharp-compile', v.execution_kind('compile', ['dotnet', 'build', './Tests/App.slnx'], self.root))
        self.assertEqual('csharp-test', v.execution_kind('test', ['Unity.exe', '-projectPath', str(self.root), '-runTests'], self.root))
        self.assertEqual('csharp-test', v.execution_kind('csharp-test', ['Unity.exe', '-batchmode', '-projectPath', '.', '-runTests'], self.root))
        self.assertEqual('test', v.execution_kind('test', [sys.executable, '-m', 'unittest', 'discover', '-s', 'tests'], self.root))

    def test_powershell_requires_real_completion_and_local_scope(self):
        config = json.loads((SCRIPT.parents[2] / 'hooks.json').read_text(encoding='utf-8'))
        for event in ('PreToolUse', 'PostToolUse'):
            self.assertTrue(any(re.fullmatch(group.get('matcher', '.*'), 'PowerShell') and
                                any('verification/launch.ps1' in hook.get('commandWindows', '') for hook in group['hooks'])
                                for group in config['hooks'][event]))
        self.edit('Code.slnx')
        self.edit('tools/check.cjs')
        self.edit('tools/check.mjs')
        for command, response in (('dotnet test', {'output': 'ready'}), ('pytest ../other', {'exit_code': 0})):
            self.post(self.pre(command, 'PowerShell'), command, response, tool='PowerShell')
        self.assertEqual({}, self.state()['checks'])
        for command in ('dotnet build Code.slnx', 'npm test'):
            self.post(self.pre(command, 'PowerShell'), command, tool='PowerShell')
        self.assertEqual({'code', 'csharp-code'}, set(self.state()['checks']))
        self.assertEqual({}, self.call('Stop'))

    def test_harness_covers_only_checked_role_files(self):
        roles = ('game_design_lead', 'game_art_lead', 'unity_development_lead', 'unity_explorer',
                 'unity_docs_researcher', 'unity_reviewer', 'game_design_producer', 'game_art_producer',
                 'unity_developer', 'unity_validator')
        command = 'pwsh -NoProfile -File scripts/ai/check-harness.ps1'
        for role in roles:
            self.edit('.codex/agents/' + role + '.toml')
        self.auto(command)
        self.assertEqual({}, self.state()['checks'])
        self.edit('.codex/agents/STUDIO_WORKFLOW.md')
        self.auto(command)
        self.assertEqual(len(roles) + 1, len(self.state()['checks']['structure']['files']))
        self.edit('.codex/agents/personal.toml')
        self.auto(command)
        self.assertIn('structure:', self.call('Stop')['reason'])

    def test_failed_check_not_pass(self):
        self.edit()
        self.check(code=7)
        self.assertIn('structure:fail', self.call('Stop')['reason'])

    def test_pending_exec_not_pass(self):
        self.edit('src/code.py')
        id_ = self.pre('dotnet build')
        self.post(id_, 'dotnet build', {'session_id': 123, 'output': 'running'})
        self.assertIn('code:missing', self.call('Stop')['reason'])

    def test_check_changing_files_is_stale(self):
        path = self.edit()
        self.check(mutate=lambda: path.write_text('generated new text'))
        self.assertIn('structure:stale', self.call('Stop')['reason'])

    def test_console_ready_not_compile(self):
        self.edit('src/code.cs')
        id_ = self.pre('GetState', 'mcp__unity__GetState')
        self.post(id_, 'GetState', {'isCompiling': False, 'errorCount': 0}, 'mcp__unity__GetState')
        self.assertIn('code:missing', self.call('Stop')['reason'])

    def test_receipt_cannot_be_reused(self):
        self.edit()
        self.check()
        receipt_id = next((self.store / 'receipts').glob('*.json')).stem
        self.edit(value='later change')
        id_ = self.pre('echo receipt')
        self.post(id_, 'echo receipt', {'exit_code': 0, 'output': 'CODEX_VERIFICATION_RECEIPT=' + receipt_id})
        self.assertEqual('block', self.call('Stop')['decision'])

    def test_session_turn_and_cwd_isolation(self):
        self.edit()
        self.assertEqual({}, v.hook({'hook_event_name': 'Stop', 'session_id': 'different', 'cwd': str(self.root)}))
        self.turn = 'next-human-turn'
        id_ = self.pre()
        self.post(id_)
        self.assertEqual({}, self.call('Stop'))

    def test_external_patch_path_and_same_metadata_hash(self):
        target = self.base / 'global.md'
        target.write_text('old')
        stat = target.stat()
        command = '*** Begin Patch\n*** Update File: ' + str(target) + '\n*** End Patch'
        id_ = self.pre(command, 'apply_patch')
        target.write_text('new')
        os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.post(id_, command, tool='apply_patch')
        self.assertIn(v.norm(target), self.state()['changed'])

    def test_generated_unity_library_excluded(self):
        id_ = self.pre()
        path = self.root / 'Library' / 'cache.bin'
        path.parent.mkdir()
        path.write_bytes(b'generated')
        self.post(id_)
        self.assertEqual({}, self.call('Stop'))

    def test_partial_scan_warns_even_without_detected_changes(self):
        (self.root / 'a-visible.md').write_text('baseline')
        unseen = self.root / 'z-unseen.cs'
        unseen.write_text('old')
        with patch.object(v, 'LIMIT', 1):
            id_ = self.pre('edit via shell')
            unseen.write_text('invisible change')
            self.post(id_, 'edit via shell')
            self.assertEqual([], self.state()['changed'])
            output = self.call('Stop')
        self.assertNotIn('decision', output)
        self.assertIn('tracking:partial', output['systemMessage'])

    def test_transient_partial_scan_remains_unverified(self):
        self.edit('src/code.cs')
        (self.root / 'existing.md').write_text('baseline')
        id_ = self.pre()
        with patch.object(v, 'LIMIT', 1):
            self.post(id_)
        process, receipt = self.delegated()
        self.assertEqual(2, process.returncode)
        self.assertIn('file tracking is incomplete', process.stderr)
        self.assertIsNone(receipt)
        first_stop = self.call('Stop')
        self.assertIn('tracking:partial', first_stop['reason'])
        self.assertIn('tracking:partial', self.call('Stop', stop_hook_active=True)['systemMessage'])

    def test_protocol_text_output_and_shell_batch(self):
        self.assertEqual(0, v.exit_code('Process exited with code 0\nOutput: done'))
        self.assertEqual(1, v.exit_code({'content': [{'text': '{"exit_code":1}'}]}))
        self.assertIsNone(v.auto_kind('dotnet build; echo done'))
        self.assertIsNone(v.auto_kind('echo dotnet build'))

    def test_concurrent_callbacks_keep_all_changes(self):
        id_ = self.pre()
        self.post(id_)
        for i in range(8):
            (self.root / ('doc' + str(i) + '.md')).write_text('changed')
        payload = {'hook_event_name': 'PostToolUse', 'session_id': 'session-1', 'turn_id': self.turn, 'cwd': str(self.root), 'tool_name': 'Bash', 'tool_input': {'command': 'echo read'}, 'tool_response': {'exit_code': 0}}
        def callback(i):
            return subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps({**payload, 'tool_use_id': str(i)}), text=True, capture_output=True, env=self.env)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(callback, range(8)))
        self.assertTrue(all(json.loads(p.stdout) == {} for p in results), [p.stdout + p.stderr for p in results])
        self.assertEqual(8, len(self.state()['changed']))

    def test_missing_executable_and_unavailable(self):
        self.edit('scene.unity')
        id_ = self.pre('python check.py --kind unity')
        process = subprocess.run([sys.executable, str(SCRIPT), 'check', '--kind', 'unity', '--', str(self.root / 'missing.exe')], cwd=self.root, env=self.env, capture_output=True, text=True)
        self.assertEqual(127, process.returncode)
        self.post(id_, 'python check.py --kind unity', {'exit_code': 127, 'output': process.stdout})
        self.assertIn('unity:unavailable', self.call('Stop')['reason'])
        self.assertNotIn('decision', self.call('Stop', stop_hook_active=True))

    def parent_token(self):
        path = v.session_state_path(v.norm(self.root), 'session-1', self.turn)
        return path.stem + ':' + self.state()['run_id']

    def delegated(self, kind='test', code=0, command=None, cwd=None, token=None):
        process = subprocess.run([sys.executable, str(SCRIPT), 'check', '--parent-token', token or self.parent_token(), '--kind', kind, '--', *(command or [sys.executable, '-c', 'raise SystemExit(' + str(code) + ')'])], cwd=cwd or self.root, env=self.env, capture_output=True, text=True)
        found = re.search(r'CODEX_VERIFICATION_RECEIPT=([a-f0-9]{32})', process.stdout)
        return process, found.group(1) if found else None

    def import_receipt(self, receipt, token=None, cwd=None):
        return subprocess.run([sys.executable, str(SCRIPT), 'import-check', '--parent-token', token or self.parent_token(), '--receipt', receipt], cwd=cwd or self.root, env=self.env, capture_output=True, text=True)

    def test_parent_success_when_child_shares_session_and_cwd(self):
        self.edit('src/code.py')
        token = self.parent_token()
        child = {'session_id': 'session-1', 'turn_id': 'child-turn', 'cwd': str(self.root), 'tool_name': 'Bash', 'tool_use_id': 'child-tool'}
        v.hook({**child, 'hook_event_name': 'PreToolUse'})
        process, receipt = self.delegated(token=token)
        self.assertEqual(0, process.returncode, process.stderr)
        v.hook({**child, 'hook_event_name': 'PostToolUse', 'tool_response': {'exit_code': 0, 'output': process.stdout}})
        self.assertIn('code:missing', self.call('Stop')['reason'])
        self.assertEqual(0, self.import_receipt(receipt, token=token).returncode)
        self.assertEqual({}, self.call('Stop', stop_hook_active=True))

    def test_active_legacy_parent_keeps_its_token_after_update(self):
        self.edit('src/code.py')
        root = v.norm(self.root)
        current = v.session_state_path(root, 'session-1', self.turn)
        legacy = v.session_state_path(root, 'session-1', '')
        current.rename(legacy)
        token = self.parent_token()
        self.assertTrue(token.startswith(legacy.stem + ':'))
        process, receipt = self.delegated(token=token)
        self.assertEqual(0, process.returncode, process.stderr)
        self.assertEqual(0, self.import_receipt(receipt, token=token).returncode)
        self.assertEqual({}, self.call('Stop'))

    def test_parent_failed_check_never_passes(self):
        self.edit('src/code.py')
        process, receipt = self.delegated(code=9)
        self.assertEqual(9, process.returncode)
        self.assertEqual(0, self.import_receipt(receipt).returncode)
        self.assertIn('code:fail', self.call('Stop')['reason'])

    def test_parent_changed_during_check_rejected(self):
        self.edit('src/code.py')
        process, receipt = self.delegated(command=[sys.executable, '-c', "from pathlib import Path; Path('src/code.py').write_text('generated')"])
        self.assertEqual(0, process.returncode)
        self.assertEqual(2, self.import_receipt(receipt).returncode)
        self.assertIn('code:missing', self.call('Stop')['reason'])

    def test_parent_edit_after_check_rejected(self):
        self.edit('src/code.py')
        _, receipt = self.delegated()
        self.edit('src/code.py', value='new final version')
        self.assertEqual(2, self.import_receipt(receipt).returncode)

    def test_parent_new_same_category_file_rejected(self):
        self.edit('src/code.py')
        _, receipt = self.delegated()
        (self.root / 'another.py').write_text('new code')
        self.assertEqual(2, self.import_receipt(receipt).returncode)

    def test_parent_document_edit_keeps_code_evidence(self):
        self.edit('src/code.py')
        _, receipt = self.delegated()
        self.edit()
        self.assertEqual(0, self.import_receipt(receipt).returncode)
        self.check('structure')
        self.assertEqual({}, self.call('Stop'))

    def test_parent_final_edit_invalidates_only_affected_kind(self):
        self.edit('src/code.py')
        self.edit()
        _, receipt = self.delegated()
        self.assertEqual(0, self.import_receipt(receipt).returncode)
        self.check('structure')
        self.edit(value='documentation updated')
        reason = self.call('Stop')['reason']
        self.assertIn('structure:', reason)
        self.assertNotIn('code:', reason)

    def test_parent_wrong_project_or_task_rejected(self):
        self.edit('src/code.py')
        _, receipt = self.delegated()
        other = self.base / 'OtherProject'
        other.mkdir()
        self.assertEqual(2, self.import_receipt(receipt, cwd=other).returncode)
        wrong = self.parent_token().split(':')[0] + ':' + ('0' * 32)
        self.assertEqual(2, self.import_receipt(receipt, token=wrong).returncode)
        process, new_receipt = self.delegated(cwd=other)
        self.assertEqual(2, process.returncode)
        self.assertIsNone(new_receipt)

    def test_parent_old_run_receipt_rejected_even_same_hashes(self):
        self.edit('src/code.py')
        token = self.parent_token()
        _, receipt = self.delegated()
        self.call('Stop')
        self.call('Stop', stop_hook_active=True)
        self.turn = 'next-human-turn'
        id_ = self.pre()
        self.post(id_)
        self.assertNotEqual(token, self.parent_token())
        self.assertEqual(2, self.import_receipt(receipt, token=token).returncode)

    def test_parent_unfinished_and_unavailable_not_pass(self):
        self.edit('src/code.py')
        _, receipt = self.delegated()
        path = self.store / 'receipts' / (receipt + '.json')
        result = json.loads(path.read_text())
        result.pop('finished')
        path.write_text(json.dumps(result))
        self.assertEqual(2, self.import_receipt(receipt).returncode)
        _, receipt = self.delegated(command=[str(self.root / 'not-installed.exe')])
        self.assertEqual(0, self.import_receipt(receipt).returncode)
        self.assertIn('code:unavailable', self.call('Stop')['reason'])

    def test_parent_concurrent_imports_preserve_both_categories(self):
        self.edit('src/code.py')
        self.edit()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(self.delegated, ['test', 'structure']))
            imports = list(pool.map(lambda pair: self.import_receipt(pair[1]), results))
        self.assertTrue(all(result.returncode == 0 for result in imports), [p.stderr for p in imports])
        self.assertEqual({'code', 'structure'}, set(self.state()['checks']))
        self.assertEqual({}, self.call('Stop'))

    def test_parent_invalid_token_never_executes_command(self):
        self.edit('src/code.py')
        process, receipt = self.delegated(token='../not-a-token', command=[sys.executable, '-c', "from pathlib import Path; Path('should-not-exist').touch()"])
        self.assertEqual(2, process.returncode)
        self.assertIsNone(receipt)
        self.assertFalse((self.root / 'should-not-exist').exists())

    def test_compile_pass_does_not_erase_test_failure(self):
        self.edit('src/code.py')
        _, failed = self.delegated('test', code=7)
        _, passed = self.delegated('compile')
        self.assertEqual(0, self.import_receipt(failed).returncode)
        self.assertEqual(0, self.import_receipt(passed).returncode)
        self.assertIn('code:test:fail', self.call('Stop')['reason'])

    def test_old_success_cannot_replace_new_failure(self):
        self.edit('src/code.py')
        _, passed = self.delegated()
        _, failed = self.delegated(code=7)
        self.assertEqual(0, self.import_receipt(failed).returncode)
        self.assertEqual(2, self.import_receipt(passed).returncode)
        self.assertIn('code:fail', self.call('Stop')['reason'])

    def test_compile_and_test_parallel_preserve_failure(self):
        self.edit('src/code.py')
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            successful = pool.submit(self.delegated, 'compile')
            failed = pool.submit(self.delegated, 'test', 7)
            receipts = [successful.result()[1], failed.result()[1]]
            results = list(pool.map(self.import_receipt, receipts))
        self.assertTrue(all(p.returncode == 0 for p in results))
        self.assertEqual({'compile', 'test'}, set(self.state()['check_results']))
        self.assertIn('code:test:fail', self.call('Stop')['reason'])

    def test_new_success_can_resolve_same_kind_failure(self):
        self.edit('src/code.py')
        _, failed = self.delegated(code=7)
        self.assertEqual(0, self.import_receipt(failed).returncode)
        _, passed = self.delegated()
        self.assertEqual(0, self.import_receipt(passed).returncode)
        self.assertEqual({}, self.call('Stop'))

if __name__ == '__main__':
    unittest.main(verbosity=2)
