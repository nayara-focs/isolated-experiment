"""Offline installation checks using inert files and mocked version responses only."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock


SOURCE = Path(__file__).resolve().parents[1] / 'scripts' / 'lab.py'
spec = importlib.util.spec_from_file_location('lab_installation_under_test', SOURCE)
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)


class InstallationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='isolated-installation-test-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / 'experiment storage'
        self.task = self.base / 'brief.md'
        self.task.write_bytes(b'# Synthetic task\nNo model request is authorised.\n')
        self.cli = self.fake_cli('selected codex')
        # The executable bit exercises discovery. The fixture is deliberately
        # inert, and every process entry point is trapped throughout each test.
        for owner, name in [(lab.os, 'execve'), (lab.subprocess, 'run'),
                            (lab.subprocess, 'Popen')]:
            patcher = mock.patch.object(owner, name, side_effect=AssertionError(
                'Real process launch forbidden in offline installation tests'))
            patcher.start()
            self.addCleanup(patcher.stop)
        for owner, name, result in [(lab.platform, 'system', 'Darwin'),
                                    (lab.platform, 'machine', 'arm64'),
                                    (lab.shutil, 'which', None)]:
            patcher = mock.patch.object(owner, name, return_value=result)
            patcher.start()
            self.addCleanup(patcher.stop)

    def fake_cli(self, name, content=b'\xcf\xfa\xed\xfeInert test fixture, never execute.\n'):
        path = self.base / name
        path.write_bytes(content)
        path.chmod(0o700)
        return path

    def version_result(self, stdout='codex-cli 0.171.0\n', returncode=0, stderr=''):
        return subprocess.CompletedProcess([str(self.cli), '--version'], returncode,
                                           stdout=stdout, stderr=stderr)

    def compatibility_report(self, cli, web_enabled=False, status='passed'):
        # Verify the inert fixture's identity without running capability probes.
        return {'status': status, 'installation': lab.verify_installation(cli),
                'checks': [{'name': 'required_capabilities', 'passed': status == 'passed'}],
                'research_launch_allowed': False}

    @contextlib.contextmanager
    def forbid_auth_and_setup(self):
        original_mkdir = Path.mkdir

        def guard_mkdir(path, *args, **kwargs):
            if path == self.root or self.root in path.parents:
                raise AssertionError('Compatibility failure must precede setup creation')
            return original_mkdir(path, *args, **kwargs)

        with mock.patch.object(Path, 'read_text', side_effect=AssertionError(
                'Compatibility failure must precede authentication read')), \
             mock.patch.object(Path, 'mkdir', new=guard_mkdir):
            yield

    @contextlib.contextmanager
    def mocked_compatibility_helper(self, check):
        # inspect_compatibility loads its sibling dynamically. Substitute only
        # that module and its source bytes; do not execute the real checker.
        original_read_bytes = Path.read_bytes
        helper_path = SOURCE.with_name('compatibility.py')

        def source_bytes(path):
            if path == helper_path:
                return b'fixture compatibility checker source'
            return original_read_bytes(path)

        helper = SimpleNamespace(check=mock.Mock(side_effect=check))
        spec = SimpleNamespace(loader=SimpleNamespace(exec_module=mock.Mock()))
        with mock.patch.object(Path, 'read_bytes', new=source_bytes), \
             mock.patch.object(lab.importlib.util, 'spec_from_file_location', return_value=spec), \
             mock.patch.object(lab.importlib.util, 'module_from_spec', return_value=helper):
            yield helper

    def manifest(self, **changes):
        result = {'cli': str(self.cli), 'cli_version': '0.171.0',
                  'cli_sha256': hashlib.sha256(self.cli.read_bytes()).hexdigest()}
        result.update(changes)
        return result

    def save_manifest(self, value):
        audit = self.root / 'demo' / 'audit'
        audit.mkdir(parents=True, exist_ok=True)
        (audit / 'setup.json').write_text(json.dumps(value))

    def fake_profile(self):
        normal = self.base / 'synthetic normal profile'
        normal.mkdir()
        (normal / 'auth.json').write_text(json.dumps({
            'auth_mode': 'chatgpt', 'tokens': {'fixture': 'not-a-real-token'}}))
        (normal / 'config.toml').write_text('synthetic = true\n')
        return normal

    def call_main(self, *arguments):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            lab.main(list(arguments))
        return json.loads(output.getvalue())

    def forbid_content_and_writes(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        for name in ['read_text', 'read_bytes', 'open', 'write_text',
                     'write_bytes', 'mkdir', 'chmod', 'touch']:
            stack.enter_context(mock.patch.object(Path, name, side_effect=AssertionError(
                'Preview must not read contents or write files: ' + name)))
        stack.enter_context(mock.patch('builtins.open', side_effect=AssertionError(
            'Preview must not open file contents')))
        return stack

    def test_preview_requires_capabilities_instead_of_a_version_pin(self):
        self.assertEqual(lab.installation_preview(self.cli)['version_policy'],
                         'check_required_capabilities')

    def test_missing_default_and_explicit_cli_are_rejected(self):
        with self.assertRaises(ValueError):
            lab.discover_cli()
        lab.shutil.which.assert_called_once_with('codex')
        with self.assertRaises(ValueError):
            lab.discover_cli(self.base / 'missing')

    def test_nonexecutable_file_and_directory_are_rejected(self):
        self.cli.chmod(0o600)
        for value in [self.cli, self.base]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                lab.discover_cli(value)

    def test_explicit_cli_overrides_path_and_resolves_symlinks(self):
        alias = self.base / 'codex alias'
        alias.symlink_to(self.cli)
        with mock.patch.object(lab.shutil, 'which', side_effect=AssertionError(
                'Explicit selection must not search PATH')):
            self.assertEqual(lab.discover_cli(alias), self.cli)

    def test_path_discovery_returns_resolved_file(self):
        alias = self.base / 'path codex alias'
        alias.symlink_to(self.cli)
        with mock.patch.object(lab.shutil, 'which', return_value=str(alias)) as which:
            self.assertEqual(lab.discover_cli(), self.cli)
        which.assert_called_once_with('codex')

    def test_tilde_cli_path_is_expanded(self):
        with mock.patch.dict(os.environ, {'HOME': str(self.base)}):
            self.assertEqual(lab.discover_cli('~/selected codex'), self.cli)

    def test_preview_reports_metadata_without_contents_writes_or_processes(self):
        with self.forbid_content_and_writes(), \
             mock.patch.object(lab, 'account_name', return_value='fixture-user'):
            result = lab.installation_preview(self.cli)
        self.assertEqual(result['codex_binary'], str(self.cli))
        self.assertEqual(result['version_policy'], 'check_required_capabilities')
        self.assertNotIn('required_codex_version', result)
        self.assertEqual(result['verification'], 'not_checked')
        self.assertEqual(result['platform'], 'Darwin')
        self.assertEqual(result['architecture'], 'arm64')
        self.assertTrue(result['platform_supported'])
        self.assertEqual(result['current_user'], 'fixture-user')
        self.assertEqual(Path(result['python_executable']).resolve(), Path(sys.executable).resolve())
        self.assertFalse(result.get('error'))
        self.assertFalse(self.root.exists())

    def test_preview_missing_cli_is_reported_without_side_effects(self):
        with self.forbid_content_and_writes():
            result = lab.installation_preview(self.base / 'missing')
        self.assertTrue(result['error'])
        self.assertEqual(result['verification'], 'not_checked')
        self.assertFalse(self.root.exists())

    def test_preview_platform_matrix_is_deterministic(self):
        cases = [('Darwin', 'arm64', True), ('Darwin', 'aarch64', True),
                 ('Darwin', 'x86_64', False), ('Linux', 'aarch64', False),
                 ('Windows', 'ARM64', False)]
        for system, machine, expected in cases:
            with self.subTest(system=system, machine=machine), \
                 mock.patch.object(lab.platform, 'system', return_value=system), \
                 mock.patch.object(lab.platform, 'machine', return_value=machine):
                result = lab.installation_preview(self.cli)
                self.assertEqual(result['platform_supported'], expected)
                self.assertEqual(result['verification'], 'not_checked')

    def test_main_preview_accepts_codex_bin_and_includes_installation(self):
        with self.forbid_content_and_writes():
            result = self.call_main('--root', str(self.root), '--codex-bin', str(self.cli),
                                    'preview', 'demo')
        self.assertTrue(result['preview_only'])
        self.assertEqual(result['installation']['codex_binary'], str(self.cli))
        self.assertEqual(result['installation']['verification'], 'not_checked')
        self.assertFalse(self.root.exists())

    def test_version_probe_uses_exact_command_and_clean_environment(self):
        digest = hashlib.sha256(self.cli.read_bytes()).hexdigest()
        captured = {}

        def inspect_probe(command, **kwargs):
            captured.update(kwargs)
            root = Path(kwargs['cwd'])
            state = Path(kwargs['env']['CODEX_HOME'])
            self.assertTrue(root.is_dir())
            self.assertTrue(state.is_dir())
            self.assertEqual(state.parent, root)
            self.assertFalse((state / 'auth.json').exists())
            self.assertFalse((root / '.codex').exists())
            return self.version_result()

        with mock.patch.dict(os.environ, {'OPENAI_API_KEY': 'synthetic-api-key',
                                          'ANTHROPIC_API_KEY': 'synthetic-other-key',
                                          'CODEX_HOME': '/synthetic/ambient-profile'}), \
             mock.patch.object(lab.subprocess, 'run', side_effect=inspect_probe) as run:
            result = lab.verify_installation(self.cli)
        temporary_root = Path(captured['cwd'])
        temporary_state = temporary_root / 'state'
        run.assert_called_once_with([str(self.cli), '--version'], capture_output=True,
                                    text=True, timeout=10, check=False,
                                    cwd=temporary_root,
                                    env={'HOME': str(temporary_root),
                                         'CODEX_HOME': str(temporary_state),
                                         'CODEX_SQLITE_HOME': str(temporary_state / 'sqlite'),
                                         'TMPDIR': str(temporary_root),
                                         'PATH': '/usr/bin:/bin:/usr/sbin:/sbin',
                                         'LANG': 'en_US.UTF-8'})
        self.assertFalse(temporary_root.exists())
        self.assertEqual(result, {'cli': str(self.cli), 'cli_version': '0.171.0',
                                  'cli_sha256': digest})

    def test_version_probe_accepts_only_exact_stripped_stdout(self):
        for stdout in ['', '0.171.0', 'codex-cli unknown', 'codex-cli 0.171',
                       'codex-cli 0.171.0\nextra output', 'prefix codex-cli 0.171.0',
                       'codex-cli 0.172.0 extra', 'codex-cli 0.172.0-']:
            with self.subTest(stdout=stdout), \
                 mock.patch.object(lab.subprocess, 'run', return_value=self.version_result(stdout)):
                with self.assertRaises(ValueError):
                    lab.verify_installation(self.cli)
        for version in ['0.171.0', '0.172.0', '1.2.3', '0.172.0-dev.1', '0.172.0+build.1']:
            with self.subTest(version=version), \
                 mock.patch.object(lab.subprocess, 'run', return_value=self.version_result(
                     ' \ncodex-cli ' + version + '\n\t')):
                self.assertEqual(lab.verify_installation(self.cli)['cli_version'], version)

    def test_failed_version_process_is_rejected(self):
        with mock.patch.object(lab.subprocess, 'run',
                               return_value=self.version_result(returncode=1, stderr='fixture failure')):
            with self.assertRaises(ValueError):
                lab.verify_installation(self.cli)

    def test_version_process_timeout_and_os_errors_become_value_errors(self):
        for error in [subprocess.TimeoutExpired('fake codex', 10),
                      FileNotFoundError('fake disappearance'), PermissionError('fake denial')]:
            with self.subTest(error=type(error).__name__), \
                 mock.patch.object(lab.subprocess, 'run', side_effect=error):
                with self.assertRaises(ValueError):
                    lab.verify_installation(self.cli)

    def test_unsupported_platform_is_rejected_before_file_read_or_probe(self):
        for system, machine in [('Linux', 'arm64'), ('Darwin', 'x86_64')]:
            with self.subTest(system=system, machine=machine), \
                 mock.patch.object(lab.platform, 'system', return_value=system), \
                 mock.patch.object(lab.platform, 'machine', return_value=machine), \
                 mock.patch.object(Path, 'open', side_effect=AssertionError(
                     'Unsupported installation must fail before hashing')):
                with self.assertRaises(ValueError):
                    lab.verify_installation(self.cli)

    def test_binary_change_during_version_probe_is_rejected(self):
        def replaced_binary(*args, **kwargs):
            self.cli.write_bytes(b'\xcf\xfa\xed\xfeReplaced inert fixture.\n')
            return self.version_result()
        with mock.patch.object(lab.subprocess, 'run', side_effect=replaced_binary):
            with self.assertRaises(ValueError):
                lab.verify_installation(self.cli)

    def test_script_wrapper_is_rejected_before_version_probe(self):
        wrapper = self.fake_cli('wrapper', b'#!/bin/sh\n# Inert fixture, never execute.\n')
        self.assertEqual(lab.discover_cli(wrapper), wrapper)
        with self.assertRaises(ValueError):
            lab.verify_installation(wrapper)

    def test_preview_does_not_claim_wrapper_was_verified(self):
        wrapper = self.fake_cli('wrapper', b'#!/bin/sh\n# Inert fixture, never execute.\n')
        with self.forbid_content_and_writes():
            result = lab.installation_preview(wrapper)
        self.assertEqual(result['codex_binary'], str(wrapper))
        self.assertEqual(result['verification'], 'not_checked')

    def test_create_missing_cli_fails_before_auth_read_or_directory_creation(self):
        with mock.patch.object(Path, 'read_text', side_effect=AssertionError(
                'Installation failure must precede authentication read')), \
             mock.patch.object(Path, 'mkdir', side_effect=AssertionError(
                 'Installation failure must precede creation')):
            with self.assertRaises(ValueError):
                lab.create(self.root, 'demo', self.base / 'missing',
                           task=self.task, web_enabled=False)
        self.assertFalse(self.root.exists())

    def test_create_version_failure_precedes_auth_read_and_creation(self):
        with self.forbid_auth_and_setup(), \
             mock.patch.object(lab, 'inspect_compatibility', side_effect=self.compatibility_report), \
             mock.patch.object(lab.subprocess, 'run',
                               return_value=self.version_result('unrecognized version output')):
            with self.assertRaises(ValueError):
                lab.create(self.root, 'demo', self.cli, task=self.task, web_enabled=False)
        self.assertFalse(self.root.exists())

    def test_baseline_version_with_failed_capabilities_cannot_create(self):
        with self.forbid_auth_and_setup(), \
             mock.patch.object(lab, 'inspect_compatibility', side_effect=lambda cli, web_enabled=False:
                               self.compatibility_report(cli, web_enabled, 'failed')) as inspect, \
             mock.patch.object(lab.subprocess, 'run',
                               return_value=self.version_result('codex-cli 0.171.0')):
            with self.assertRaisesRegex(ValueError, 'required_capabilities'):
                lab.create(self.root, 'demo', self.cli, task=self.task, web_enabled=False)
        inspect.assert_called_once_with(self.cli, web_enabled=False)
        self.assertFalse(self.root.exists())

    def test_main_create_rejects_failed_capabilities_before_auth_and_creation(self):
        with self.forbid_auth_and_setup(), \
             mock.patch.object(lab, 'inspect_compatibility', side_effect=lambda cli, web_enabled=False:
                               self.compatibility_report(cli, web_enabled, 'failed')) as inspect, \
             mock.patch.object(lab.subprocess, 'run',
                               return_value=self.version_result('codex-cli 0.172.0')), \
             contextlib.redirect_stderr(io.StringIO()) as errors:
            with self.assertRaises(SystemExit) as error:
                lab.main(['--root', str(self.root), '--codex-bin', str(self.cli),
                          '--task', str(self.task), '--web', 'no', 'create', 'demo'])
        self.assertEqual(error.exception.code, 2)
        self.assertIn('required_capabilities', errors.getvalue())
        inspect.assert_called_once_with(self.cli, web_enabled=False)
        self.assertFalse(self.root.exists())

    def test_create_records_verified_identity_with_only_synthetic_auth(self):
        normal = self.fake_profile()
        before = {p.name: p.read_bytes() for p in normal.iterdir()}
        identity = self.manifest()
        with mock.patch.object(lab, 'NORMAL', normal), \
             mock.patch.object(lab, 'inspect_compatibility', side_effect=self.compatibility_report), \
             mock.patch.object(lab.subprocess, 'run', return_value=self.version_result()):
            result = self.call_main('--root', str(self.root), '--codex-bin', str(self.cli),
                                    '--task', str(self.task), '--web', 'no', 'create', 'demo')
        manifest = json.loads((self.root / 'demo' / 'audit' / 'setup.json').read_text())
        for key, expected in identity.items():
            self.assertEqual(manifest[key], expected)
        self.assertEqual(result['created'], 'demo')
        self.assertEqual(result['status'], 'prepared_not_validated')
        self.assertFalse(result['research_launch_allowed'])
        self.assertEqual(manifest['compatibility']['installation'], identity)
        self.assertEqual(manifest['compatibility']['status'], 'passed')
        self.assertEqual(manifest['preparation_status'], 'prepared_not_validated')
        self.assertFalse(manifest['research_launch_allowed'])
        self.assertEqual(before, {p.name: p.read_bytes() for p in normal.iterdir()})

    def test_newer_version_with_passed_capabilities_prepares_but_cannot_launch(self):
        normal = self.fake_profile()
        with mock.patch.object(lab, 'NORMAL', normal), \
             mock.patch.object(lab, 'inspect_compatibility', side_effect=self.compatibility_report), \
             mock.patch.object(lab.subprocess, 'run',
                               return_value=self.version_result('codex-cli 0.172.0')):
            result = self.call_main('--root', str(self.root), '--codex-bin', str(self.cli),
                                    '--task', str(self.task), '--web', 'no', 'create', 'demo')
        manifest = json.loads((self.root / 'demo' / 'audit' / 'setup.json').read_text())
        self.assertEqual(manifest['cli_version'], '0.172.0')
        self.assertEqual(result['status'], 'prepared_not_validated')
        self.assertFalse(result['research_launch_allowed'])
        self.assertFalse(manifest['research_launch_allowed'])
        with mock.patch.object(lab.os, 'chdir', side_effect=AssertionError(
                'Blocked launch must not change directory')), \
             contextlib.redirect_stderr(io.StringIO()) as errors:
            with self.assertRaises(SystemExit) as error:
                lab.main(['--root', str(self.root), 'launch', 'demo'])
        self.assertEqual(error.exception.code, 2)
        self.assertIn('Research launch is disabled', errors.getvalue())

    def test_check_reports_result_without_auth_read_or_setup_creation(self):
        for status in ['passed', 'failed']:
            output = io.StringIO()
            with self.subTest(status=status), self.forbid_auth_and_setup(), \
                 mock.patch.object(lab, 'inspect_compatibility', side_effect=lambda cli, web_enabled=False:
                                   self.compatibility_report(cli, web_enabled, status)), \
                 mock.patch.object(lab.subprocess, 'run',
                                   return_value=self.version_result('codex-cli 0.172.0')), \
                 contextlib.redirect_stdout(output):
                arguments = ['--root', str(self.root), '--codex-bin', str(self.cli),
                             'check', 'demo']
                if status == 'failed':
                    with self.assertRaises(SystemExit) as error:
                        lab.main(arguments)
                    self.assertEqual(error.exception.code, 1)
                else:
                    self.assertIsNone(lab.main(arguments))
            report = json.loads(output.getvalue())
            self.assertEqual(report['status'], status)
            self.assertEqual(report['installation']['cli_version'], '0.172.0')
            self.assertFalse(report['research_launch_allowed'])
            self.assertFalse(self.root.exists())

    def test_inspection_binds_report_to_installation_checker_and_policy(self):
        with self.mocked_compatibility_helper(lambda *args: {'status': 'passed', 'checks': [],
                                                             'research_launch_allowed': True}) as helper, \
             mock.patch.object(lab.subprocess, 'run',
                               return_value=self.version_result('codex-cli 0.172.0')):
            report = lab.inspect_compatibility(self.cli)
        helper.check.assert_called_once()
        self.assertEqual(helper.check.call_args.args[0], self.cli)
        selected_configuration = helper.check.call_args.args[1]
        self.assertEqual(report['installation'], self.manifest(cli_version='0.172.0'))
        self.assertEqual(report['checker_sha256'], hashlib.sha256(
            b'fixture compatibility checker source').hexdigest())
        self.assertEqual(report['launcher_sha256'], hashlib.sha256(SOURCE.read_bytes()).hexdigest())
        template_root = Path('/isolated-experiment-policy-template')
        policy = lab.configuration(template_root, template_root / 'workspace',
                                   template_root / 'control', web_enabled=False)
        self.assertEqual(selected_configuration(template_root, template_root / 'workspace',
                                                template_root / 'control'), policy)
        self.assertEqual(report['policy_template_sha256'], hashlib.sha256(policy.encode()).hexdigest())
        self.assertFalse(report['research_launch_allowed'])
        self.assertEqual(report['status'], 'passed')
        self.assertEqual((report['platform'], report['architecture']), ('Darwin', 'arm64'))

    def test_inspection_invalidates_pass_after_executable_changes(self):
        def changed_during_check(*args):
            self.cli.write_bytes(b'\xcf\xfa\xed\xfeChanged during compatibility check.\n')
            return {'status': 'passed', 'checks': []}

        original_identity = self.manifest()
        with self.mocked_compatibility_helper(changed_during_check), \
             mock.patch.object(lab.subprocess, 'run', return_value=self.version_result()):
            report = lab.inspect_compatibility(self.cli)
        self.assertEqual(report['installation'], original_identity)
        self.assertEqual(report['status'], 'failed')
        self.assertFalse(report['research_launch_allowed'])
        failure = next(check for check in report['checks']
                       if check['name'] == 'executable_unchanged')
        self.assertFalse(failure['passed'])

    def test_inspection_checks_selected_web_policy_and_binds_it_to_report(self):
        template_root = Path('/isolated-experiment-policy-template')
        for enabled in [False, True]:
            with self.subTest(enabled=enabled), \
                 self.mocked_compatibility_helper(lambda *args: {'status': 'passed', 'checks': []}) as helper, \
                 mock.patch.object(lab.subprocess, 'run', return_value=self.version_result()):
                report = lab.inspect_compatibility(self.cli, web_enabled=enabled)
                selected_configuration = helper.check.call_args.args[1]
                policy = selected_configuration(template_root, template_root / 'workspace',
                                                template_root / 'control')
            self.assertIs(report['web_enabled'], enabled)
            self.assertEqual(policy, lab.configuration(template_root, template_root / 'workspace',
                                                       template_root / 'control', web_enabled=enabled))
            self.assertEqual(report['policy_template_sha256'], hashlib.sha256(policy.encode()).hexdigest())
            self.assertFalse(report['research_launch_allowed'])

    def test_recorded_cli_missing_manifest_is_rejected_without_process(self):
        with self.assertRaises(ValueError):
            lab.recorded_cli(self.root, 'demo')

    def test_old_manifest_or_missing_identity_is_rejected(self):
        identity = self.manifest()
        for absent in ['cli', 'cli_version', 'cli_sha256']:
            old = dict(identity)
            old.pop(absent)
            self.save_manifest(old)
            with self.subTest(absent=absent), self.assertRaises(ValueError):
                lab.recorded_cli(self.root, 'demo')

    def test_invalid_manifest_shape_and_relative_path_are_rejected(self):
        for value in [[], None, 'not a manifest', self.manifest(cli='relative-codex')]:
            self.save_manifest(value)
            with self.subTest(value=value), self.assertRaises(ValueError):
                lab.recorded_cli(self.root, 'demo')

    def test_invalid_manifest_json_is_rejected(self):
        self.save_manifest(self.manifest())
        (self.root / 'demo' / 'audit' / 'setup.json').write_text('{invalid JSON')
        with self.assertRaises(ValueError):
            lab.recorded_cli(self.root, 'demo')

    def test_recorded_cli_ignores_current_path_discovery(self):
        self.save_manifest(self.manifest())
        with mock.patch.object(lab.shutil, 'which', side_effect=AssertionError(
                'Existing runs must use their saved executable, never current PATH')):
            self.assertEqual(lab.recorded_cli(self.root, 'demo'), self.cli)

    def test_recorded_cli_allows_same_explicit_file(self):
        self.save_manifest(self.manifest())
        self.assertEqual(lab.recorded_cli(self.root, 'demo', self.cli), self.cli)

    def test_recorded_cli_may_share_destination_parent_outside_named_experiment(self):
        self.root = self.base
        self.save_manifest(self.manifest())
        self.assertEqual(lab.recorded_cli(self.root, 'demo'), self.cli)

    def test_recorded_cli_cannot_be_inside_named_experiment(self):
        (self.root / 'demo').mkdir(parents=True)
        self.cli = self.root / 'demo/embedded codex'
        self.cli.write_bytes(b'\xcf\xfa\xed\xfeInert synthetic binary inside experiment.\n')
        self.cli.chmod(0o700)
        self.save_manifest(self.manifest())
        with self.assertRaises(ValueError):
            lab.recorded_cli(self.root, 'demo')

    def test_recorded_cli_rejects_explicit_path_conflict(self):
        self.save_manifest(self.manifest())
        other = self.fake_cli('different codex')
        with self.assertRaises(ValueError):
            lab.recorded_cli(self.root, 'demo', other)

    def test_recorded_cli_rejects_changed_hash(self):
        self.save_manifest(self.manifest())
        self.cli.write_bytes(b'\xcf\xfa\xed\xfeModified inert fixture.\n')
        with self.assertRaises(ValueError):
            lab.recorded_cli(self.root, 'demo')

    def test_recorded_cli_rejects_wrapper_even_with_matching_saved_hash(self):
        self.cli.write_bytes(b'#!/bin/sh\n# Inert fixture, never execute.\n')
        self.save_manifest(self.manifest())
        with self.assertRaises(ValueError):
            lab.recorded_cli(self.root, 'demo')

    def test_main_launch_rejects_missing_identity_before_process_or_chdir(self):
        workspace, state = lab.paths(self.root, 'demo')
        workspace.mkdir(parents=True)
        state.mkdir(parents=True)
        (state / 'config.toml').write_text(lab.configuration(self.root / 'demo', workspace, state))
        self.save_manifest({'cli': str(self.cli), 'cli_version': '0.171.0'})
        with mock.patch.object(lab.os, 'chdir', side_effect=AssertionError(
                'Rejected run must not change directory')), \
             contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                lab.main(['--root', str(self.root), 'launch', 'demo'])
        self.assertEqual(error.exception.code, 2)

    def test_forged_readiness_cannot_enable_launch_or_exec(self):
        workspace, state = lab.paths(self.root, 'demo')
        workspace.mkdir(parents=True)
        state.mkdir(parents=True)
        (state / 'config.toml').write_text(lab.configuration(self.root / 'demo', workspace, state))
        forged = self.manifest(cli_version='0.172.0', preparation_status='validated',
                               research_launch_allowed=True, ready=True,
                               compatibility={'status': 'passed', 'research_launch_allowed': True},
                               isolation={'status': 'passed'}, approved_inputs=True,
                               model='synthetic', usage_limit=100)
        self.save_manifest(forged)
        before = {path: path.read_bytes() for path in self.root.rglob('*') if path.is_file()}
        for action in ['launch', 'exec']:
            with self.subTest(action=action), \
                 mock.patch.object(lab.os, 'chdir', side_effect=AssertionError(
                     'Forged readiness must not change directory')), \
                 contextlib.redirect_stderr(io.StringIO()) as errors:
                with self.assertRaises(SystemExit) as error:
                    lab.main(['--root', str(self.root), action, 'demo'])
            self.assertEqual(error.exception.code, 2)
            self.assertIn('Research launch is disabled', errors.getvalue())
        self.assertEqual(before, {path: path.read_bytes() for path in self.root.rglob('*')
                                  if path.is_file()})

    def test_recorded_cli_rejects_missing_or_nonexecutable_saved_binary(self):
        self.save_manifest(self.manifest())
        self.cli.chmod(0o600)
        with self.assertRaises(ValueError):
            lab.recorded_cli(self.root, 'demo')
        self.cli.unlink()
        with self.assertRaises(ValueError):
            lab.recorded_cli(self.root, 'demo')

    def test_recorded_cli_accepts_newer_version_with_matching_identity(self):
        self.save_manifest(self.manifest(cli_version='0.172.0'))
        self.assertEqual(lab.recorded_cli(self.root, 'demo'), self.cli)

    def test_recorded_cli_rejects_malformed_version_and_invalid_hash(self):
        for changes in [{'cli_version': 'unknown'}, {'cli_version': '0.172'},
                        {'cli_version': 172}, {'cli_version': '0.172.0\nextra'}, {'cli_sha256': ''},
                        {'cli_sha256': 'invalid'}, {'cli_sha256': '0' * 64}]:
            self.save_manifest(self.manifest(**changes))
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                lab.recorded_cli(self.root, 'demo')

    def test_account_name_uses_os_identity_not_environment_labels(self):
        with mock.patch.dict(os.environ, {'USER': 'spoofed-user', 'LOGNAME': 'spoofed-logname'}), \
             mock.patch.object(lab.os, 'getuid', return_value=9876), \
             mock.patch.object(lab.pwd, 'getpwuid',
                               return_value=SimpleNamespace(pw_name='actual-account')) as getpwuid:
            self.assertEqual(lab.account_name(), 'actual-account')
        getpwuid.assert_called_once_with(9876)

    def test_child_environment_uses_account_identity_and_excludes_api_keys(self):
        workspace = self.root / 'demo' / 'workspace'
        state = self.root / 'demo' / 'control'
        ambient = {'USER': 'spoofed-user', 'LOGNAME': 'spoofed-logname',
                   'OPENAI_API_KEY': 'synthetic-api-key',
                   'ANTHROPIC_API_KEY': 'synthetic-other-key',
                   'AZURE_OPENAI_API_KEY': 'synthetic-azure-key',
                   'CODEX_HOME': '/synthetic/ambient-profile', 'PRIVATE_SECRET': 'synthetic-secret'}
        with mock.patch.dict(os.environ, ambient), \
             mock.patch.object(lab, 'account_name', return_value='actual-account'):
            result = lab.environment(workspace, state)
        self.assertEqual(result['USER'], 'actual-account')
        self.assertEqual(result['LOGNAME'], 'actual-account')
        self.assertEqual(result['CODEX_HOME'], str(state))
        self.assertEqual(result['CODEX_SQLITE_HOME'], str(state / 'sqlite'))
        for key in ['OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'AZURE_OPENAI_API_KEY', 'PRIVATE_SECRET']:
            self.assertNotIn(key, result)


if __name__ == '__main__':
    unittest.main()
