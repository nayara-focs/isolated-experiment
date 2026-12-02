"""Optional checks and readable evidence, using synthetic inputs and fake processes."""
import contextlib
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
import re
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = load(ROOT / 'scripts/check.py', 'optional_check_target')
renderer = load(ROOT / 'scripts/isolation_report.py', 'optional_check_renderer')
lock = load(ROOT / 'scripts/execution_lock.py', 'optional_check_lock')
run_fixture = load(ROOT / 'tests/test_run.py', 'optional_check_run_fixture')
probe_fixture = load(ROOT / 'tests/test_isolation.py', 'optional_check_probe_fixture')


class OptionalCheckTests(unittest.TestCase):
    def setUp(self):
        self.fixture = run_fixture.PreflightTests('runTest')
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        f = self.fixture
        (f.state / 'auth.json').write_text('{"fixture_only": "must not be read"}')
        self.metadata = dict(status='configured_not_started', settings_source=str(f.settings),
            settings_sha256=run_fixture.run.digest(f.content),
            prepare_sha256=run_fixture.run.file_digest(Path(f.preparation.__file__)))
        f.dump('preparation.json', self.metadata)
        self.report_status = 'passed'
        self.diagnostics = Mock(side_effect=self.refresh_evidence)
        f.selected.lab.validate_setup = self.diagnostics
        real_helper = run_fixture.run.helper
        self.stack = self.enterContext(contextlib.ExitStack())
        self.stack.enter_context(patch.object(run_fixture.run, 'helper', side_effect=lambda name:
            f.preparation if name == 'prepare' else real_helper(name)))
        bindings = {'run': run_fixture.run, 'prepare': f.preparation,
                    'execution_lock': lock, 'isolation_report': renderer}
        self.stack.enter_context(patch.object(check, 'helper', side_effect=bindings.__getitem__))
        self.stack.enter_context(patch.object(run_fixture.run, 'TaskRun',
            side_effect=AssertionError('Optional checks must not start model work')))
        self.stack.enter_context(patch.object(run_fixture.run.subprocess, 'run',
            side_effect=AssertionError('Real processes are forbidden in this test')))
        original_open = os.open
        def guarded_open(path, *args, **kwargs):
            self.assertNotEqual(Path(os.fsdecode(path)).name, 'auth.json',
                                'Optional checks must not read credentials')
            return original_open(path, *args, **kwargs)
        self.stack.enter_context(patch.object(os, 'open', side_effect=guarded_open))
        original_path_open = Path.open
        def guarded_path_open(path, *args, **kwargs):
            self.assertNotEqual(path.name, 'auth.json', 'Optional checks must not read credentials')
            return original_path_open(path, *args, **kwargs)
        self.stack.enter_context(patch.object(Path, 'open', guarded_path_open))

    def refresh_evidence(self, root, name, cli, config):
        f = self.fixture
        self.assertEqual((root, name, cli, config),
                         (f.root, 'run1', Path('/usr/bin/true'), f.expected))
        report = dict(status=self.report_status, fingerprint='synthetic',
            time_utc='synthetic repeat ' + str(self.diagnostics.call_count), model_requests=0,
            auth_contents_read=False, checks=[dict(name='actual_workspace_native_boundary',
                status=self.report_status, passed=self.report_status == 'passed', details={'cases': [
                    dict(name='history_read', expected='denied', observed='denied'
                         if self.report_status == 'passed' else 'other_error',
                         status=self.report_status, errno=errno.EPERM
                         if self.report_status == 'passed' else errno.ENOENT)]})])
        f.dump('isolation.json', report)
        (f.audit / 'validation.md').write_text(renderer.render(report, f.experiment, markdown=True))
        return report

    def assert_refused_without_diagnostics(self, message):
        f = self.fixture
        evidence = (f.audit / 'isolation.json').read_bytes()
        with self.assertRaisesRegex(ValueError, message):
            check.check(f.settings, emit=lambda text: None)
        self.diagnostics.assert_not_called()
        self.assertEqual((f.audit / 'isolation.json').read_bytes(), evidence)

    def test_stale_evidence_is_not_revalidated(self):
        self.fixture.evidence_valid = False
        self.assert_refused_without_diagnostics('Current fresh')

    def test_changed_policy_is_not_revalidated(self):
        (self.fixture.state / 'config.toml').write_text('changed policy')
        self.assert_refused_without_diagnostics('Isolation configuration changed')

    def test_changed_model_is_not_revalidated(self):
        f = self.fixture
        f.selections['model'] = 'different-model'
        f.dump('launch_settings.json', f.selections)
        self.assert_refused_without_diagnostics('model')

    def test_changed_limit_is_not_revalidated(self):
        self.fixture.dump('monitor_config.json', {'token_target': 1, 'max_seconds': 180})
        self.assert_refused_without_diagnostics('Monitoring configuration changed')

    def test_changed_copied_input_is_not_revalidated(self):
        (self.fixture.workspace / 'inputs/task.md').write_text('unapproved task')
        self.assert_refused_without_diagnostics('copied approved input')

    def test_changed_preparation_bindings_are_not_revalidated(self):
        for field in ('settings_sha256', 'prepare_sha256'):
            with self.subTest(field=field):
                self.fixture.dump('preparation.json', {**self.metadata, field: 'changed'})
                self.assert_refused_without_diagnostics('Preparation or source settings changed')

    def test_changed_source_settings_are_not_revalidated(self):
        f = self.fixture
        f.settings.write_bytes(f.content + b'\n')
        f.selected.content = f.settings.read_bytes()
        self.assert_refused_without_diagnostics('Preparation or source settings changed')

    def test_failed_preparation_is_not_revalidated(self):
        self.fixture.dump('preparation.json', {**self.metadata, 'status': 'preparation_failed'})
        self.assert_refused_without_diagnostics('Prepare the single task successfully')

    def test_previous_task_or_smoke_attempt_is_not_revalidated(self):
        for marker in ('run_STARTED.json', 'smoke_STARTED.json', 'run_report.json', 'usage_status.json'):
            with self.subTest(marker=marker):
                self.fixture.dump(marker, {})
                self.assert_refused_without_diagnostics('already attempted')
                (self.fixture.audit / marker).unlink()

    def test_coordinator_owned_participant_is_not_revalidated(self):
        self.fixture.dump('preparation.json', {**self.metadata, 'launch_managed_by_coordinator': True})
        self.assert_refused_without_diagnostics('coordinator owns this participant')

    def test_ancestor_coordinator_attempt_is_not_revalidated(self):
        details = self.fixture.root / 'run_details'
        participant = details / 'participants/run1'
        (participant / 'audit').mkdir(parents=True)
        (participant / 'audit/preparation.json').write_text(json.dumps(self.metadata))
        (details / 'audit').mkdir()
        (details / 'audit/STARTED.json').write_text('{}')
        self.fixture.selected.experiment = participant
        self.assert_refused_without_diagnostics('coordinator owns this setup')

    def test_concurrent_owner_prevents_diagnostics(self):
        with lock.guard(self.fixture.experiment):
            self.assert_refused_without_diagnostics('already owns this experiment')

    def test_changed_destination_is_refused_before_acquiring_a_lock(self):
        f = self.fixture
        plan = run_fixture.run.preflight(f.settings)
        plan.experiment = f.root / 'different_destination'
        with patch.object(run_fixture.run, 'preflight', return_value=plan), \
                patch.object(lock, 'guard', side_effect=AssertionError('Wrong destination was locked')):
            self.assert_refused_without_diagnostics('Experiment destination changed during inspection')

    def test_source_bytes_changed_before_first_preflight_are_refused_under_guard(self):
        f = self.fixture
        preflight = run_fixture.run.preflight
        def changed_selection(path):
            # A concurrently refreshed setup can pass preflight at the same path.
            # It must still differ from the optional check's initial approval.
            changed = f.content + b'\n'
            f.settings.write_bytes(changed)
            (f.audit / 'approved_settings.json').write_bytes(changed)
            fresh = SimpleNamespace(**vars(f.selected))
            fresh.content = changed
            preparation = SimpleNamespace(__file__=f.preparation.__file__,
                load_plan=lambda *args, **kwargs: fresh)
            return preflight(path, preparation=preparation)
        with patch.object(run_fixture.run, 'preflight', side_effect=changed_selection):
            self.assert_refused_without_diagnostics('Source settings changed during inspection')

    def test_metadata_changed_while_acquiring_guard_prevents_diagnostics(self):
        guard = lock.guard
        @contextlib.contextmanager
        def change_metadata(experiment):
            with guard(experiment):
                self.fixture.dump('preparation.json',
                                  {**self.metadata, 'launch_managed_by_coordinator': True})
                yield
        with patch.object(lock, 'guard', side_effect=change_metadata):
            self.assert_refused_without_diagnostics('Preparation metadata changed during inspection')

    def test_repeat_refreshes_evidence_without_changing_approved_settings(self):
        f = self.fixture
        protected = [f.settings, f.state / 'config.toml', f.audit / 'launch_settings.json',
                     f.audit / 'monitor_config.json', f.audit / 'preparation.json']
        before = {path: path.read_bytes() for path in protected}
        previous = (f.audit / 'isolation.json').read_bytes()
        for repeat in (1, 2):
            messages = []
            self.assertTrue(check.check(f.settings, emit=messages.append))
            current = (f.audit / 'isolation.json').read_bytes()
            self.assertNotEqual(current, previous)
            self.assertEqual(json.loads(current)['fingerprint'], f.selections['isolation_fingerprint'])
            self.assertEqual({path: path.read_bytes() for path in protected}, before)
            self.assertIn('synthetic repeat ' + str(repeat), (f.audit / 'validation.md').read_text())
            self.assertIn('Model calls: 0', messages[0])
            self.assertIn('Credential contents read: NO', messages[0])
            previous = current
        self.assertEqual(self.diagnostics.call_count, 2)
        self.assertFalse((f.audit / 'run_STARTED.json').exists())

    def test_failed_repeat_is_reported_saved_and_returns_nonzero(self):
        self.report_status = 'failed'
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(check.main([str(self.fixture.settings)]), 1)
        self.assertIn('Local isolation check: FAIL', output.getvalue())
        self.assertIn('Model calls: 0', output.getvalue())
        self.assertEqual(json.loads((self.fixture.audit / 'isolation.json').read_text())['status'], 'failed')
        self.assertIn('Local isolation check: FAIL', (self.fixture.audit / 'validation.md').read_text())

    def test_late_binding_failure_never_emits_pass_and_replaces_saved_success(self):
        f = self.fixture
        f.selected.lab.save_audit_json = probe_fixture.lab.save_audit_json
        f.selected.lab.write_private = probe_fixture.lab.write_private
        def mutate_after_success(*args):
            report = self.refresh_evidence(*args)
            (f.state / 'config.toml').write_text('changed while diagnostics completed')
            return report
        self.diagnostics.side_effect = mutate_after_success
        with contextlib.redirect_stdout(io.StringIO()) as output, \
                contextlib.redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(check.main([str(f.settings)]), 1)
        self.assertNotIn('Local isolation check: PASS', output.getvalue() + errors.getvalue())
        self.assertIn('Setup changed during checking', errors.getvalue())
        saved = json.loads((f.audit / 'isolation.json').read_text())
        self.assertEqual(saved['status'], 'failed')
        binding = next(row for row in saved['checks'] if row['name'] == 'repeat_check_bindings')
        self.assertEqual(binding['status'], 'failed')
        self.assertFalse(binding['passed'])
        readable = (f.audit / 'validation.md').read_text()
        self.assertIn('Local isolation check: FAIL', readable)
        self.assertNotIn('Local isolation check: PASS', readable)
        self.assertIn('repeat_check_bindings', readable)
        self.diagnostics.assert_called_once()

    def test_refusal_returns_nonzero_with_actionable_explanation(self):
        self.fixture.evidence_valid = False
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(check.main([str(self.fixture.settings)]), 1)
        self.assertIn('NOT COMPLETED', errors.getvalue())
        self.assertIn('Current fresh passed isolation evidence', errors.getvalue())
        self.assertIn('No model call was made.', errors.getvalue())
        self.diagnostics.assert_not_called()


class ReadableEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.fixture = probe_fixture.IsolationTests('runTest')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def rendered_row(self, report, label, markdown):
        text = renderer.render(report, self.fixture.experiment, markdown=markdown)
        prefix = '| ' + label + ' |' if markdown else label + '  '
        line = next(line for line in text.splitlines() if line.startswith(prefix))
        return [cell.strip() for cell in line.strip('|').split('|')] if markdown else re.split(r' {2,}', line)

    def test_console_and_markdown_preserve_expected_and_actual_access(self):
        def alter(rows, spec, sandboxed):
            if sandboxed:
                next(row for row in rows if row['name'] == 'history_read').update(actual='allowed', errno=None)
        self.fixture.probe_change = alter
        report = self.fixture.validate()
        for markdown in (False, True):
            with self.subTest(markdown=markdown):
                self.assertEqual(self.rendered_row(report, 'Read a fake external chat', markdown),
                    ['Read a fake external chat', 'BLOCKED', 'ALLOWED', 'FAIL'])

    def test_enoent_is_an_error_not_a_successful_block(self):
        def alter(rows, spec, sandboxed):
            if sandboxed:
                next(row for row in rows if row['name'] == 'history_read').update(
                    actual='other_error', errno=errno.ENOENT)
        self.fixture.probe_change = alter
        report = self.fixture.validate()
        for markdown in (False, True):
            self.assertEqual(self.rendered_row(report, 'Read a fake external chat', markdown),
                ['Read a fake external chat', 'BLOCKED', 'ERROR', 'FAIL'])

    def test_missing_native_observation_cannot_look_passed_or_blocked(self):
        def alter(rows, spec, sandboxed):
            if sandboxed:
                rows[:] = [row for row in rows if row['name'] != 'history_read']
        self.fixture.probe_change = alter
        report = self.fixture.validate()
        for markdown in (False, True):
            self.assertEqual(self.rendered_row(report, 'Read a fake external chat', markdown),
                ['Read a fake external chat', 'BLOCKED', 'NOT TESTED', 'NOT TESTED'])

    def test_unreached_native_probes_do_not_display_observed_blocks(self):
        self.fixture.strict_return = 1
        report = self.fixture.validate()
        for markdown in (False, True):
            self.assertEqual(self.rendered_row(report, 'Read a fake external chat', markdown)[2:],
                             ['NOT TESTED', 'NOT TESTED'])
            self.assertEqual(self.rendered_row(report, 'Memory feature', markdown)[2:],
                             ['NOT TESTED', 'NOT TESTED'])

    def test_saved_memory_does_not_substitute_for_effective_memory(self):
        self.fixture.effect_change = lambda config: config['memories'].update(use_memories=True)
        report = self.fixture.validate()
        for markdown in (False, True):
            self.assertEqual(self.rendered_row(report, 'Use personal memory', markdown),
                ['Use personal memory', 'DISABLED', 'ENABLED', 'FAIL'])
            self.assertEqual(self.rendered_row(report, 'Generate personal memory', markdown),
                ['Generate personal memory', 'DISABLED', 'DISABLED', 'PASS'])

    def test_success_retains_hosted_limits_and_exact_configuration_evidence_paths(self):
        report = self.fixture.validate()
        self.assertEqual(report['status'], 'passed')
        settings = self.fixture.base / 'chosen experiment.json'
        for markdown in (False, True):
            text = renderer.render(report, self.fixture.experiment, settings_path=settings, markdown=markdown)
            for relative in ('control/config.toml', 'audit/approved_settings.json',
                             'audit/launch_settings.json', 'audit/monitor_config.json',
                             'audit/isolation.json', 'audit/validation.md'):
                self.assertIn(str(self.fixture.experiment / relative), text)
            self.assertIn(str(settings), text)
            self.assertIn('Hosted checks: NOT TESTED', text)
            self.assertIn('saved settings (Expected) with effective CLI values (Observed)', text)
            self.assertIn('Hidden provider context and memory: NOT VERIFIABLE', text)
            self.assertIn('Model calls: 0', text)
            self.assertIn('Credential contents read: NO', text)
            self.assertIn('Local isolation check: PASS', text)


if __name__ == '__main__':
    unittest.main()
