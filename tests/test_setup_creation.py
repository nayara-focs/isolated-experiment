"""Offline setup transactions. All profiles, credentials and CLI files are synthetic."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import tomllib
import unittest
from unittest import mock


SOURCE = Path(__file__).resolve().parents[1] / 'scripts' / 'lab.py'
spec = importlib.util.spec_from_file_location('lab_setup_under_test', SOURCE)
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)


class SetupCreationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='isolated-setup-test-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / 'chosen parent'
        self.normal = self.base / 'synthetic normal profile'
        self.normal.mkdir()
        self.secret = 'SYNTHETIC_TOKEN_NEVER_REAL_8fa87'
        (self.normal / 'auth.json').write_text(json.dumps({
            'auth_mode': 'chatgpt', 'tokens': {'fixture': self.secret}}))
        (self.normal / 'config.toml').write_bytes(b'synthetic = true\n')
        (self.normal / 'history.jsonl').write_bytes(b'PRIVATE_HISTORY_SENTINEL\n')
        (self.normal / 'memory.md').write_bytes(b'PRIVATE_MEMORY_SENTINEL\n')
        self.cli = self.base / 'inert codex'
        self.cli.write_bytes(b'\xcf\xfa\xed\xfeNever execute this synthetic fixture.\n')
        self.cli.chmod(0o700)
        self.task = self.base / 'approved brief.md'
        self.task.write_bytes('# Synthetic brief\r\nAnalyse the symbol α.\r\n'.encode())
        self.support = self.base / 'selected evidence.bin'
        self.support.write_bytes(b'\x00\xff\r\nOnly selected evidence.\n')
        (self.base / 'unapproved neighbour.txt').write_bytes(b'DO_NOT_IMPORT_SENTINEL')
        self.identity = {'cli': str(self.cli), 'cli_version': '0.172.0',
                         'cli_sha256': hashlib.sha256(self.cli.read_bytes()).hexdigest()}
        self.profile_before = self.snapshot(self.normal)
        self.source_before = {self.task: self.task.read_bytes(),
                              self.support: self.support.read_bytes()}
        for owner, name in [(lab.os, 'execve'), (lab.subprocess, 'run'),
                            (lab.subprocess, 'Popen')]:
            patcher = mock.patch.object(owner, name, side_effect=AssertionError(
                'No real process, model request or API call is permitted in this test'))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(mock.patch.object(lab, 'NORMAL', self.normal))
        self.stack.enter_context(mock.patch.object(lab, 'supported_platform', return_value=True))
        self.compatibility = self.stack.enter_context(mock.patch.object(
            lab, 'inspect_compatibility', side_effect=self.fake_compatibility))

    @staticmethod
    def snapshot(directory):
        return {str(path.relative_to(directory)): (path.read_bytes(),
                stat.S_IMODE(path.stat().st_mode)) for path in directory.rglob('*')
                if path.is_file()}

    def fake_compatibility(self, cli, web_enabled=False):
        self.assertEqual(cli, self.cli)
        return {'status': 'passed', 'installation': self.identity.copy(),
                'web_enabled': web_enabled, 'checks': [], 'research_launch_allowed': False}

    def create(self, run='demo', inputs=None, web_enabled=False):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            lab.create(self.root, run, self.cli, task=self.task,
                       inputs=inputs, web_enabled=web_enabled)
        return json.loads(output.getvalue())

    def assert_profile_preserved(self):
        self.assertEqual(self.snapshot(self.normal), self.profile_before)
        for source, content in self.source_before.items():
            self.assertEqual(source.read_bytes(), content)

    @contextlib.contextmanager
    def forbid_installation_and_auth(self):
        original_open = Path.open

        def guarded_open(path, *args, **kwargs):
            if path == self.normal / 'auth.json':
                raise AssertionError('Invalid setup input must fail before authentication is read')
            return original_open(path, *args, **kwargs)

        with mock.patch.object(lab, 'discover_cli', side_effect=AssertionError(
                'Invalid setup input must fail before CLI discovery')), \
             mock.patch.object(Path, 'open', new=guarded_open):
            yield

    def test_create_copies_exact_approved_bytes_and_records_verifiable_metadata(self):
        result = self.create(inputs=[self.support])
        experiment = self.root / 'demo'
        workspace = experiment / 'workspace'
        state = experiment / 'control'
        for relative in ['workspace/inputs', 'workspace/outputs', 'workspace/tmp',
                         'control/sqlite', 'audit']:
            self.assertTrue((experiment / relative).is_dir(), relative)
            self.assertEqual(stat.S_IMODE((experiment / relative).stat().st_mode), 0o700)
        for relative in ['control/config.toml', 'control/auth.json', 'audit/setup.json',
                         'audit/validation.md', 'START_HERE.md']:
            self.assertTrue((experiment / relative).is_file(), relative)
        self.assertEqual(set(path.name for path in (workspace / 'inputs').iterdir()),
                         {'task.md', self.support.name})
        self.assertEqual((workspace / 'inputs/task.md').read_bytes(), self.task.read_bytes())
        self.assertEqual((workspace / 'inputs' / self.support.name).read_bytes(), self.support.read_bytes())
        self.assertEqual(list((workspace / 'outputs').iterdir()), [])
        self.assertEqual(list((workspace / 'tmp').iterdir()), [])
        manifest = json.loads((experiment / 'audit/setup.json').read_text())
        self.assertEqual(len(manifest['inputs']), 2)
        for record, source, destination, role in zip(manifest['inputs'],
                [self.task, self.support], ['workspace/inputs/task.md',
                 'workspace/inputs/' + self.support.name], ['task', 'supporting']):
            self.assertEqual(record['source'], str(source))
            self.assertEqual(record['destination'], destination)
            self.assertEqual(record['role'], role)
            self.assertEqual(record['size_bytes'], len(source.read_bytes()))
            self.assertEqual(record['sha256'], hashlib.sha256(source.read_bytes()).hexdigest())
            self.assertNotIn('content', record)
        self.assertEqual(manifest['config_sha256'], hashlib.sha256(
            (state / 'config.toml').read_bytes()).hexdigest())
        self.assertEqual(manifest['compatibility']['status'], 'passed')
        self.assertEqual(manifest['preparation_status'], 'prepared_not_validated')
        self.assertEqual(result['status'], 'prepared_not_validated')
        self.assertFalse(manifest['research_launch_allowed'])
        self.assertFalse(result['research_launch_allowed'])
        validation = (experiment / 'audit/validation.md').read_text()
        self.assertIn('Actual subscription authentication | not run', validation)
        self.assertIn('Full setup tool and context isolation | not run', validation)
        self.assertIn('Model settings and usage monitoring | not run', validation)
        self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((state / 'auth.json').stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((state / 'config.toml').stat().st_mode), 0o600)
        config = (state / 'config.toml').read_text()
        self.assertIn(str(workspace / 'tmp'), config)
        self.assertNotIn('staging', config)
        self.assert_profile_preserved()

    def test_auth_is_not_copied_into_inputs_audit_or_operator_docs(self):
        self.create(inputs=[self.support])
        experiment = self.root / 'demo'
        for path in experiment.rglob('*'):
            if not path.is_file() or path == experiment / 'control/auth.json':
                continue
            with self.subTest(path=path.relative_to(experiment)):
                content = path.read_bytes()
                self.assertNotIn(self.secret.encode(), content)
                self.assertNotIn(b'PRIVATE_HISTORY_SENTINEL', content)
                self.assertNotIn(b'PRIVATE_MEMORY_SENTINEL', content)
                self.assertNotIn(b'DO_NOT_IMPORT_SENTINEL', content)
        self.assert_profile_preserved()

    def test_each_explicit_web_choice_binds_config_and_compatibility(self):
        for enabled, expected in [(False, 'disabled'), (True, 'live')]:
            run = 'web_yes' if enabled else 'web_no'
            self.create(run=run, web_enabled=enabled)
            experiment = self.root / run
            config = tomllib.loads((experiment / 'control/config.toml').read_text())
            manifest = json.loads((experiment / 'audit/setup.json').read_text())
            self.assertEqual(config['web_search'], expected)
            self.assertFalse(config['permissions']['experiment']['network']['enabled'])
            self.assertEqual(config['forced_login_method'], 'chatgpt')
            self.assertIs(manifest['web_enabled'], enabled)
            self.assertIs(manifest['compatibility']['web_enabled'], enabled)
            self.compatibility.assert_called_with(self.cli, web_enabled=enabled)
        self.assert_profile_preserved()

    def test_task_and_boolean_web_choice_are_required_before_installation_or_auth(self):
        cases = [{'task': None, 'web_enabled': False}, {'task': self.task, 'web_enabled': None},
                 {'task': self.task, 'web_enabled': 'yes'}, {'task': self.task, 'web_enabled': 1}]
        for values in cases:
            with self.subTest(values=values), self.forbid_installation_and_auth():
                with self.assertRaises(ValueError):
                    lab.create(self.root, 'demo', self.cli, **values)
        self.assertFalse(self.root.exists())

    def test_missing_or_invalid_task_and_support_are_rejected_before_auth(self):
        invalid_tasks = [self.base / 'missing.md']
        for name, content in [('empty.md', b' \n\t'), ('binary.md', b'\xff\xfe'),
                              ('brief.txt', b'Not a Markdown filename.')]:
            task = self.base / name
            task.write_bytes(content)
            invalid_tasks.append(task)
        for task in invalid_tasks:
            with self.subTest(task=task.name), self.forbid_installation_and_auth():
                with self.assertRaises((OSError, ValueError)):
                    lab.create(self.root, 'demo', self.cli, task=task, web_enabled=False)
        with self.forbid_installation_and_auth(), self.assertRaises((OSError, ValueError)):
            self.create(inputs=[self.base / 'missing.bin'])
        self.assertFalse(self.root.exists())

    def test_directories_and_symlink_sources_are_rejected(self):
        directory = self.base / 'input directory'
        directory.mkdir()
        file_link = self.base / 'linked.md'
        file_link.symlink_to(self.task)
        directory_link = self.base / 'directory link'
        directory_link.symlink_to(self.base, target_is_directory=True)
        for source in [directory, file_link, directory_link]:
            with self.subTest(source=source), self.forbid_installation_and_auth():
                with self.assertRaises(ValueError):
                    self.create(inputs=[source])
        with self.forbid_installation_and_auth(), self.assertRaises(ValueError):
            lab.create(self.root, 'demo', self.cli, task=file_link, web_enabled=False)
        self.assertFalse(self.root.exists())

    def test_parent_alias_records_canonical_source_and_cannot_bypass_profile_exclusion(self):
        alias = self.base / 'approved parent alias'
        alias.symlink_to(self.base, target_is_directory=True)
        self.create(inputs=[alias / self.support.name])
        manifest = json.loads((self.root / 'demo/audit/setup.json').read_text())
        self.assertEqual(manifest['inputs'][1]['source'], str(self.support))
        profile_alias = self.base / 'profile parent alias'
        profile_alias.symlink_to(self.normal, target_is_directory=True)
        with self.forbid_installation_and_auth(), self.assertRaises(ValueError):
            self.create(run='forbidden', inputs=[profile_alias / 'memory.md'])
        self.assertFalse((self.root / 'forbidden').exists())
        self.assert_profile_preserved()

    def test_credential_names_and_normal_profile_files_cannot_be_approved_inputs(self):
        for name in ['auth.json', 'AUTH.JSON', '.env', '.env.local', '.netrc',
                     'credentials.json', 'credentials', 'id_rsa', 'id_ed25519']:
            source = self.base / name
            source.write_text('Synthetic prohibited credential fixture.')
            with self.subTest(name=name), self.forbid_installation_and_auth():
                with self.assertRaises(ValueError):
                    self.create(inputs=[source])
        for source in [self.normal / 'memory.md', self.normal / 'config.toml']:
            with self.subTest(source=source), self.forbid_installation_and_auth():
                with self.assertRaises(ValueError):
                    self.create(inputs=[source])
        with self.forbid_installation_and_auth(), self.assertRaises(ValueError):
            lab.create(self.root, 'demo', self.cli, task=self.normal / 'memory.md',
                       web_enabled=False)
        self.assertFalse(self.root.exists())

    def test_casefold_and_unicode_normalized_input_names_cannot_collide(self):
        first = self.base / 'first'
        second = self.base / 'second'
        first.mkdir()
        second.mkdir()
        for names in [('evidence.txt', 'EVIDENCE.TXT'), ('caf\u00e9.txt', 'cafe\u0301.txt')]:
            sources = [first / names[0], second / names[1]]
            for source in sources:
                source.write_text('Synthetic evidence.')
            with self.subTest(names=names), self.forbid_installation_and_auth():
                with self.assertRaises(ValueError):
                    self.create(inputs=sources)
        reserved = second / 'TASK.MD'
        reserved.write_text('Must not replace the selected task.')
        with self.forbid_installation_and_auth(), self.assertRaises(ValueError):
            self.create(inputs=[reserved])
        self.assertFalse(self.root.exists())

    def test_existing_experiment_is_preserved_before_installation_or_auth(self):
        experiment = self.root / 'demo'
        experiment.mkdir(parents=True)
        marker = experiment / 'existing.txt'
        marker.write_bytes(b'Preserve this previous experiment.')
        before = self.snapshot(experiment)
        with self.forbid_installation_and_auth(), self.assertRaises((ValueError, SystemExit)):
            self.create(inputs=[self.support])
        self.assertEqual(self.snapshot(experiment), before)
        self.assertEqual(list(self.root.iterdir()), [experiment])

    def test_late_write_failure_removes_staging_and_leaves_no_final_experiment(self):
        original = lab.write_private

        def failed_write(path, content):
            if path.name == 'setup.json':
                raise OSError('Injected audit write failure after private files exist')
            return original(path, content)

        with mock.patch.object(lab, 'write_private', side_effect=failed_write):
            with self.assertRaises(OSError):
                self.create(inputs=[self.support])
        self.assertFalse((self.root / 'demo').exists())
        self.assertTrue(not self.root.exists() or list(self.root.iterdir()) == [])
        self.assert_profile_preserved()

    def test_publish_failure_removes_staging_and_leaves_no_final_experiment(self):
        with mock.patch.object(lab, 'publish_setup', side_effect=OSError('Injected publish failure')):
            with self.assertRaises(OSError):
                self.create(inputs=[self.support])
        self.assertFalse((self.root / 'demo').exists())
        self.assertTrue(not self.root.exists() or list(self.root.iterdir()) == [])
        self.assert_profile_preserved()

    def test_atomic_publication_cannot_overwrite_a_concurrent_empty_destination(self):
        original = lab.publish_setup

        def competing_publish(staging, destination):
            # An ordinary rename can replace an empty directory. Exclusive
            # publication must preserve it even after the earlier exists check.
            destination.mkdir()
            return original(staging, destination)

        with mock.patch.object(lab, 'publish_setup', side_effect=competing_publish):
            with self.assertRaises((OSError, ValueError, SystemExit)):
                self.create(inputs=[self.support])
        experiment = self.root / 'demo'
        self.assertTrue(experiment.is_dir())
        self.assertEqual(list(experiment.iterdir()), [])
        self.assertEqual(list(self.root.iterdir()), [experiment])
        self.assert_profile_preserved()

    def test_invalid_subscription_credentials_never_publish_a_setup(self):
        for auth in [{'auth_mode': 'api', 'OPENAI_API_KEY': 'synthetic-key'},
                     {'auth_mode': 'chatgpt', 'tokens': {}},
                     {'auth_mode': 'chatgpt', 'tokens': {'fixture': self.secret},
                      'OPENAI_API_KEY': 'synthetic-key'}, []]:
            (self.normal / 'auth.json').write_text(json.dumps(auth))
            before = self.snapshot(self.normal)
            with self.subTest(auth=auth), self.assertRaises((ValueError, SystemExit)):
                self.create()
            self.assertFalse((self.root / 'demo').exists())
            self.assertTrue(not self.root.exists() or list(self.root.iterdir()) == [])
            self.assertEqual(self.snapshot(self.normal), before)

    def test_preview_with_explicit_inputs_reads_only_metadata_and_creates_nothing(self):
        output = io.StringIO()
        with contextlib.ExitStack() as stack:
            for name in ['read_text', 'read_bytes', 'open', 'write_text', 'write_bytes', 'mkdir']:
                stack.enter_context(mock.patch.object(Path, name, side_effect=AssertionError(
                    'Preview must not read contents or write files: ' + name)))
            with contextlib.redirect_stdout(output):
                lab.main(['--root', str(self.root), '--codex-bin', str(self.cli),
                          '--task', str(self.task), '--input', str(self.support),
                          '--web', 'yes', 'preview', 'demo'])
        result = json.loads(output.getvalue())
        self.assertTrue(result['preview_only'])
        self.assertEqual(tomllib.loads(result['configuration'])['web_search'], 'live')
        self.assertIn(str(self.task), output.getvalue())
        self.assertIn(str(self.support), output.getvalue())
        self.assertNotIn('Analyse the symbol', output.getvalue())
        self.compatibility.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_main_create_requires_explicit_web_and_task(self):
        for arguments in [[], ['--task', str(self.task)], ['--web', 'no']]:
            with self.subTest(arguments=arguments), self.forbid_installation_and_auth(), \
                 contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    lab.main(['--root', str(self.root), '--codex-bin', str(self.cli)]
                             + arguments + ['create', 'demo'])
            self.assertEqual(error.exception.code, 2)
        self.assertFalse(self.root.exists())

    def test_created_setup_cannot_launch_or_exec_even_with_a_passed_compatibility_check(self):
        self.create()
        before = self.snapshot(self.root / 'demo')
        for action in ['launch', 'exec']:
            with self.subTest(action=action), contextlib.redirect_stderr(io.StringIO()) as error:
                with self.assertRaises(SystemExit) as failure:
                    lab.main(['--root', str(self.root), action, 'demo'])
            self.assertEqual(failure.exception.code, 2)
            self.assertIn('Research launch is disabled', error.getvalue())
        self.assertEqual(self.snapshot(self.root / 'demo'), before)
        self.assert_profile_preserved()

    def test_diagnostics_use_recorded_web_choice_and_isolated_environment(self):
        for enabled in [False, True]:
            run = 'diagnostic_yes' if enabled else 'diagnostic_no'
            self.create(run=run, web_enabled=enabled)
            experiment = self.root / run
            with self.subTest(web_enabled=enabled), \
                 mock.patch.object(lab.os, 'chdir') as chdir, \
                 mock.patch.object(lab.os, 'execve', return_value=None) as execve, \
                 mock.patch.dict(os.environ, {'OPENAI_API_KEY': 'synthetic-unapproved-api-key'}):
                lab.main(['--root', str(self.root), 'startup', run])
            chdir.assert_called_once_with(experiment / 'workspace')
            executable, command, environment = execve.call_args.args
            self.assertEqual(executable, str(self.cli))
            self.assertIn('--print-startup-config', command)
            self.assertEqual(environment['CODEX_HOME'], str(experiment / 'control'))
            self.assertNotIn('OPENAI_API_KEY', environment)
            events = (experiment / 'audit/launcher.jsonl').read_text().splitlines()
            self.assertEqual(json.loads(events[-1])['event'], 'configuration_validated')
        self.assert_profile_preserved()

    def test_diagnostics_reject_a_changed_recorded_web_choice(self):
        self.create(web_enabled=True)
        manifest_path = self.root / 'demo/audit/setup.json'
        manifest = json.loads(manifest_path.read_text())
        manifest['web_enabled'] = False
        manifest_path.write_text(json.dumps(manifest))
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            with self.assertRaises(SystemExit) as error:
                lab.main(['--root', str(self.root), 'startup', 'demo'])
        self.assertEqual(error.exception.code, 2)
        self.assertIn('configuration changed', errors.getvalue())
        self.assert_profile_preserved()


if __name__ == '__main__':
    unittest.main()
