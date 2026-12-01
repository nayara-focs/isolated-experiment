"""Offline path and configuration checks. Never launch Codex or use real login data."""
import contextlib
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
spec = importlib.util.spec_from_file_location('lab_under_test', SOURCE)
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)


class DestinationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='isolated-destination-test-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / 'experiment storage'
        self.task = self.base / 'brief.md'
        self.task.write_bytes(b'# Synthetic task\nNo model request is authorised.\n')
        # Any accidental attempt to start a process is a test failure.
        for target in ['os.execve', 'subprocess.run', 'subprocess.Popen']:
            owner, name = target.split('.')
            patcher = mock.patch.object(getattr(lab, owner), name,
                                        side_effect=AssertionError('Process launch forbidden in offline tests'))
            patcher.start()
            self.addCleanup(patcher.stop)

    def call_main(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            lab.main(list(args))
        return json.loads(output.getvalue())

    def fake_login(self):
        normal = self.base / 'fake normal profile'
        normal.mkdir()
        auth = {'auth_mode': 'chatgpt', 'tokens': {'fixture': 'not-a-real-token'}}
        (normal / 'auth.json').write_text(json.dumps(auth))
        (normal / 'config.toml').write_text('fixture = true\n')
        cli = self.base / 'fake-codex-not-executable'
        cli.write_bytes(b'\xcf\xfa\xed\xfe' + b'fixture only\n')
        cli.chmod(0o700)
        return normal, cli

    def passed_compatibility(self, cli, web_enabled=False):
        # Keep identity verification real, with only the version process mocked.
        # Capability behavior is covered by the compatibility helper's tests.
        return {'status': 'passed', 'installation': lab.verify_installation(cli),
                'checks': [], 'research_launch_allowed': False}

    def test_root_is_required_before_any_action(self):
        with mock.patch.object(lab, 'create') as create, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                lab.main(['create', 'demo'])
        self.assertEqual(error.exception.code, 2)
        create.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_root_after_run_is_not_silently_used(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                lab.main(['preview', 'demo', '--root', str(self.root)])
        self.assertEqual(error.exception.code, 2)
        self.assertFalse(self.root.exists())

    def test_preview_has_no_reads_writes_or_launch(self):
        with mock.patch.object(Path, 'read_text', side_effect=AssertionError('Unexpected file read')), \
             mock.patch.object(Path, 'read_bytes', side_effect=AssertionError('Unexpected file read')), \
             mock.patch.object(Path, 'mkdir', side_effect=AssertionError('Unexpected directory creation')), \
             mock.patch.object(Path, 'open', side_effect=AssertionError('Unexpected file open')), \
             mock.patch.object(lab, 'create', side_effect=AssertionError('Unexpected create')):
            result = self.call_main('--root', str(self.root), 'preview', 'demo')
        self.assertTrue(result['preview_only'])
        self.assertEqual(result['root'], str(self.root))
        self.assertEqual(result['workspace'], str(self.root / 'demo' / 'workspace'))
        self.assertEqual(result['private_state'], str(self.root / 'demo' / 'control'))
        self.assertIsNone(result['configuration'])
        self.assertFalse(self.root.exists())

    def test_two_destinations_have_independent_paths(self):
        for name in ['first root', 'second root']:
            root = self.base / name
            result = self.call_main('--root', str(root), '--web', 'no', 'preview', 'same_run')
            parsed = tomllib.loads(result['configuration'])
            self.assertEqual(result['audit_directory'], str(root / 'same_run' / 'audit'))
            self.assertEqual(parsed['shell_environment_policy']['set']['TMPDIR'],
                             str(root / 'same_run' / 'workspace' / 'tmp'))
            filesystem = parsed['permissions']['experiment']['filesystem']
            self.assertEqual(filesystem[str(root / 'same_run' / 'control')], 'deny')
            self.assertEqual(filesystem[str(root / 'same_run' / 'audit')], 'deny')
            self.assertEqual(filesystem[str(root / 'same_run' / 'START_HERE.md')], 'deny')

    def test_tilde_and_relative_roots_resolve(self):
        with mock.patch.dict(os.environ, {'HOME': str(self.base)}):
            self.assertEqual(lab.resolve_root('~/chosen root'), self.base / 'chosen root')
        old = Path.cwd()
        try:
            os.chdir(self.base)
            self.assertEqual(lab.resolve_root('relative root'), self.base / 'relative root')
        finally:
            os.chdir(old)

    def test_quotes_backslashes_and_unicode_are_valid_toml(self):
        root = self.base / 'Researcher\'s "quoted" \\ caminho α 🧪 \x7f'
        result = self.call_main('--root', str(root), '--web', 'no', 'preview', 'demo')
        parsed = tomllib.loads(result['configuration'])
        self.assertEqual(parsed['shell_environment_policy']['set']['TMPDIR'],
                         str(root / 'demo' / 'workspace' / 'tmp'))
        self.assertEqual(parsed['permissions']['experiment']['filesystem'][str(root / 'demo' / 'control')], 'deny')

    def test_unsafe_roots_and_existing_files_are_rejected(self):
        source_root = SOURCE.parent.parent
        for root in [Path('/'), lab.NORMAL, lab.NORMAL / 'inside',
                     source_root, source_root / 'inside']:
            with self.subTest(root=root), self.assertRaises(ValueError):
                lab.resolve_root(root)
        file = self.base / 'already-a-file'
        file.write_text('preserve')
        with self.assertRaises(ValueError):
            lab.resolve_root(file)
        with self.assertRaises(ValueError):
            lab.resolve_root('')

    def test_parent_may_contain_skill_source_when_experiment_is_separate(self):
        source_root = SOURCE.parent.parent
        root = lab.resolve_root(source_root.parent)
        workspace, state = lab.paths(root, 'separate_experiment')
        self.assertEqual(workspace, root / 'separate_experiment' / 'workspace')
        self.assertEqual(state, root / 'separate_experiment' / 'control')
        with self.assertRaises(ValueError):
            lab.paths(root, source_root.name)

    def test_symlink_root_is_rejected(self):
        destination = self.base / 'real-root'
        destination.mkdir()
        alias = self.base / 'alias'
        alias.symlink_to(destination, target_is_directory=True)
        with self.assertRaises(ValueError):
            lab.resolve_root(alias)

    def test_run_traversal_and_invalid_names_are_rejected(self):
        for run in ['../outside', '/absolute', 'a/b', '', '..', 'with spaces', 'x' * 49]:
            with self.subTest(run=run), self.assertRaises(ValueError):
                lab.paths(self.root, run)

    def test_symlinked_managed_paths_are_rejected(self):
        external = self.base / 'external'
        external.mkdir()
        marker = external / 'marker'
        marker.write_text('preserve')
        paths = ['demo', 'demo/workspace', 'demo/control', 'demo/audit',
                 'demo/workspace/inputs', 'demo/workspace/outputs', 'demo/workspace/tmp',
                 'demo/control/sqlite', 'demo/control/config.toml', 'demo/control/auth.json',
                 'demo/audit/setup.json', 'demo/audit/launcher.jsonl',
                 'demo/audit/validation.md', 'demo/START_HERE.md']
        for index, name in enumerate(paths):
            root = self.base / ('symlink-case-' + str(index))
            link = root / name
            link.parent.mkdir(parents=True)
            link.symlink_to(external, target_is_directory=True)
            with self.subTest(path=name), self.assertRaises(ValueError):
                lab.paths(root, 'demo')
        self.assertEqual(marker.read_text(), 'preserve')

    def test_file_in_place_of_container_is_rejected(self):
        (self.root / 'demo').mkdir(parents=True)
        (self.root / 'demo' / 'control').write_text('preserve')
        with self.assertRaises(ValueError):
            lab.paths(self.root, 'demo')
        self.assertEqual((self.root / 'demo' / 'control').read_text(), 'preserve')

    def test_policy_and_config_mutation_guard_are_preserved(self):
        workspace, state = lab.paths(self.root, 'demo')
        expected = lab.configuration(self.root / 'demo', workspace, state)
        parsed = tomllib.loads(expected)
        self.assertEqual(parsed['forced_login_method'], 'chatgpt')
        self.assertEqual(parsed['approval_policy'], 'never')
        self.assertEqual(parsed['project_doc_max_bytes'], 0)
        self.assertEqual(parsed['memories'], {'use_memories': False, 'generate_memories': False})
        self.assertFalse(parsed['agents']['enabled'])
        self.assertEqual(parsed['mcp_servers'], {})
        self.assertFalse(parsed['permissions']['experiment']['network']['enabled'])
        self.assertEqual(parsed['permissions']['experiment']['filesystem'][':root'], 'deny')
        self.assertEqual(lab.configuration_form(expected, expected), 'canonical')
        self.assertEqual(lab.configuration_form(expected + lab.APPROVED_TUI_SUFFIX, expected),
                         'canonical_with_screen_reader_detection')
        for old, new in [('use_memories = false', 'use_memories = true'),
                         ('approval_policy = "never"', 'approval_policy = "on-request"'),
                         ('":root" = "deny"', '":root" = "read"'),
                         ('[permissions.experiment.network]\nenabled = false',
                          '[permissions.experiment.network]\nenabled = true')]:
            with self.subTest(control=old):
                self.assertIsNone(lab.configuration_form(expected.replace(old, new, 1), expected))

    def test_synthetic_create_uses_only_selected_root_and_preserves_permissions(self):
        normal, cli = self.fake_login()
        before = {p.name: p.read_bytes() for p in normal.iterdir()}
        self.root.mkdir(mode=0o755)
        original_mode = stat.S_IMODE(self.root.stat().st_mode)
        with mock.patch.object(lab, 'NORMAL', normal), \
             mock.patch.object(lab, 'discover_cli', return_value=cli), \
             mock.patch.object(lab, 'supported_platform', return_value=True), \
             mock.patch.object(lab, 'inspect_compatibility', side_effect=self.passed_compatibility), \
             mock.patch.object(lab.subprocess, 'run', return_value=mock.Mock(
                 returncode=0, stdout='codex-cli 0.171.0\n')):
            result = self.call_main('--root', str(self.root), '--task', str(self.task),
                                    '--web', 'no', 'create', 'demo')
            self.assertEqual(result['root'], str(self.root))
            with self.assertRaises(SystemExit):
                self.call_main('--root', str(self.root), '--task', str(self.task),
                               '--web', 'no', 'create', 'demo')
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), original_mode)
        state = self.root / 'demo' / 'control'
        self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((state / 'auth.json').stat().st_mode), 0o600)
        manifest = json.loads((self.root / 'demo' / 'audit' / 'setup.json').read_text())
        self.assertEqual(manifest['root'], str(self.root))
        self.assertEqual(manifest['workspace'], str(self.root / 'demo' / 'workspace'))
        self.assertEqual(manifest['preparation_status'], 'prepared_not_validated')
        self.assertFalse(manifest['research_launch_allowed'])
        self.assertEqual(before, {p.name: p.read_bytes() for p in normal.iterdir()})

    def test_invalid_synthetic_auth_creates_nothing(self):
        normal, cli = self.fake_login()
        (normal / 'auth.json').write_text(json.dumps({'auth_mode': 'api', 'OPENAI_API_KEY': 'dummy'}))
        with mock.patch.object(lab, 'NORMAL', normal), \
             mock.patch.object(lab, 'discover_cli', return_value=cli), \
             mock.patch.object(lab, 'supported_platform', return_value=True), \
             mock.patch.object(lab, 'inspect_compatibility', side_effect=self.passed_compatibility), \
             mock.patch.object(lab.subprocess, 'run', return_value=mock.Mock(
                 returncode=0, stdout='codex-cli 0.171.0\n')), \
             contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                self.call_main('--root', str(self.root), '--task', str(self.task),
                               '--web', 'no', 'create', 'demo')
        self.assertFalse(self.root.exists())

    def test_existing_audit_record_is_not_overwritten(self):
        audit = self.root / 'demo' / 'audit'
        audit.mkdir(parents=True)
        record = audit / 'setup.json'
        record.write_text('preserve')
        with mock.patch.object(Path, 'read_text', side_effect=AssertionError('Must reject before auth read')):
            with self.assertRaises(SystemExit):
                lab.create(self.root, 'demo', task=self.task, web_enabled=False)
        self.assertEqual(record.read_text(), 'preserve')

    def test_audit_events_are_routed_to_selected_root(self):
        lab.record_launcher_event(self.root, 'demo', 'preview-test', 'fixture')
        record = self.root / 'demo' / 'audit' / 'launcher.jsonl'
        self.assertEqual(json.loads(record.read_text())['event'], 'fixture')
        self.assertFalse((self.root / 'demo' / 'control').exists())

    def test_wrong_root_config_is_rejected_before_startup_inspection(self):
        workspace, state = lab.paths(self.root, 'demo')
        state.mkdir(parents=True)
        workspace.mkdir(parents=True)
        other = self.base / 'wrong root'
        other_workspace, other_state = lab.paths(other, 'demo')
        (state / 'config.toml').write_text(lab.configuration(other / 'demo', other_workspace, other_state))
        audit = self.root / 'demo' / 'audit'
        audit.mkdir()
        (audit / 'setup.json').write_text(json.dumps({'web_enabled': False}))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            lab.main(['--root', str(self.root), 'startup', 'demo'])
        self.assertEqual(error.exception.code, 2)
        record = self.root / 'demo' / 'audit' / 'launcher.jsonl'
        self.assertEqual(json.loads(record.read_text())['event'], 'configuration_rejected')


if __name__ == '__main__':
    unittest.main()
