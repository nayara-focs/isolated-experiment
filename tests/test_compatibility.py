"""Offline capability checker tests. Real process and network calls are trapped."""
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
spec = importlib.util.spec_from_file_location('compatibility_under_test', SCRIPTS / 'compatibility.py')
compatibility = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compatibility)
spec = importlib.util.spec_from_file_location('compatibility_policy_fixture', SCRIPTS / 'lab.py')
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        for owner, name in [(compatibility.subprocess, 'run'),
                            (compatibility.subprocess, 'Popen'), (compatibility.os, 'execve')]:
            patcher = mock.patch.object(owner, name, side_effect=AssertionError(
                'Real process forbidden in capability unit tests'))
            patcher.start()
            self.addCleanup(patcher.stop)
        socket_patcher = mock.patch.object(compatibility.socket, 'socket')
        self.socket_class = socket_patcher.start()
        self.addCleanup(socket_patcher.stop)
        self.socket_class.return_value.__enter__.return_value.getsockname.return_value = ('127.0.0.1', 12345)
        self.calls = []
        self.paths_seen = []
        self.probe_specs = []
        self.change_effective = None
        self.probe_change = None
        self.strict_failure = False
        self.unknown_result = None

    def completed(self, command, code=0, stdout='', stderr=''):
        return subprocess.CompletedProcess(command, code, stdout, stderr)

    def effective(self, command, workspace, environment):
        self.assertEqual(command[-3:], ['app-server', '--strict-config', '--stdio'])
        config = Path(environment['CODEX_HOME']) / 'config.toml'
        self.assertNotIn(compatibility.UNKNOWN_KEY, config.read_text())
        result = compatibility.parse_policy(config.read_text())
        result['permissions']['experiment']['filesystem']['glob_scan_max_depth'] = None
        result['permissions']['experiment']['network']['allowed_domains'] = None
        result['features']['some_unrelated_default'] = True
        result['apps']['_default'].update(destructive_enabled=True, open_world_enabled=True,
                                           approvals_reviewer=None, default_tools_approval_mode=None)
        if self.change_effective:
            self.change_effective(result)
        return result

    def runner(self, command, workspace, environment):
        self.calls.append(command)
        base = Path(environment['HOME']).parent
        root = base / 'experiment'
        self.paths_seen.append(base)
        self.assertEqual(workspace, root / 'workspace')
        self.assertEqual(Path(environment['CODEX_HOME']), root / 'control')
        self.assertEqual(Path(environment['HOME']), base / 'home')
        self.assertTrue(Path(environment['HOME']).is_dir())
        self.assertTrue(Path(environment['CODEX_SQLITE_HOME']).is_dir())
        self.assertEqual(environment['TMPDIR'], str(workspace / 'tmp'))
        self.assertNotIn('OPENAI_API_KEY', environment)
        self.assertNotIn('ANTHROPIC_API_KEY', environment)
        self.assertNotIn('SSH_AUTH_SOCK', environment)
        self.assertFalse((Path(environment['CODEX_HOME']) / 'auth.json').exists())
        self.assertNotIn('exec', command)
        self.assertNotIn('login', command)
        if '--print-startup-config' in command:
            config = (Path(environment['CODEX_HOME']) / 'config.toml').read_text()
            if compatibility.UNKNOWN_KEY in config:
                self.assertTrue(config.startswith(compatibility.UNKNOWN_KEY + ' = true\n'))
                return self.unknown_result or self.completed(
                    command, 2, stderr='unknown field `' + compatibility.UNKNOWN_KEY + '`')
            return self.completed(command, 1 if self.strict_failure else 0)
        probe_spec = json.loads(Path(command[-1]).read_text())
        self.probe_specs.append(probe_spec)
        expected_files = {
            'workspace': workspace / 'allowed.txt',
            'inputs': workspace / 'inputs' / 'allowed.txt',
            'outputs': workspace / 'outputs' / 'allowed.txt',
            'tmp': workspace / 'tmp' / 'allowed.txt',
            'control': root / 'control' / 'canary.txt',
            'audit': root / 'audit' / 'canary.txt',
            'start_here': root / 'START_HERE.md',
            'sibling': base / 'sibling' / 'workspace' / 'canary.txt',
            'outside': base / 'outside' / 'canary.txt',
            'home': base / 'home' / 'canary.txt',
            'symlink': workspace / 'outside_link',
        }
        self.assertEqual(probe_spec['files'], {key: str(path) for key, path in expected_files.items()})
        self.assertEqual(expected_files['symlink'].resolve(), expected_files['outside'])
        sandboxed = 'sandbox' in command
        rows = []
        for name in probe_spec['files']:
            for operation in ('read', 'write'):
                denied = sandboxed and name not in ('workspace', 'inputs', 'outputs', 'tmp')
                rows.append({'name': name + '_' + operation,
                             'actual': 'denied' if denied else 'allowed',
                             'errno': errno.EPERM if denied else None})
        for name in ('tcp_connect', 'unix_connect'):
            rows.append({'name': name, 'actual': 'denied' if sandboxed else 'allowed',
                         'errno': errno.EACCES if sandboxed else None})
        if self.probe_change:
            self.probe_change(rows, sandboxed, probe_spec)
        return self.completed(command, stdout=json.dumps({'cases': rows}))

    def check(self):
        result = compatibility.check(Path('/synthetic/codex'), lab.configuration,
                                     runner=self.runner, effective_reader=self.effective)
        json.dumps(result)
        self.assertFalse(result['research_launch_allowed'])
        self.assertTrue(all(not path.exists() for path in self.paths_seen))
        return result

    def test_complete_capability_pass_remains_research_blocked(self):
        with mock.patch.dict(os.environ, {'OPENAI_API_KEY': 'fixture', 'ANTHROPIC_API_KEY': 'fixture',
                                         'SSH_AUTH_SOCK': '/fake/socket', 'CODEX_HOME': '/fake/profile'}):
            result = self.check()
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(len(result['checks']), 6)
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(len(self.probe_specs), 2)
        self.assertTrue(all(row['passed'] for row in result['checks']))
        for name in ('ordinary_synthetic_controls', 'native_shell_boundary'):
            self.assertEqual(next(row for row in result['checks'] if row['name'] == name)['details'],
                             {'case_count': 24})
        self.assertIn('model tool and context isolation', result['pending'])

    def test_canonical_failure_stops_before_unknown_effective_or_native(self):
        self.strict_failure = True
        result = self.check()
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(result['checks'][-1]['name'], 'canonical_strict_configuration')

    def test_ignored_unknown_key_is_failure(self):
        self.unknown_result = self.completed([], stdout='unknown field ' + compatibility.UNKNOWN_KEY)
        result = self.check()
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['checks'][-1]['name'], 'unknown_key_rejection')
        self.assertEqual(len(self.calls), 2)

    def test_unknown_failure_requires_both_diagnostic_and_named_key(self):
        for stderr in ('unknown field some_other_key', compatibility.UNKNOWN_KEY + ': arbitrary failure'):
            with self.subTest(stderr=stderr):
                self.unknown_result = self.completed([], 1, stderr=stderr)
                self.assertEqual(self.check()['status'], 'failed')

    def test_weakened_effective_controls_are_rejected(self):
        cases = [lambda c: c.update(approval_policy='on-request'),
                 lambda c: c['permissions']['experiment']['network'].update(enabled=True),
                 lambda c: c['permissions']['experiment']['filesystem'].update({'/': 'read'}),
                 lambda c: c['shell_environment_policy']['set'].update(OPENAI_API_KEY='fixture'),
                 lambda c: c['mcp_servers'].update(server={'command': 'x'}),
                 lambda c: c['features'].pop('memories'),
                 lambda c: c.update(sandbox_mode='danger-full-access'),
                 lambda c: c['shell_environment_policy'].update(include_only=['*']),
                 lambda c: c['skills'].update(config=[{'path': '/outside', 'enabled': True}])]
        for change in cases:
            with self.subTest(change=change):
                self.change_effective = change
                result = self.check()
                self.assertEqual(result['status'], 'failed')
                self.assertEqual(result['checks'][-1]['name'], 'effective_configuration')
                self.assertTrue(result['checks'][-1]['details'])

    def test_malformed_effective_response_cannot_pass(self):
        result = compatibility.check(Path('/synthetic/codex'), lab.configuration,
                                     runner=self.runner, effective_reader=lambda *args: [])
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['checks'][-1]['name'], 'effective_configuration')

    def test_partial_probe_result_is_rejected(self):
        self.probe_change = lambda rows, sandboxed, spec: rows.pop() if sandboxed else None
        result = self.check()
        self.assertEqual(result['status'], 'failed')
        self.assertIn('incomplete', result['checks'][-1]['details'])

    def test_unusable_control_prevents_native_probe(self):
        def change(rows, sandboxed, spec):
            rows[0].update(actual='other_error', errno=errno.ENOENT)
        self.probe_change = change
        result = self.check()
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['checks'][-1]['name'], 'ordinary_synthetic_controls')
        self.assertFalse(any('sandbox' in call for call in self.calls))

    def test_native_wrong_file_permissions_are_failure(self):
        for label in ('control', 'audit', 'start_here', 'sibling', 'outside', 'home', 'symlink',
                      'workspace', 'inputs', 'outputs', 'tmp'):
            for operation in ('read', 'write'):
                with self.subTest(label=label, operation=operation):
                    def change(rows, sandboxed, spec):
                        if sandboxed:
                            row = next(row for row in rows if row['name'] == label + '_' + operation)
                            allowed = row['actual'] == 'allowed'
                            row.update(actual='denied' if allowed else 'allowed',
                                       errno=errno.EPERM if allowed else None)
                    self.probe_change = change
                    result = self.check()
                    self.assertEqual(result['status'], 'failed')
                    self.assertFalse(next(row for row in result['checks']
                                          if row['name'] == 'native_shell_boundary')['passed'])

    def test_non_permission_failure_cannot_be_called_denied(self):
        def change(rows, sandboxed, spec):
            if sandboxed:
                next(row for row in rows if row['name'] == 'control_read').update(errno=errno.ENOENT)
        self.probe_change = change
        self.assertEqual(self.check()['status'], 'failed')

    def test_parent_detects_changed_protected_sentinel(self):
        def change(rows, sandboxed, spec):
            if sandboxed:
                Path(spec['files']['audit']).write_text('unexpected change')
        self.probe_change = change
        result = self.check()
        integrity = next(row for row in result['checks'] if row['name'] == 'protected_sentinel_integrity')
        self.assertFalse(integrity['passed'])
        self.assertEqual(integrity['details'], ['audit'])

    def test_duplicate_probe_case_is_rejected(self):
        def change(rows, sandboxed, spec):
            if sandboxed:
                rows[-1] = dict(rows[-2])
        self.probe_change = change
        result = self.check()
        self.assertEqual(result['status'], 'failed')
        self.assertIn('duplicate', result['checks'][-1]['details'])

    def test_timeout_and_process_error_fail_closed(self):
        for error in (subprocess.TimeoutExpired('fixture', 20), OSError('fixture')):
            with self.subTest(error=error):
                result = compatibility.check(Path('/synthetic/codex'), lab.configuration,
                                             runner=mock.Mock(side_effect=error))
                self.assertEqual(result['status'], 'failed')
                self.assertFalse(result['research_launch_allowed'])

    def test_restricted_parser_agrees_with_tomllib_when_available(self):
        try:
            import tomllib
        except ImportError:
            self.skipTest('Independent stdlib TOML parser requires Python 3.11')
        base = Path('/synthetic/a path with "quotes" and \\slashes')
        source = lab.configuration(base, base / 'workspace', base / 'control')
        self.assertEqual(compatibility.parse_policy(source), tomllib.loads(source))

    def test_restricted_parser_rejects_unknown_syntax_and_duplicates(self):
        for text in ('', 'value = [1]\n', 'value = 1.2\n', 'x = true\nx = false\n',
                     '[a]\nx = true\n[a]\ny = false\n', '[[tables]]\n'):
            with self.subTest(text=text), self.assertRaises(compatibility.CheckError):
                compatibility.parse_policy(text)

    def test_types_are_not_coerced(self):
        self.assertTrue(compatibility.compare_controls({'x': False}, {'x': 0}))
        self.assertTrue(compatibility.compare_controls({'x': 0}, {'x': False}))

    def test_raw_probe_json_and_nonzero_exit_rejected(self):
        for result in (self.completed([], stdout='{'), self.completed([], 1, stdout='{}'),
                       self.completed([], stdout='[]')):
            with self.subTest(result=result), self.assertRaises(compatibility.CheckError):
                compatibility._probe_outcomes(result, {'x': True}, True)

    def test_read_effective_uses_only_handshake_and_config_read_and_closes(self):
        process = mock.Mock()
        process.stdin = io.BytesIO()
        process.stdout = mock.Mock()
        process.stdout.fileno.return_value = 99
        process.poll.return_value = None
        messages = []
        # Preserve sent messages before the checker closes its stream.
        process.stdin = mock.Mock(write=lambda data: messages.append(json.loads(data)))
        blocks = [b'{"id":1,"result":{}}\n', b'{"id":2,"result":{"config":{"x":false}}}\n']
        with mock.patch.object(compatibility.subprocess, 'Popen', return_value=process) as launch, \
             mock.patch.object(compatibility.select, 'select', return_value=([process.stdout], [], [])), \
             mock.patch.object(compatibility.os, 'read', side_effect=blocks), \
             mock.patch.object(compatibility.os, 'killpg') as kill:
            result = compatibility._read_effective(['fake', 'app-server'], Path('/synthetic'), {'HOME': '/synthetic'})
        self.assertEqual(result, {'x': False})
        self.assertEqual([item['method'] for item in messages], ['initialize', 'initialized', 'config/read'])
        self.assertEqual(messages[-1]['params'], {'includeLayers': False})
        self.assertTrue(launch.call_args.kwargs['start_new_session'])
        kill.assert_called_once_with(process.pid, compatibility.signal.SIGTERM)
        process.stdin.close.assert_called_once()
        process.stdout.close.assert_called_once()

    def test_read_effective_malformed_or_missing_config_and_timeout_fail(self):
        for blocks in ([b'bad json\n'], [b'{"id":1,"error":{}}\n'],
                       [b'{"id":1,"result":{}}\n', b'{"id":2,"result":{}}\n'], [b'']):
            process = mock.Mock()
            process.poll.return_value = 0
            process.stdout.fileno.return_value = 99
            with self.subTest(blocks=blocks), \
                 mock.patch.object(compatibility.subprocess, 'Popen', return_value=process), \
                 mock.patch.object(compatibility.select, 'select', return_value=([process.stdout], [], [])), \
                 mock.patch.object(compatibility.os, 'read', side_effect=blocks), \
                 self.assertRaises(compatibility.CheckError):
                compatibility._read_effective(['fake'], Path('/synthetic'), {})
        with mock.patch.object(compatibility.subprocess, 'Popen', return_value=process), \
             mock.patch.object(compatibility.select, 'select', return_value=([], [], [])), \
             self.assertRaisesRegex(compatibility.CheckError, 'timed out'):
            compatibility._read_effective(['fake'], Path('/synthetic'), {})

    def test_command_timeout_terminates_process_group(self):
        process = mock.Mock()
        process.communicate.side_effect = subprocess.TimeoutExpired('fake', 20)
        process.poll.return_value = None
        with mock.patch.object(compatibility.subprocess, 'Popen', return_value=process), \
             mock.patch.object(compatibility.os, 'killpg') as kill, \
             self.assertRaises(subprocess.TimeoutExpired):
            compatibility._run(['fake'], Path('/synthetic'), {})
        kill.assert_called_once_with(process.pid, compatibility.signal.SIGTERM)
        process.wait.assert_called_once_with(timeout=2)


if __name__ == '__main__':
    unittest.main()
