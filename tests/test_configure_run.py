"""Configuration saves explicit choices but cannot launch or consume model usage."""
import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
spec = importlib.util.spec_from_file_location('configure_run_under_test', SCRIPTS / 'configure_run.py')
configuration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(configuration)
spec = importlib.util.spec_from_file_location('configuration_lab_fixture', SCRIPTS / 'lab.py')
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)


class RunConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='configure-run-test-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.experiment = self.root / 'demo'
        self.workspace = self.experiment / 'workspace'
        self.state = self.experiment / 'control'
        self.audit = self.experiment / 'audit'
        for relative in ('workspace/inputs', 'workspace/outputs', 'workspace/tmp',
                         'control/sqlite', 'audit'):
            (self.experiment / relative).mkdir(parents=True, mode=0o700)
        self.config = lab.configuration(self.experiment, self.workspace, self.state, False)
        (self.state / 'config.toml').write_text(self.config)
        (self.state / 'auth.json').write_text('SYNTHETIC_SECRET_NOT_FOR_CONFIGURATION')
        (self.workspace / 'inputs/task.md').write_text('# Synthetic check\nReply only OK.\n')
        self.cli = self.root / 'inert-codex'
        self.cli.write_bytes(b'not executable; must never run')
        self.manifest = {'web_enabled': False, 'auth_mode': 'chatgpt',
                         'cli': str(self.cli), 'cli_version': '0.172.0',
                         'config_sha256': hashlib.sha256(self.config.encode()).hexdigest()}
        (self.audit / 'setup.json').write_text(json.dumps(self.manifest))
        self.validation = {'status': 'passed', 'fingerprint': {'synthetic': 'bound'},
                           'research_launch_allowed': False}
        (self.audit / 'isolation.json').write_text(json.dumps(self.validation))
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(mock.patch.object(configuration, 'load_lab', return_value=lab))
        self.stack.enter_context(mock.patch.object(lab, 'recorded_cli', return_value=self.cli))
        self.isolation = mock.Mock()
        self.isolation.evidence_current.return_value = True
        original_helper = lab.load_helper
        self.stack.enter_context(mock.patch.object(lab, 'load_helper', side_effect=lambda name:
            self.isolation if name == 'isolation' else original_helper(name)))
        for owner, name in ((lab.os, 'execve'), (lab.subprocess, 'run'), (lab.subprocess, 'Popen')):
            self.stack.enter_context(mock.patch.object(owner, name, side_effect=AssertionError(
                'Configuration must not create processes or model calls')))
        original_text, original_bytes = Path.read_text, Path.read_bytes
        def safe_text(path, *a, **kw):
            if path == self.state / 'auth.json':
                self.fail('Configuration read credential contents')
            return original_text(path, *a, **kw)
        def safe_bytes(path, *a, **kw):
            if path == self.state / 'auth.json':
                self.fail('Configuration read credential contents')
            return original_bytes(path, *a, **kw)
        self.stack.enter_context(mock.patch.object(Path, 'read_text', safe_text))
        self.stack.enter_context(mock.patch.object(Path, 'read_bytes', safe_bytes))

    def configure(self, model='gpt-6-luna', reasoning='low', token_target=25000, max_seconds=180):
        return configuration.configure(self.root, 'demo', model, reasoning, token_target, max_seconds)

    def assert_no_settings(self):
        self.assertFalse((self.audit / 'monitor_config.json').exists())
        self.assertFalse((self.audit / 'launch_settings.json').exists())

    def test_saves_model_and_budget_without_changing_isolation_or_starting(self):
        before = {p: p.read_bytes() for p in (self.state / 'config.toml',
                  self.audit / 'setup.json', self.audit / 'isolation.json',
                  self.workspace / 'inputs/task.md')}
        result = self.configure()
        settings = json.loads((self.audit / 'launch_settings.json').read_text())
        budget = json.loads((self.audit / 'monitor_config.json').read_text())
        self.assertEqual(settings['model'], 'gpt-6-luna')
        self.assertEqual(settings['reasoning'], 'low')
        self.assertEqual(budget['token_target'], 25000)
        self.assertEqual(budget['max_seconds'], 180)
        self.assertFalse(settings.get('research_launch_allowed', True))
        self.assertNotIn('SYNTHETIC_SECRET', json.dumps(settings))
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        self.assertEqual(list((self.workspace / 'outputs').iterdir()), [])
        self.isolation.evidence_current.assert_called_once()
        self.assertIsInstance(result, dict)

    def test_missing_or_stale_validation_prevents_settings(self):
        self.isolation.evidence_current.return_value = False
        with self.assertRaises(ValueError):
            self.configure()
        self.assert_no_settings()
        (self.audit / 'isolation.json').unlink()
        with self.assertRaises((OSError, ValueError)):
            self.configure()
        self.assert_no_settings()

    def test_noncanonical_policy_prevents_settings(self):
        (self.state / 'config.toml').write_text(self.config.replace('approval_policy = "never"',
                                                                 'approval_policy = "on-request"'))
        with self.assertRaises(ValueError):
            self.configure()
        self.assert_no_settings()

    def test_invalid_model_reasoning_and_limits_create_nothing(self):
        for kwargs in ({'model': ''}, {'model': '--config'}, {'model': 'gpt-6-luna\n'},
                       {'model': 'gpt-6-luna; touch'}, {'reasoning': ''},
                       {'reasoning': 'invented'}, {'token_target': 0},
                       {'token_target': True}, {'max_seconds': 0},
                       {'max_seconds': float('inf')}, {'max_seconds': float('nan')}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.configure(**kwargs)
            self.assert_no_settings()

    def test_existing_matching_budget_is_reused_without_modification(self):
        lab.monitor_configuration(self.experiment, 25000, 180)
        path = self.audit / 'monitor_config.json'
        before = path.read_bytes()
        self.configure()
        self.assertEqual(path.read_bytes(), before)

    def test_existing_different_budget_is_preserved_and_refused(self):
        lab.monitor_configuration(self.experiment, 10000, 60)
        path = self.audit / 'monitor_config.json'
        before = path.read_bytes()
        with self.assertRaises(ValueError):
            self.configure()
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse((self.audit / 'launch_settings.json').exists())

    def test_changed_monitor_implementation_record_is_refused(self):
        lab.monitor_configuration(self.experiment, 25000, 180)
        path = self.audit / 'monitor_config.json'
        record = json.loads(path.read_text())
        record['monitor_sha256'] = '0' * 64
        path.write_text(json.dumps(record))
        before = path.read_bytes()
        with self.assertRaises(ValueError):
            self.configure()
        self.assertEqual(path.read_bytes(), before)

    def test_existing_launch_settings_cannot_be_overwritten(self):
        self.configure()
        paths = [self.audit / 'monitor_config.json', self.audit / 'launch_settings.json']
        before = {p: p.read_bytes() for p in paths}
        with self.assertRaises((ValueError, FileExistsError)):
            self.configure(model='gpt-6.2-sol', token_target=50000)
        self.assertEqual({p: p.read_bytes() for p in paths}, before)

    def test_symlink_record_destinations_never_overwrite_target(self):
        outside = self.root / 'preserve.txt'
        outside.write_text('KEEP')
        for name in ('launch_settings.json', 'monitor_config.json'):
            with self.subTest(name=name):
                path = self.audit / name
                path.symlink_to(outside)
                with self.assertRaises((OSError, ValueError)):
                    self.configure()
                self.assertEqual(outside.read_text(), 'KEEP')
                path.unlink()
                for extra in ('launch_settings.json', 'monitor_config.json'):
                    self.assertFalse((self.audit / extra).exists())

    def test_commit_failure_removes_only_new_unchanged_monitor(self):
        with mock.patch.object(configuration, 'publish_record', side_effect=OSError('Synthetic failure')), \
             self.assertRaises(OSError):
            self.configure()
        self.assert_no_settings()

    def test_commit_failure_preserves_existing_monitor(self):
        lab.monitor_configuration(self.experiment, 25000, 180)
        path = self.audit / 'monitor_config.json'
        before = path.read_bytes()
        with mock.patch.object(configuration, 'publish_record', side_effect=OSError('Synthetic failure')), \
             self.assertRaises(OSError):
            self.configure()
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse((self.audit / 'launch_settings.json').exists())

    def test_failed_competing_commit_does_not_remove_budget_used_by_other_commit(self):
        def competing_commit(path, record):
            path.write_text(json.dumps(record))
            raise FileExistsError('Another writer committed first')
        with mock.patch.object(configuration, 'publish_record', side_effect=competing_commit), \
             self.assertRaises(FileExistsError):
            self.configure()
        budget_path = self.audit / 'monitor_config.json'
        self.assertTrue(budget_path.exists())
        record = json.loads((self.audit / 'launch_settings.json').read_text())
        self.assertEqual(record['monitor_config_sha256'], hashlib.sha256(budget_path.read_bytes()).hexdigest())

    def test_failed_commit_preserves_concurrently_changed_new_monitor(self):
        path = self.audit / 'monitor_config.json'
        changed = b'{"changed_by_another_writer": true}\n'
        def change_and_fail(destination, record):
            path.write_bytes(changed)
            raise OSError('Synthetic publication failure')
        with mock.patch.object(configuration, 'publish_record', side_effect=change_and_fail), \
             self.assertRaises(OSError):
            self.configure()
        self.assertEqual(path.read_bytes(), changed)

    def test_atomic_publication_preserves_existing_record_and_removes_temporary(self):
        path = self.audit / 'launch_settings.json'
        configuration.publish_record(path, {'original': True})
        original = path.read_bytes()
        with self.assertRaises(FileExistsError):
            configuration.publish_record(path, {'overwrite': True})
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(list(self.audit.glob('.launch-settings-*')), [])

    def test_main_requires_explicit_settings_and_prints_selection_without_launch(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            configuration.main(['--root', str(self.root), '--model', 'gpt-6-luna',
                                '--reasoning', 'low', '--token-target', '25000',
                                '--max-seconds', '180', 'demo'])
        value = json.loads(output.getvalue())
        self.assertEqual(value['model'], 'gpt-6-luna')
        self.assertEqual(value['status'], 'configured_not_started')
        self.assertFalse(value['research_started'])


if __name__ == '__main__':
    unittest.main()
