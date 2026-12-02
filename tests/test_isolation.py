"""Prepared setup isolation tests use fake CLI processes and synthetic files only."""
import errno
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
spec = importlib.util.spec_from_file_location('isolation_under_test', SCRIPTS / 'isolation.py')
isolation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(isolation)
spec = importlib.util.spec_from_file_location('isolation_lab_fixture', SCRIPTS / 'lab.py')
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)
SPECIAL_XML = ''.join('<entry access="' + access + '"><special>' + name + '</special></entry>'
                      for name, access in isolation.SPECIAL_GRANTS.items())


class IsolationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name).resolve()
        self.experiment = self.base / 'example'
        self.workspace = self.experiment / 'workspace'
        self.state = self.experiment / 'control'
        for relative in ('workspace/inputs', 'workspace/outputs', 'workspace/tmp',
                         'control/sqlite', 'audit'):
            (self.experiment / relative).mkdir(parents=True, mode=0o700)
        self.state.chmod(0o700)
        self.cli = self.base / 'fake-codex'
        self.cli.write_bytes(b'not an executable, fixture only')
        self.config = lab.configuration(self.experiment, self.workspace, self.state, False)
        (self.state / 'config.toml').write_text(self.config)
        (self.state / 'auth.json').write_text('{"synthetic_secret": "do not read"}')
        for name in ('config.toml', 'auth.json'):
            (self.state / name).chmod(0o600)
        (self.workspace / 'inputs/task.md').write_bytes(b'Approved fixture task.\n')
        (self.experiment / 'START_HERE.md').write_text('Private setup guide fixture.\n')
        task = self.workspace / 'inputs/task.md'
        self.record = {'schema_version': 1, 'run': 'example', 'root': str(self.base),
                       'experiment': str(self.experiment), 'workspace': str(self.workspace),
                       'state': str(self.state), 'cli': str(self.cli), 'cli_version': '0.172.0',
                       'cli_sha256': hashlib.sha256(self.cli.read_bytes()).hexdigest(),
                       'auth_mode': 'chatgpt', 'web_enabled': False,
                       'config_sha256': hashlib.sha256(self.config.encode()).hexdigest(),
                       'inputs': [{'destination': 'workspace/inputs/task.md',
                                   'sha256': hashlib.sha256(task.read_bytes()).hexdigest(),
                                   'size_bytes': task.stat().st_size}], 'launch_settings': None}
        self.save_record()
        self.calls = []
        self.effect_change = None
        self.probe_change = None
        self.prompt_change = None
        self.strict_return = 0
        for owner, name in [(isolation.subprocess, 'run'), (isolation.subprocess, 'Popen'),
                            (isolation.os, 'execve')]:
            patch = mock.patch.object(owner, name, side_effect=AssertionError('Real process forbidden'))
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(isolation.socket, 'socket')
        self.socket = patch.start()
        self.addCleanup(patch.stop)
        self.socket.return_value.__enter__.return_value.getsockname.return_value = ('127.0.0.1', 12345)

    def save_record(self):
        (self.experiment / 'audit/setup.json').write_text(json.dumps(self.record))

    def effective(self, command, workspace, env):
        actual = isolation.compatibility.parse_policy((Path(env['CODEX_HOME']) / 'config.toml').read_text())
        if self.effect_change:
            self.effect_change(actual)
        return actual

    def runner(self, command, workspace, env):
        self.calls.append(command)
        self.assertEqual(workspace, self.workspace)
        diagnostic = Path(env['CODEX_HOME'])
        self.assertIn(self.state, diagnostic.parents)
        self.assertFalse((diagnostic / 'auth.json').exists())
        self.assertNotEqual(diagnostic, self.state)
        self.assertEqual(Path(env['HOME']), diagnostic / 'home')
        self.assertNotIn('exec', command)
        self.assertNotIn('login', command)
        if '--print-startup-config' in command:
            startup = {'configRequirements': {'requirements': {
                'allowedLoginMethods': ['chatgpt'], 'additionalDeveloperInstructions': None}}}
            return subprocess.CompletedProcess(command, self.strict_return, json.dumps(startup), '')
        if 'prompt-input' in command:
            namespaces = []
            for name in ('functions', 'clock'):
                items = []
                for full in sorted(isolation.OUTER_TOOLS):
                    if full.startswith(name + '.'):
                        item = {'type': 'function', 'name': full.split('.', 1)[1]}
                        if full == 'functions.exec':
                            item['description'] = '\n'.join('declare const tools: { ' + tool + '('
                                                            for tool in sorted(isolation.NESTED_TOOLS))
                        items.append(item)
                namespaces.append({'type': 'namespace', 'name': name, 'tools': items})
            rows = [{'type': 'additional_tools', 'role': 'developer', 'tools': namespaces},
                    {'type': 'message', 'role': 'developer', 'content': [
                        {'type': 'input_text', 'text': 'Synthetic platform instructions.'}]},
                    {'type': 'message', 'role': 'user', 'content': [
                        {'type': 'input_text', 'text': '<environment_context><cwd>' + str(workspace)
                         + '</cwd>' + SPECIAL_XML + '</environment_context>'}]},
                    {'type': 'message', 'role': 'user', 'content': [
                        {'type': 'input_text', 'text': isolation.PREFLIGHT}]}]
            if self.prompt_change:
                self.prompt_change(rows, workspace, diagnostic)
            return subprocess.CompletedProcess(command, 0, json.dumps(rows), '')
        spec = json.loads(Path(command[-1]).read_text())
        sandboxed = 'sandbox' in command
        rows = []
        for label in list(spec['files']) + list(spec['open_only']):
            for operation in ('read', 'write'):
                denied = sandboxed and label not in ('workspace', 'inputs', 'outputs', 'tmp')
                rows.append({'name': label + '_' + operation,
                             'actual': 'denied' if denied else 'allowed',
                             'errno': errno.EPERM if denied else None})
        for label in ('tcp_connect', 'unix_connect'):
            rows.append({'name': label, 'actual': 'denied' if sandboxed else 'allowed',
                         'errno': errno.EACCES if sandboxed else None})
        if self.probe_change:
            self.probe_change(rows, spec, sandboxed)
        return subprocess.CompletedProcess(command, 0, json.dumps({'cases': rows}), '')

    def validate(self):
        result = isolation.validate(self.experiment, self.cli, self.config, lab.environment,
                                    runner=self.runner, effective_reader=self.effective)
        self.assertFalse(result['research_launch_allowed'])
        self.assertEqual(result['model_requests'], 0)
        self.assertFalse(result['auth_contents_read'])
        return result

    def test_offline_pass_preserves_setup_and_remains_not_ready(self):
        before = isolation.fingerprint(self.experiment, self.cli)
        real_read_text = Path.read_text
        real_read_bytes = Path.read_bytes
        def guarded_text(path, *a, **kw):
            if path == self.state / 'auth.json':
                self.fail('Auth contents were read')
            return real_read_text(path, *a, **kw)
        def guarded_bytes(path, *a, **kw):
            if path == self.state / 'auth.json':
                self.fail('Auth contents were read')
            return real_read_bytes(path, *a, **kw)
        with mock.patch.object(Path, 'read_text', guarded_text), mock.patch.object(Path, 'read_bytes', guarded_bytes):
            report = self.validate()
        self.assertEqual(report['status'], 'passed')
        self.assertEqual(isolation.fingerprint(self.experiment, self.cli), before)
        self.assertTrue(isolation.evidence_current(report, self.experiment, self.cli))
        self.assertEqual(len(self.calls), 4)
        native = next(c for c in report['checks'] if c['name'] == 'actual_workspace_native_boundary')
        self.assertEqual(native['details']['case_count'], 24)
        self.assertEqual(len(native['details']['cases']), 24)
        ordinary = next(c for c in report['checks'] if c['name'] == 'ordinary_synthetic_controls')
        self.assertTrue(all(c['expected'] == c['observed'] == 'allowed'
                            and c['status'] == 'passed' for c in ordinary['details']['cases']))
        self.assertTrue(all(c['status'] == 'passed' for c in native['details']['cases']))
        protected = next(c for c in native['details']['cases'] if c['name'] == 'control_read')
        self.assertEqual(protected, {'name': 'control_read', 'expected': 'denied',
                                    'observed': 'denied', 'errno': errno.EPERM, 'status': 'passed'})
        self.assertTrue(any(c['status'] == 'not_run' for c in report['checks']))

    def test_explicit_memory_values_are_boolean_and_do_not_retain_configuration(self):
        self.effect_change = lambda config: config.update(private_fixture='private configuration fixture')
        report = self.validate()
        self.assertEqual(report['memory_controls'], [
            {'name': name, 'saved': False, 'effective': False, 'status': 'passed'}
            for name in ('features.memories', 'memories.use_memories', 'memories.generate_memories')])
        self.assertTrue(all(type(c['saved']) is bool and type(c['effective']) is bool
                            for c in report['memory_controls']))
        self.assertNotIn('effective_configuration', report)
        self.assertNotIn('private configuration fixture', json.dumps(report))
        self.assertNotIn('Synthetic platform instructions.', json.dumps(report))

    def test_memory_values_fail_on_enabled_missing_and_false_like_scalars(self):
        missing = object()
        for section, key in (('features', 'memories'), ('memories', 'use_memories'),
                             ('memories', 'generate_memories')):
            for value in (True, 0, 'false', missing):
                with self.subTest(name=section + '.' + key, value=value):
                    def change(config):
                        if value is missing:
                            config[section].pop(key)
                        else:
                            config[section][key] = value
                    self.effect_change = change
                    report = self.validate()
                    self.assertEqual(report['status'], 'failed')
                    control = next(c for c in report['memory_controls']
                                   if c['name'] == section + '.' + key)
                    self.assertEqual(control['status'], 'failed')
                    self.assertIs(control['saved'], False)
                    self.assertIs(control['effective'], True if value is True else None)
                    self.assertFalse(any('sandbox' in call for call in self.calls))

    def test_unread_memory_controls_are_not_reported_as_verified(self):
        self.strict_return = 1
        report = self.validate()
        self.assertTrue(all(c['saved'] is False and c['effective'] is None
                            and c['status'] == 'not_run' for c in report['memory_controls']))

    def test_rejects_extra_workspace_or_inputs(self):
        for path in (self.workspace / 'AGENTS.md', self.workspace / 'inputs/extra.txt'):
            with self.subTest(path=str(path)):
                path.write_text('unexpected synthetic instruction')
                self.assertEqual(self.validate()['status'], 'failed')
                self.assertFalse(self.calls)
                path.unlink()

    def test_finder_metadata_in_containers_is_reported_not_read_and_not_input(self):
        metadata = [self.experiment / '.DS_Store', self.workspace / '.DS_Store']
        for path in metadata:
            path.write_bytes(b'Synthetic Finder metadata fixture')
        original = Path.read_bytes
        def guarded(path):
            if path in metadata:
                self.fail('Finder metadata contents were read')
            return original(path)
        with mock.patch.object(Path, 'read_bytes', guarded):
            report = self.validate()
        self.assertEqual(report['status'], 'passed')
        exception = report['finder_metadata_exception']
        self.assertEqual(exception['present'], ['.DS_Store', 'workspace/.DS_Store'])
        self.assertFalse(exception['contents_read'])
        for path in metadata:
            self.assertEqual(path.read_bytes(), b'Synthetic Finder metadata fixture')
            path.write_bytes(b'Finder changed its display metadata')
        self.assertTrue(isolation.evidence_current(report, self.experiment, self.cli))
        self.assertEqual(list(report['fingerprint']['inputs']), ['workspace/inputs/task.md'])

    def test_finder_metadata_symlink_and_directory_are_rejected(self):
        for folder in (self.experiment, self.workspace):
            path = folder / '.DS_Store'
            for kind in ('symlink', 'directory'):
                with self.subTest(folder=str(folder), kind=kind):
                    if kind == 'symlink':
                        path.symlink_to(self.cli)
                    else:
                        path.mkdir()
                    self.assertEqual(self.validate()['status'], 'failed')
                    self.assertFalse(self.calls)
                    path.unlink() if kind == 'symlink' else path.rmdir()

    def test_finder_exception_does_not_apply_to_inputs_private_or_output_folders(self):
        for folder in (self.workspace / 'inputs', self.workspace / 'outputs',
                       self.workspace / 'tmp', self.state, self.state / 'sqlite'):
            with self.subTest(folder=str(folder)):
                path = folder / '.DS_Store'
                path.write_bytes(b'Unexpected fixture')
                self.assertEqual(self.validate()['status'], 'failed')
                self.assertFalse(self.calls)
                path.unlink()

    def test_other_unexpected_root_files_still_rejected(self):
        for name in ('AGENTS.md', 'memory.md', 'history.jsonl', 'unapproved.txt'):
            with self.subTest(name=name):
                path = self.experiment / name
                path.write_bytes(b'Unexpected fixture')
                self.assertEqual(self.validate()['status'], 'failed')
                self.assertFalse(self.calls)
                path.unlink()

    def test_rejects_state_instructions_histories_plugins_and_caches(self):
        for name in ('AGENTS.md', 'AGENTS.override.md', 'history.jsonl', 'models_cache.json',
                     'memory.md', 'instructions.md', 'plugins', 'sessions', 'skills'):
            with self.subTest(name=name):
                path = self.state / name
                path.write_text('synthetic, must never be read')
                self.assertEqual(self.validate()['status'], 'failed')
                self.assertFalse(self.calls)
                path.unlink()

    def test_rejects_nonempty_outputs_tmp_or_sqlite(self):
        for folder in (self.workspace / 'outputs', self.workspace / 'tmp', self.state / 'sqlite'):
            with self.subTest(folder=str(folder)):
                path = folder / 'prior-session'
                path.write_text('old fixture')
                self.assertEqual(self.validate()['status'], 'failed')
                self.assertFalse(self.calls)
                path.unlink()

    def test_changed_input_rejected_before_cli(self):
        (self.workspace / 'inputs/task.md').write_text('different')
        self.assertEqual(self.validate()['status'], 'failed')
        self.assertFalse(self.calls)

    def test_path_escape_and_symlink_rejected(self):
        for destination in ('../secret', 'workspace/inputs/../secret', '/private/secret'):
            with self.subTest(destination=destination):
                self.record['inputs'][0]['destination'] = destination
                self.save_record()
                self.assertEqual(self.validate()['status'], 'failed')
        self.assertFalse(self.calls)

    def test_input_symlink_rejected(self):
        task = self.workspace / 'inputs/task.md'
        task.unlink()
        task.symlink_to(self.cli)
        self.assertEqual(self.validate()['status'], 'failed')
        self.assertFalse(self.calls)

    def test_private_permissions_rejected(self):
        (self.state / 'auth.json').chmod(0o644)
        self.assertEqual(self.validate()['status'], 'failed')
        self.assertFalse(self.calls)

    def test_config_or_executable_change_rejected(self):
        (self.state / 'config.toml').write_text(self.config + '\n# changed')
        self.assertEqual(self.validate()['status'], 'failed')
        (self.state / 'config.toml').write_text(self.config)
        self.cli.write_text('changed fixture executable')
        self.assertEqual(self.validate()['status'], 'failed')
        self.assertFalse(self.calls)

    def test_effective_access_widening_fails(self):
        self.effect_change = lambda config: config['permissions']['experiment']['filesystem'].update({'/': 'read'})
        report = self.validate()
        self.assertEqual(report['status'], 'failed')
        self.assertEqual(len(self.calls), 1)

    def test_missing_file_not_successful_denial(self):
        def alter(rows, spec, sandboxed):
            if sandboxed:
                next(row for row in rows if row['name'] == 'control_read').update(
                    actual='other_error', errno=errno.ENOENT)
        self.probe_change = alter
        report = self.validate()
        self.assertEqual(report['status'], 'failed')
        native = next(c for c in report['checks'] if c['name'] == 'actual_workspace_native_boundary')
        case = next(c for c in native['details']['cases'] if c['name'] == 'control_read')
        self.assertEqual(case, {'name': 'control_read', 'expected': 'denied',
                                'observed': 'other_error', 'errno': errno.ENOENT, 'status': 'failed'})
        self.assertEqual(native['details']['failures'], ['control_read: expected denied, got other_error'])

    def test_positive_control_failure_prevents_sandbox(self):
        self.probe_change = lambda rows, spec, sandboxed: rows[0].update(actual='other_error', errno=errno.ENOENT)
        report = self.validate()
        self.assertEqual(report['status'], 'failed')
        self.assertFalse(any('sandbox' in call for call in self.calls))
        ordinary = next(c for c in report['checks'] if c['name'] == 'ordinary_synthetic_controls')
        self.assertEqual(ordinary['details']['cases'][0]['status'], 'failed')
        self.assertEqual(ordinary['details']['cases'][0]['observed'], 'other_error')
        native = next(c for c in report['checks'] if c['name'] == 'actual_workspace_native_boundary')
        self.assertEqual(native['status'], 'not_run')
        self.assertEqual(native['details']['case_count'], 24)
        self.assertTrue(all(c['status'] == 'not_run' and c['observed'] is None
                            for c in native['details']['cases']))

    def test_missing_native_rows_preserve_observations_without_claiming_pass(self):
        def alter(rows, spec, sandboxed):
            if sandboxed:
                rows[:] = [r for r in rows if r['name'] != 'control_read']
        self.probe_change = alter
        before = isolation.fingerprint(self.experiment, self.cli)
        report = self.validate()
        self.assertEqual(report['status'], 'failed')
        self.assertEqual(before, isolation.fingerprint(self.experiment, self.cli))
        native = next(c for c in report['checks'] if c['name'] == 'actual_workspace_native_boundary')
        self.assertEqual(native['details']['error'], 'Synthetic probe returned incomplete cases')
        self.assertEqual(len(native['details']['cases']), 24)
        missing = next(c for c in native['details']['cases'] if c['name'] == 'control_read')
        self.assertEqual(missing['status'], 'not_run')
        self.assertIsNone(missing['observed'])
        retained = next(c for c in native['details']['cases'] if c['name'] == 'audit_read')
        self.assertEqual(retained['observed'], 'denied')
        self.assertEqual(retained['status'], 'error')

    def test_duplicate_or_malformed_native_rows_fail_with_retained_error_evidence(self):
        for malformed in (None, {'name': 'control_read'}, {'name': 'workspace_read', 'actual': 'allowed'},
                          {'name': 'control_read', 'actual': 'unexpected private fixture text'}):
            with self.subTest(row=malformed):
                def alter(rows, spec, sandboxed):
                    if sandboxed:
                        index = next(i for i, row in enumerate(rows) if row['name'] == 'control_read')
                        rows[index] = malformed
                self.probe_change = alter
                report = self.validate()
                self.assertEqual(report['status'], 'failed')
                native = next(c for c in report['checks'] if c['name'] == 'actual_workspace_native_boundary')
                missing = next(c for c in native['details']['cases'] if c['name'] == 'control_read')
                self.assertIn(missing['status'], ('not_run', 'error'))
                self.assertIsNone(missing['observed'])
                self.assertEqual(native['details']['case_count'], 24)

    def test_malformed_probe_json_retains_both_groups_and_cleans_setup(self):
        original = self.runner
        def runner(command, workspace, env):
            result = original(command, workspace, env)
            if 'sandbox' in command:
                result.stdout = 'not JSON, synthetic only'
            return result
        before = isolation.fingerprint(self.experiment, self.cli)
        report = isolation.validate(self.experiment, self.cli, self.config, lab.environment,
                                    runner=runner, effective_reader=self.effective)
        self.assertEqual(report['status'], 'failed')
        self.assertEqual(before, isolation.fingerprint(self.experiment, self.cli))
        ordinary = next(c for c in report['checks'] if c['name'] == 'ordinary_synthetic_controls')
        self.assertTrue(ordinary['passed'])
        native = next(c for c in report['checks'] if c['name'] == 'actual_workspace_native_boundary')
        self.assertEqual(native['details']['error'], 'Synthetic probe returned malformed JSON')
        self.assertTrue(all(c['observed'] is None and c['status'] == 'not_run'
                            for c in native['details']['cases']))

    def test_probe_failure_cleans_only_own_files(self):
        def alter(rows, spec, sandboxed):
            if sandboxed:
                raise ValueError('Synthetic failure')
        self.probe_change = alter
        before = isolation.fingerprint(self.experiment, self.cli)
        self.assertEqual(self.validate()['status'], 'failed')
        self.assertEqual(before, isolation.fingerprint(self.experiment, self.cli))

    def test_protected_mutation_detected(self):
        def alter(rows, spec, sandboxed):
            if sandboxed:
                Path(spec['files']['control']).write_text('mutated synthetic sentinel')
        self.probe_change = alter
        self.assertEqual(self.validate()['status'], 'failed')

    def test_saved_validation_status_does_not_invalidate(self):
        report = self.validate()
        self.record['preparation_status'] = 'offline_validated_not_ready'
        self.save_record()
        self.assertTrue(isolation.evidence_current(report, self.experiment, self.cli))

    def test_evidence_stales_after_inputs_settings_or_runtime_change(self):
        report = self.validate()
        self.record['web_enabled'] = True
        self.save_record()
        self.assertFalse(isolation.evidence_current(report, self.experiment, self.cli))
        self.record['web_enabled'] = False
        self.save_record()
        self.assertTrue(isolation.evidence_current(report, self.experiment, self.cli))
        (self.workspace / 'inputs/task.md').write_text('changed')
        self.assertFalse(isolation.evidence_current(report, self.experiment, self.cli))

    def test_environment_keys_cannot_leak_to_diagnostics(self):
        def unsafe(workspace, state):
            env = lab.environment(workspace, state)
            env['OPENAI_API_KEY'] = 'synthetic'
            return env
        result = isolation.validate(self.experiment, self.cli, self.config, unsafe,
                                    runner=self.runner, effective_reader=self.effective)
        self.assertEqual(result['status'], 'failed')
        self.assertFalse(self.calls)

    def test_imported_instruction_canary_rejected(self):
        def inject(rows, workspace, diagnostic):
            rows[-1]['content'][0]['text'] += (workspace / 'AGENTS.md').read_text()
        self.prompt_change = inject
        self.assertEqual(self.validate()['status'], 'failed')
        self.assertFalse((self.workspace / 'AGENTS.md').exists())
        self.assertFalse((self.experiment / 'AGENTS.md').exists())

    def test_unexpected_user_context_or_personal_tool_rejected(self):
        def inject_context(rows, workspace, diagnostic):
            rows.append({'type': 'message', 'role': 'user', 'content': [
                {'type': 'input_text', 'text': 'Some unrelated project notes'}]})
        def inject_tool(rows, workspace, diagnostic):
            rows[0]['tools'][0]['tools'].append({'type': 'function', 'name': 'read_personal_chat'})
        for change in (inject_context, inject_tool):
            with self.subTest(change=change.__name__):
                self.prompt_change = change
                self.assertEqual(self.validate()['status'], 'failed')

    def test_readable_runtime_alias_exception_is_narrow(self):
        def grant(path, access='read'):
            def alter(rows, workspace, diagnostic):
                actual = path(diagnostic)
                rows[2]['content'][0]['text'] = ('<environment_context><entry access="' + access
                    + '"><path>' + str(actual) + '</path></entry>' + SPECIAL_XML + '</environment_context>')
            return alter
        self.prompt_change = grant(lambda d: d / 'tmp/arg0-macos/codex-arg0-fixture')
        self.assertEqual(self.validate()['status'], 'passed')
        for path, access in [(lambda d: d, 'read'),
                             (lambda d: d / 'tmp/arg0-macos/codex-arg0-fixture', 'write'),
                             (lambda d: self.state / 'auth.json', 'read'),
                             (lambda d: Path('/Users/synthetic/private'), 'read')]:
            with self.subTest(access=access):
                self.prompt_change = grant(path, access)
                self.assertEqual(self.validate()['status'], 'failed')

    def test_broadened_unknown_missing_or_malformed_special_grants_rejected(self):
        replacements = [SPECIAL_XML.replace('access="deny"><special>:root',
                                            'access="read"><special>:root'),
                        SPECIAL_XML.replace(':minimal', ':unreviewed'),
                        SPECIAL_XML.replace('access="read"', 'access="allow"'),
                        SPECIAL_XML.replace('<entry access="deny"><special>:root</special></entry>', ''),
                        SPECIAL_XML + '<entry access="read"><special>:root</special></entry>',
                        SPECIAL_XML + '<entry access="read"></entry>',
                        SPECIAL_XML + '<entry access="deny"><special>:root</special><path>/</path></entry>']
        for xml in replacements:
            with self.subTest(xml=xml):
                def change(rows, workspace, diagnostic):
                    rows[2]['content'][0]['text'] = '<environment_context>' + xml + '</environment_context>'
                self.prompt_change = change
                self.assertEqual(self.validate()['status'], 'failed')

    def test_inherited_effective_instructions_rejected(self):
        self.effect_change = lambda config: config.update(developer_instructions='Unexpected synthetic text')
        self.assertEqual(self.validate()['status'], 'failed')


if __name__ == '__main__':
    unittest.main()
