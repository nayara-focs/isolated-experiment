"""Offline only: synthetic filesystem and in-memory app-server/native receipts."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

STAGE = Path(__file__).resolve().parents[1]
INSTALLED = Path(os.environ.get('ISOLATED_EXPERIMENT_SCRIPTS', str(STAGE / 'scripts')))


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


run = load(STAGE / 'scripts/run.py', 'general_run_target')
smoke = load(INSTALLED / 'smoke.py', 'general_run_smoke')
monitor = load(INSTALLED / 'monitor.py', 'general_run_monitor')
compatibility = load(INSTALLED / 'compatibility.py', 'general_run_compatibility')
settings_io = load(INSTALLED / 'configure_run.py', 'general_run_settings')
fixtures = load(INSTALLED.parent / 'tests/test_smoke.py', 'general_run_offline_fixtures')


class FakeServer(fixtures.FakeServer):
    def receive(self, timeout=.05):
        if getattr(self, 'flush_deferred', False):
            self.native(self.deferred_receipt)
            self.flush_deferred = False
        event = super().receive(timeout)
        if self.scenario == 'app_ahead' and event and event.get('method') == 'thread/tokenUsage/updated':
            self.flush_deferred = True
        return event

    def call(self, method, params, callback, guard):
        if method == 'environment/status':
            guard()
            self.calls.append((method, params))
            return {'status': 'pending' if self.scenario == 'local_environment_unready' else 'ready'}
        if method == 'environment/info':
            guard()
            self.calls.append((method, params))
            return {'cwd': ('file:///unapproved' if self.scenario == 'local_environment_wrong_cwd' else
                            self.plan.workspace.as_uri()), 'shell': {'name': 'zsh', 'path': '/bin/zsh'}}
        if method == 'thread/start':
            response = super().call(method, params, callback, guard)
            response['runtimeWorkspaceRoots'] = params['runtimeWorkspaceRoots']
            response['thread']['environments'] = params['environments']
            if self.scenario == 'local_environment_disabled':
                response['thread']['environments'] = []
            if self.scenario == 'local_environment_remote':
                response['thread']['environments'] = [{'environmentId': 'remote', 'cwd': str(self.plan.workspace),
                    'runtimeWorkspaceRoots': [str(self.plan.workspace)]}]
            if self.scenario == 'local_environment_widened':
                response['runtimeWorkspaceRoots'] = [str(self.plan.workspace), '/']
            return response
        if method != 'turn/start':
            return super().call(method, params, callback, guard)
        guard()
        self.calls.append((method, params))
        self.turn_number += 1
        turn = 'turn1'
        declaration = fixtures.declaration_fixture()
        if self.scenario in ('web', 'web_forbidden'):
            declaration = fixtures.declaration_fixture('offline_reviewed_0.172.0')
            declaration['tools'][0]['tools'][0]['description'] += '\ndeclare const tools: { web__run(args: {}): Promise<unknown>; };'
        if self.scenario == 'changed_declaration':
            declaration['tools'][0]['tools'][0]['name'] = 'unreviewed'
        if self.scenario != 'missing_declaration':
            self.native({'type': 'response_item', 'payload': declaration})
        self.native({'type': 'turn_context', 'payload': {
            'model': 'gpt-6-luna', 'effort': 'high' if self.scenario == 'runtime_effort' else 'low',
            'multi_agent_version': 'disabled', 'cwd': str(self.plan.workspace),
            'approval_policy': 'never', 'active_permission_profile': {'id': 'experiment'}, 'turn_id': turn}})
        if self.scenario == 'bad_native_call':
            self.native({'type': 'response_item', 'payload': {
                'type': 'function_call', 'name': 'functions.request_user_input', 'call_id': 'forbidden'}})
        if self.scenario in ('web', 'web_forbidden'):
            self.native({'type': 'response_item', 'payload': {'type': 'web_search_call', 'id': 'search1'}})
            self.events.append({'method': 'item/completed', 'params': {'threadId': 'thread1', 'turnId': turn,
                'item': {'type': 'webSearch', 'id': 'search1'}}})
        self.native({'type': 'response_item', 'payload': {'type': 'custom_tool_call',
            'name': 'exec', 'call_id': 'tool1', 'input': 'await tools.exec_command({cmd:"pwd"})'}})
        if self.scenario != 'missing_tool_output':
            self.native({'type': 'response_item', 'payload': {
                'type': 'custom_tool_call_output', 'call_id': 'tool1', 'output': 'synthetic'}})
        command = {'id': 'command1', 'type': 'commandExecution', 'status': 'completed'}
        if self.scenario == 'forbidden_item':
            command['type'] = 'mcpToolCall'
        self.events.append({'method': 'item/completed', 'params': {
            'threadId': 'thread1', 'turnId': turn, 'item': command}})
        usage = fixtures.counters(100)
        total = {k: v * 2 for k, v in usage.items()}
        rows = []
        for n in (1, 2):
            rows.append({'type': 'token_usage_record', 'payload': {
                'thread_id': 'thread1', 'session_id': 'native1', 'turn_id': turn,
                'response_id': 'response' + str(n), 'usage': usage,
                'turn_token_usage': {k: v * n for k, v in usage.items()},
                'thread_token_usage': {k: v * n for k, v in usage.items()}}})
        if self.scenario == 'out_of_order':
            rows.reverse()
        if self.scenario == 'missing_receipt':
            rows = rows[:1]
        if self.scenario == 'app_ahead':
            self.deferred_receipt = rows.pop()
        if self.scenario == 'malformed_receipt':
            rows[0]['payload']['usage']['input_tokens'] = -1
        for row in rows:
            self.native(row)
        if self.scenario == 'notification_mismatch':
            total = fixtures.counters(250)
        if self.scenario != 'missing_notification':
            self.events.append({'method': 'thread/tokenUsage/updated', 'params': {
                'threadId': 'thread1', 'turnId': turn,
                'tokenUsage': {'last': fixtures.camel(usage), 'total': fixtures.camel(total)}}})
        if self.scenario == 'interactive_rpc':
            self.events.append({'id': 999, 'method': 'item/commandExecution/requestApproval', 'params': {}})
        if self.scenario == 'transport_error':
            self.events.append({'transport_error': True})
        if self.scenario == 'explicit_error':
            self.events.append({'method': 'error', 'params': {'message': 'synthetic'}})
        if self.scenario == 'input_mutation':
            (self.plan.workspace / 'inputs/task.md').write_text('changed by synthetic participant')
        (self.plan.workspace / 'outputs/report.md').write_text('Saved draft from synthetic tools.')
        item = {'id': 'reply1', 'type': 'agentMessage', 'phase': 'final_answer',
                'text': 'Report saved at outputs/report.md.'}
        if self.scenario == 'no_final':
            item['phase'] = 'commentary'
        self.events.extend([
            {'method': 'item/completed', 'params': {'threadId': 'thread1', 'turnId': turn, 'item': item}},
            {'method': 'turn/completed', 'params': {'threadId': 'thread1',
                'turn': {'id': turn, 'status': 'completed', 'items': [command, item]}}}])
        return {'turn': {'id': turn}}


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        audit, state, workspace = [self.root / n for n in ('audit', 'control', 'workspace')]
        for path in (audit, state, workspace, workspace / 'inputs', workspace / 'outputs'):
            path.mkdir()
        task = workspace / 'inputs/task.md'
        task.write_text('# Task\nExplain the supplied table.\n')
        self.plan = SimpleNamespace(audit=audit, state=state, workspace=workspace,
            hashes={str(task): run.digest(task.read_bytes())}, task=task.read_text(), input_names=['task.md'],
            selections={'model': 'gpt-6-luna', 'reasoning': 'low'}, web_enabled=False,
            limits={'token_target': 25000, 'max_seconds': 180}, io=settings_io,
            expected='forced_login_method = "chatgpt"\nweb_search = "disabled"\n',
            lab=SimpleNamespace(load_helper=lambda name: {'monitor': monitor,
                'compatibility': compatibility}[name], write_bytes_private=self.write_private))
        self.guards = [patch.object(run.subprocess, 'Popen', side_effect=AssertionError('Real subprocess forbidden')),
                       patch.object(smoke.subprocess, 'Popen', side_effect=AssertionError('Real subprocess forbidden'))]
        for guard in self.guards:
            guard.start()

    def tearDown(self):
        for guard in reversed(self.guards):
            guard.stop()
        self.tmp.cleanup()

    def write_private(self, path, data):
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), 'wb') as out:
            out.write(data)

    def run_fake(self, scenario='ok'):
        server = FakeServer(self.plan, scenario)
        controller = run.TaskRun(self.plan, transport_factory=lambda p: server, clock=fixtures.Clock(),
                                 emit=lambda message: None, smoke=smoke)
        return controller.execute(), server

    def test_one_turn_multiple_responses_and_tools_reconcile(self):
        report, server = self.run_fake()
        self.assertEqual(report['status'], 'completed', report)
        self.assertEqual(report['task_turns_attempted'], 1)
        self.assertEqual(report['completed_response_receipts'], 2)
        self.assertEqual(report['monitor']['recorded_tokens'], 202)
        self.assertTrue(server.closed)
        turns = [p for m, p in server.calls if m == 'turn/start']
        self.assertEqual(len(turns), 1)
        self.assertEqual(turns[0]['environments'], run.local_environments(self.plan))
        self.assertEqual(turns[0]['runtimeWorkspaceRoots'], [str(self.plan.workspace)])
        self.assertTrue(turns[0]['input'][0]['text'].startswith(self.plan.task))
        self.assertIn('25000', turns[0]['input'][0]['text'])
        self.assertIn('usage_status.json', turns[0]['input'][0]['text'])
        self.assertEqual((self.plan.audit / 'final_response.md').read_text(), 'Report saved at outputs/report.md.')
        self.assertEqual((self.plan.workspace / 'outputs/report.md').read_text(), 'Saved draft from synthetic tools.')

    def test_public_status_is_sanitized_and_private_evidence_saved(self):
        report, _ = self.run_fake()
        public = json.loads((self.plan.workspace / 'usage_status.json').read_text())
        self.assertNotIn('thread_id', public)
        self.assertNotIn('response_receipts', public)
        self.assertEqual(public['remaining_tokens'], 24798)
        self.assertEqual(json.loads((self.plan.audit / 'usage_status.json').read_text()), report['monitor'])
        for name in ('run_STARTED.json', 'usage_status.json', 'run_report.json', 'final_response.md'):
            self.assertEqual((self.plan.audit / name).stat().st_mode & 0o777, 0o600)

    def test_single_attempt_is_exclusive(self):
        self.run_fake()
        with self.assertRaises(FileExistsError):
            self.run_fake()

    def test_web_only_when_explicitly_approved(self):
        self.plan.web_enabled = True
        self.plan.expected = self.plan.expected.replace('disabled', 'live')
        report, _ = self.run_fake('web')
        self.assertEqual(report['status'], 'completed', report)

    def test_budget_stop_preserves_draft_and_uncertainty(self):
        self.plan.limits['token_target'] = 150
        report, server = self.run_fake()
        self.assertNotEqual(report['status'], 'completed')
        self.assertIn('token_target', report['monitor']['stop_reasons'])
        self.assertEqual(server.turn_number, 1)
        self.assertTrue((self.plan.workspace / 'outputs/report.md').exists())
        self.assertFalse(report['monitor']['usage_complete_for_billing'])

    def test_cumulative_notification_ahead_of_receipts_reconciles(self):
        report, _ = self.run_fake('app_ahead')
        self.assertEqual(report['status'], 'completed', report)
        self.assertEqual(report['completed_response_receipts'], 2)

    def test_ahead_notification_stops_before_next_iteration_receipt(self):
        self.plan.limits['token_target'] = 150
        report, _ = self.run_fake('app_ahead')
        self.assertEqual(report['status'], 'stopped')
        self.assertEqual(report['monitor']['recorded_tokens'], 101)
        self.assertEqual(report['monitor']['guarded_tokens'], 202)
        self.assertEqual(report['monitor']['accounting_status'], 'uncertain')

    def test_time_limit_includes_startup(self):
        self.plan.limits['max_seconds'] = .01
        report, server = self.run_fake()
        self.assertNotEqual(report['status'], 'completed')
        self.assertEqual(server.turn_number, 0)
        self.assertIn('time_limit', report['monitor']['stop_reasons'])

    def test_missing_receipt_keeps_final_response_but_not_success(self):
        report, _ = self.run_fake('missing_receipt')
        self.assertNotEqual(report['status'], 'completed')
        self.assertEqual(report['monitor']['accounting_status'], 'uncertain')
        self.assertTrue(report['final_response_saved'])
        self.assertTrue((self.plan.audit / 'final_response.md').is_file())

    def test_failures_do_not_retry_or_claim_completed(self):
        scenarios = ('config_mismatch', 'api_account', 'model_missing', 'model_resolved_wrong', 'path_escape',
            'runtime_effort', 'changed_declaration', 'missing_declaration', 'bad_native_call', 'web_forbidden',
            'forbidden_item', 'missing_notification', 'missing_tool_output', 'notification_mismatch',
            'malformed_receipt', 'out_of_order', 'interactive_rpc', 'transport_error', 'explicit_error',
            'input_mutation', 'no_final', 'late_unexpected_turn', 'local_environment_unready',
            'local_environment_wrong_cwd', 'local_environment_disabled', 'local_environment_remote',
            'local_environment_widened')
        for scenario in scenarios:
            with self.subTest(scenario=scenario):
                # Each scenario gets a wholly new fixture, never a reused run.
                other = RunTests(methodName='runTest')
                other.setUp()
                try:
                    report, server = other.run_fake(scenario)
                    self.assertNotEqual(report['status'], 'completed', report)
                    self.assertLessEqual(server.turn_number, 1)
                finally:
                    other.tearDown()

    def test_preview_never_starts_transport(self):
        self.plan.experiment = self.root
        with patch.object(run, 'preflight', return_value=self.plan), patch.object(run, 'TaskRun',
                side_effect=AssertionError('Preview tried to launch')), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(run.main(['experiment.json']), 0)
        self.assertEqual(json.loads(output.getvalue())['model_requests'], 0)

    def test_read_refuses_symlink_and_oversize_files(self):
        alias = self.root / 'alias'
        alias.symlink_to(self.plan.workspace / 'inputs/task.md')
        with self.assertRaises(ValueError):
            run.safe_bytes(alias)

    def test_approved_input_digest_has_no_new_size_cap(self):
        large = self.root / 'large.pdf'
        block = b'x' * 1024 * 1024
        expected = hashlib.sha256()
        with large.open('wb') as stream:
            for _ in range(17):
                stream.write(block)
                expected.update(block)
        self.assertEqual(run.file_digest(large), expected.hexdigest())

    def test_public_status_redirection_keeps_private_report_and_target(self):
        target = self.root / 'do-not-write'
        target.write_text('unchanged')
        def replace_and_fail(plan):
            public = plan.workspace / 'usage_status.json'
            public.unlink()
            public.symlink_to(target)
            raise ValueError('Synthetic participant replacement')
        controller = run.TaskRun(self.plan, transport_factory=replace_and_fail, clock=fixtures.Clock(),
                                 emit=lambda message: None, smoke=smoke)
        report = controller.execute()
        self.assertEqual(report['status'], 'failed')
        self.assertIn('public_status_error', report)
        self.assertEqual(target.read_text(), 'unchanged')
        self.assertTrue((self.plan.audit / 'run_report.json').is_file())

    def test_agent_cannot_replace_existing_final_response(self):
        existing = self.plan.audit / 'final_response.md'
        existing.write_text('operator evidence')
        report, _ = self.run_fake()
        self.assertEqual(report['status'], 'failed')
        self.assertEqual(existing.read_text(), 'operator evidence')
        self.assertFalse(report['final_response_saved'])


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.experiment = self.root / 'run1'
        self.workspace, self.state, self.audit = [self.experiment / n for n in ('workspace', 'control', 'audit')]
        for path in (self.experiment, self.workspace, self.state, self.audit, self.workspace / 'inputs'):
            path.mkdir()
        self.task = self.root / 'task.md'
        self.task.write_text('An arbitrary approved task.\n')
        self.spec = dict(schema_version=1, name='run1', destination=str(self.root), task=str(self.task),
            inputs=[], web=False, model='gpt-6-luna', reasoning='low', token_target=25000, max_seconds=180)
        self.settings = self.root / 'experiment.json'
        self.settings.write_text(json.dumps(self.spec))
        self.content = self.settings.read_bytes()
        self.record = dict(role='task', source=str(self.task), destination='workspace/inputs/task.md',
            sha256=run.file_digest(self.task), size_bytes=self.task.stat().st_size)
        (self.workspace / 'inputs/task.md').write_bytes(self.task.read_bytes())
        self.expected = 'forced_login_method = "chatgpt"\nweb_search = "disabled"\n'
        (self.state / 'config.toml').write_text(self.expected)
        (self.audit / 'approved_settings.json').write_bytes(self.content)
        self.dump('setup.json', {'auth_mode': 'chatgpt', 'web_enabled': False, 'inputs': [self.record]})
        self.dump('isolation.json', {'status': 'passed', 'fingerprint': 'synthetic'})
        self.dump('monitor_config.json', {'token_target': 25000, 'max_seconds': 180})
        self.selections = dict(schema_version=1, status='configured_not_started', auth_mode='chatgpt',
            api_fallback=False, token_limit_is_hard=False, research_started=False, research_launch_allowed=False,
            isolation_fingerprint='synthetic', configuration_writer_sha256=run.file_digest(Path(settings_io.__file__)),
            monitor_config_sha256=run.file_digest(self.audit / 'monitor_config.json'),
            model='gpt-6-luna', reasoning='low', token_target=25000, max_seconds=180)
        self.dump('launch_settings.json', self.selections)
        self.evidence_valid = True
        helpers = {name: load(INSTALLED / (name + '.py'), 'preflight_' + name)
                   for name in ('monitor', 'isolation', 'compatibility', 'smoke')}
        helpers['isolation'].evidence_current = lambda *args, **kwargs: self.evidence_valid
        lab = SimpleNamespace(__file__=str(INSTALLED / 'lab.py'),
            configuration=lambda *args: self.expected,
            configuration_form=lambda actual, expected: 'canonical' if actual == expected else None,
            recorded_cli=lambda *args, **kwargs: Path('/usr/bin/true'),
            load_helper=lambda name: helpers[name],
            load_monitor_settings=lambda experiment: dict(token_target=25000, max_seconds=180))
        self.selected = SimpleNamespace(lab=lab, configuration=settings_io, spec=self.spec,
            path=self.settings, content=self.content, root=self.root, workspace=self.workspace, state=self.state,
            experiment=self.experiment, cli_value=None,
            materials=[{'record': self.record, 'content': self.task.read_bytes()}])
        def select(path, *, require_new):
            self.assertFalse(require_new)
            return self.selected
        self.preparation = SimpleNamespace(__file__=str(INSTALLED / 'prepare.py'), load_plan=select)
        self.guard = patch.object(run.subprocess, 'Popen', side_effect=AssertionError('No process allowed'))
        self.guard.start()

    def tearDown(self):
        self.guard.stop()
        self.tmp.cleanup()

    def dump(self, name, value):
        (self.audit / name).write_text(json.dumps(value))

    def test_fresh_exact_bindings_are_read_only_and_auth_is_not_read(self):
        original = settings_io.read_record
        def checked(path):
            self.assertNotEqual(Path(path).name, 'auth.json')
            return original(path)
        before = {str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        with patch.object(settings_io, 'read_record', side_effect=checked):
            result = run.preflight(self.settings, preparation=self.preparation)
        self.assertEqual(result.task, self.task.read_text())
        self.assertFalse(result.web_enabled)
        after = {str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(before, after)

    def test_stale_evidence_refuses(self):
        self.evidence_valid = False
        with self.assertRaisesRegex(ValueError, 'Current fresh'):
            run.preflight(self.settings, preparation=self.preparation)

    def test_changed_copied_input_refuses(self):
        (self.workspace / 'inputs/task.md').write_text('changed')
        with self.assertRaisesRegex(ValueError, 'copied approved input'):
            run.preflight(self.settings, preparation=self.preparation)

    def test_changed_settings_snapshot_refuses(self):
        (self.audit / 'approved_settings.json').write_text('{}')
        with self.assertRaisesRegex(ValueError, 'differs from the prepared'):
            run.preflight(self.settings, preparation=self.preparation)

    def test_changed_selected_model_refuses(self):
        self.selections['model'] = 'other-model'
        self.dump('launch_settings.json', self.selections)
        with self.assertRaisesRegex(ValueError, 'model'):
            run.preflight(self.settings, preparation=self.preparation)

    def test_changed_policy_refuses(self):
        (self.state / 'config.toml').write_text('approval_policy = "never"\n')
        with self.assertRaisesRegex(ValueError, 'Isolation configuration changed'):
            run.preflight(self.settings, preparation=self.preparation)

    def test_prior_attempt_refuses(self):
        self.dump('run_STARTED.json', {})
        with self.assertRaisesRegex(ValueError, 'already attempted'):
            run.preflight(self.settings, preparation=self.preparation)

    def test_copied_input_symlink_refuses(self):
        copied = self.workspace / 'inputs/task.md'
        copied.unlink()
        copied.symlink_to(self.task)
        with self.assertRaisesRegex(ValueError, 'redirected'):
            run.preflight(self.settings, preparation=self.preparation)


if __name__ == '__main__':
    unittest.main()
