"""Synthetic local ownership tests. Never use authentication or model calls."""
import importlib.util
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'


def load(name):
    spec = importlib.util.spec_from_file_location('guard_test_' + name, SCRIPTS / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


locking = load('execution_lock')


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.experiment = self.root / 'experiment'
        self.audit = self.experiment / 'audit'
        self.audit.mkdir(parents=True)
        self.path = self.audit / locking.LOCK_NAME

    def tearDown(self):
        self.tmp.cleanup()

    def assert_busy(self):
        with self.assertRaisesRegex(ValueError, 'already owns'):
            with locking.guard(self.experiment):
                self.fail('A second owner acquired the lock.')

    def test_persistent_private_inode_released_after_error(self):
        with self.assertRaisesRegex(RuntimeError, 'synthetic'):
            with locking.guard(self.experiment):
                self.assert_busy()
                self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
                identity = self.path.stat().st_ino
                raise RuntimeError('synthetic')
        self.assertEqual(self.path.read_bytes(), b'')
        with locking.guard(self.experiment):
            self.assertEqual(self.path.stat().st_ino, identity)

    def test_separate_process_cannot_acquire_held_lock(self):
        script = '''import importlib.util, pathlib, sys
spec = importlib.util.spec_from_file_location('lock_child', sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
try:
    with module.guard(pathlib.Path(sys.argv[2])):
        sys.exit(8)
except ValueError as exc:
    if 'already owns' not in str(exc):
        raise
'''
        with locking.guard(self.experiment):
            child = subprocess.run([sys.executable, '-B', '-c', script,
                str(SCRIPTS / 'execution_lock.py'), str(self.experiment)],
                capture_output=True, text=True, timeout=5)
        self.assertEqual(child.returncode, 0, child.stderr)

    def test_rejects_lock_symlink_without_reading_or_changing_target(self):
        target = self.root / 'private'
        target.write_text('preserve')
        self.path.symlink_to(target)
        with self.assertRaises((OSError, ValueError)):
            with locking.guard(self.experiment):
                self.fail('Followed a symbolic link.')
        self.assertEqual(target.read_text(), 'preserve')

    def test_rejects_linked_audit_and_ancestor(self):
        original = self.audit.with_name('original')
        self.audit.rename(original)
        self.audit.symlink_to(original, target_is_directory=True)
        with self.assertRaises((OSError, ValueError)):
            with locking.guard(self.experiment):
                self.fail('Followed a linked audit directory.')
        self.audit.unlink()
        original.rename(self.audit)
        alias = self.root / 'alias'
        alias.symlink_to(self.experiment, target_is_directory=True)
        with self.assertRaises((OSError, ValueError)):
            with locking.guard(alias):
                self.fail('Followed a linked experiment directory.')
        self.assertFalse(self.path.exists())

    def test_rejects_nonregular_shared_or_hardlinked_files(self):
        os.mkfifo(self.path, 0o600)
        with self.assertRaises(ValueError):
            with locking.guard(self.experiment):
                self.fail('Accepted a FIFO.')
        self.path.unlink()
        self.path.write_bytes(b'')
        self.path.chmod(0o644)
        with self.assertRaises(ValueError):
            with locking.guard(self.experiment):
                self.fail('Accepted a shared lock file.')
        self.path.chmod(0o600)
        os.link(self.path, self.root / 'second_name')
        with self.assertRaises(ValueError):
            with locking.guard(self.experiment):
                self.fail('Accepted a hardlinked lock file.')

    def test_rejects_changed_directory_during_acquisition(self):
        original = locking._directory
        calls = 0

        def replaced(path):
            nonlocal calls
            calls += 1
            if calls == 2:
                self.audit.rename(self.audit.with_name('prior'))
                self.audit.mkdir()
                self.path.write_bytes(b'')
                self.path.chmod(0o600)
            return original(path)

        with patch.object(locking, '_directory', side_effect=replaced):
            with self.assertRaisesRegex(ValueError, 'path changed'):
                with locking.guard(self.experiment):
                    self.fail('Accepted a redirected audit path.')

    def test_rejects_noncanonical_or_missing_directory(self):
        for path in (Path('relative'), self.experiment / '..' / 'experiment', self.root / 'missing'):
            with self.subTest(path=path), self.assertRaises((ValueError, OSError)):
                with locking.guard(path):
                    self.fail('Accepted an invalid path.')
        self.assertFalse(self.path.exists())

    def test_direct_execution_is_guarded_before_any_runtime_effect(self):
        for name, class_name in [('run', 'TaskRun'), ('smoke', 'Smoke')]:
            module = load(name)
            controller = object.__new__(getattr(module, class_name))
            controller.plan = SimpleNamespace(audit=self.audit)
            with self.subTest(name=name), patch.object(controller, '_execute_locked') as body:
                with locking.guard(self.experiment):
                    with self.assertRaisesRegex(ValueError, 'already owns'):
                        controller.execute()
                body.assert_not_called()
                body.side_effect = lambda: self.assert_busy() or {'status': 'synthetic'}
                self.assertEqual(controller.execute(), {'status': 'synthetic'})

    def test_task_cli_holds_guard_for_preflight_and_execution(self):
        module = load('run')
        plan = SimpleNamespace(experiment=self.experiment)
        preparation = SimpleNamespace(load_plan=lambda *a, **k: plan)

        def preflight(*args):
            self.assert_busy()
            return plan

        controller = SimpleNamespace(_execute_locked=lambda: self.assert_busy() or {'status': 'completed'})
        with patch.object(module, 'helper', side_effect=lambda name: {
                'prepare': preparation, 'execution_lock': locking}[name]), \
                patch.object(module, 'preflight', side_effect=preflight), \
                patch.object(module, 'TaskRun', return_value=controller):
            self.assertEqual(module.main(['--run-live', 'synthetic.json']), 0)

    def test_smoke_cli_holds_guard_for_preflight_and_execution(self):
        module = load('smoke')
        plan = SimpleNamespace(experiment=self.experiment)
        lab = SimpleNamespace(resolve_root=lambda value: self.root, paths=lambda *a: None)

        def preflight(*args):
            self.assert_busy()
            return plan

        controller = SimpleNamespace(_execute_locked=lambda: self.assert_busy() or {'status': 'passed'})
        with patch.object(module, 'module', side_effect=lambda name: {
                'lab': lab, 'execution_lock': locking}[name]), \
                patch.object(module, 'preflight', side_effect=preflight), \
                patch.object(module, 'Smoke', return_value=controller):
            self.assertEqual(module.main(['--root', str(self.root), '--run-live', 'experiment']), 0)


if __name__ == '__main__':
    unittest.main()
