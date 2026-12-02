"""Operator actions must never start a participant, even with altered audit flags."""
import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock


SOURCE = Path(__file__).resolve().parents[1] / 'scripts' / 'lab.py'
spec = importlib.util.spec_from_file_location('lab_validation_under_test', SOURCE)
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)


class OperatorActionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='operator-actions-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.experiment = self.root / 'demo'
        self.workspace = self.experiment / 'workspace'
        self.state = self.experiment / 'control'
        for folder in ('workspace/inputs', 'workspace/outputs', 'workspace/tmp',
                       'control/sqlite', 'audit'):
            (self.experiment / folder).mkdir(parents=True, exist_ok=True)
        (self.state / 'config.toml').write_text(lab.configuration(
            self.experiment, self.workspace, self.state, False))
        (self.experiment / 'audit/setup.json').write_text(json.dumps({
            'web_enabled': False, 'research_launch_allowed': True}))
        self.cli = self.root / 'inert-cli'
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(mock.patch.object(lab, 'recorded_cli', return_value=self.cli))
        for owner, name in ((lab.os, 'execve'), (lab.subprocess, 'run'), (lab.subprocess, 'Popen')):
            self.stack.enter_context(mock.patch.object(owner, name, side_effect=AssertionError(
                'No process or model call is allowed in operator command tests')))

    def call(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            lab.main(['--root', str(self.root)] + list(args))
        return json.loads(output.getvalue())

    def test_configured_monitor_is_visible_without_launch(self):
        result = self.call('--token-target', '1000', '--max-seconds', '60', 'monitor-config', 'demo')
        self.assertEqual(result['token_target'], 1000)
        self.assertFalse(result['research_started'])
        self.assertFalse(result['token_limit_is_hard'])
        status = self.call('monitor-status', 'demo')
        self.assertEqual(status['state'], 'configured_not_started')
        self.assertEqual(status['remaining_tokens'], 1000)
        self.assertEqual(list((self.workspace / 'outputs').iterdir()), [])

    def test_limits_must_be_explicit_positive_and_finite(self):
        for flags in [[], ['--token-target', '5'], ['--token-target', '0', '--max-seconds', '10'],
                      ['--token-target', '5', '--max-seconds', 'nan'],
                      ['--token-target', '5', '--max-seconds', 'inf'],
                      ['--token-target', '-1', '--max-seconds', '10']]:
            with self.subTest(flags=flags), contextlib.redirect_stderr(io.StringIO()), \
                 self.assertRaises(SystemExit):
                self.call(*flags, 'monitor-config', 'demo')
            self.assertFalse((self.experiment / 'audit/monitor_config.json').exists())

    def test_existing_allowance_cannot_be_silently_increased(self):
        self.call('--token-target', '1000', '--max-seconds', '60', 'monitor-config', 'demo')
        path = self.experiment / 'audit/monitor_config.json'
        before = path.read_bytes()
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.call('--token-target', '5000', '--max-seconds', '600', 'monitor-config', 'demo')
        self.assertEqual(path.read_bytes(), before)

    def test_changed_monitor_invalidates_settings(self):
        self.call('--token-target', '1000', '--max-seconds', '60', 'monitor-config', 'demo')
        path = self.experiment / 'audit/monitor_config.json'
        value = json.loads(path.read_text())
        value['monitor_sha256'] = '0' * 64
        path.write_text(json.dumps(value))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.call('monitor-status', 'demo')

    def test_monitor_paths_cannot_overwrite_symlink_targets(self):
        outside = self.root / 'preserved.txt'
        outside.write_text('KEEP')
        path = self.experiment / 'audit/monitor_config.json'
        path.symlink_to(outside)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.call('--token-target', '1000', '--max-seconds', '60', 'monitor-config', 'demo')
        self.assertEqual(outside.read_text(), 'KEEP')

    def test_irrelevant_flags_and_extra_arguments_are_rejected(self):
        for args in [('monitor-status', 'demo', 'unexpected'),
                     ('--token-target', '1', 'validate', 'demo'),
                     ('--web', 'yes', 'monitor-status', 'demo')]:
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), \
                 self.assertRaises(SystemExit):
                self.call(*args)

    def test_validation_failure_is_recorded_but_never_enables_launch(self):
        helper = mock.Mock()
        helper.validate.return_value = {'status': 'failed', 'checks': [],
                                        'research_launch_allowed': True}
        original_helper = lab.load_helper
        with mock.patch.object(lab, 'load_helper', side_effect=lambda name:
                               helper if name == 'isolation' else original_helper(name)), \
             contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as raised:
            lab.main(['--root', str(self.root), 'validate', 'demo'])
        self.assertEqual(raised.exception.code, 1)
        record = json.loads((self.experiment / 'audit/isolation.json').read_text())
        self.assertFalse(record['research_launch_allowed'])
        self.assertEqual(record['launcher_sha256'], hashlib.sha256(SOURCE.read_bytes()).hexdigest())
        for action in ('launch', 'exec'):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
                self.call(action, 'demo')
            self.assertEqual(raised.exception.code, 2)

    def test_audit_json_refuses_symlink_and_preserves_ordinary_files(self):
        path = self.experiment / 'audit/record.json'
        lab.save_audit_json(path, {'first': 1})
        lab.save_audit_json(path, {'second': 2})
        self.assertEqual(json.loads(path.read_text()), {'second': 2})
        other = self.root / 'other.json'
        other.symlink_to(path)
        with self.assertRaises(ValueError):
            lab.save_audit_json(other, {'bad': True})
        self.assertEqual(json.loads(path.read_text()), {'second': 2})


if __name__ == '__main__':
    unittest.main()
