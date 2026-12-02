"""All scenarios use synthetic files and an in-memory fake app server."""
import importlib.util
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


smoke = load(STAGE / 'scripts/smoke.py', 'smoke_test_target')
monitor = load(INSTALLED / 'monitor.py', 'smoke_test_monitor')
compatibility = load(INSTALLED / 'compatibility.py', 'smoke_test_compatibility')
settings_io = load(INSTALLED / 'configure_run.py', 'smoke_test_settings')


class Clock:
    def __init__(self):
        self.now = 0

    def __call__(self):
        self.now += .01
        return self.now


def counters(n):
    return dict(input_tokens=n, cached_input_tokens=0, output_tokens=1,
                reasoning_output_tokens=0, total_tokens=n + 1)


def camel(value):
    return dict(zip(monitor.CAMEL, [value[key] for key in monitor.KEYS]))


def declaration_fixture(profile='live_smoke_reviewed_0.172.0'):
    outer, nested = smoke.DECLARATION_PROFILES[profile]
    namespaces = []
    for namespace in ('functions', 'clock'):
        tools = []
        for full_name in sorted(name for name in outer if name.startswith(namespace + '.')):
            name = full_name.split('.', 1)[1]
            if full_name == 'functions.exec':
                tool = {'type': 'custom', 'name': name,
                    'description': '\n'.join('declare const tools: { ' + n + '(args: {}): Promise<unknown>; };' for n in sorted(nested)),
                    'format': {'type': 'grammar', 'syntax': 'lark', 'definition': 'start: /.+/'}}
            else:
                tool = {'type': 'function', 'name': name, 'description': 'Synthetic declaration.',
                    'parameters': {'type': 'object', 'properties': {}}, 'strict': False}
            tools.append(tool)
        namespaces.append({'type': 'namespace', 'name': namespace, 'description': '', 'tools': tools})
    return {'type': 'additional_tools', 'id': 'synthetic-declaration', 'role': 'developer', 'tools': namespaces}


class FakeServer:
    def __init__(self, plan, scenario='ok'):
        self.plan, self.scenario = plan, scenario
        self.events, self.calls, self.turn_number = [], [], 0
        self.closed = False
        self.path = plan.state / 'sessions/synthetic.jsonl'

    def send(self, value):
        pass

    def receive(self, timeout=.05):
        return self.events.pop(0) if self.events else None

    def native(self, row):
        with self.path.open('a') as handle:
            handle.write(json.dumps(row) + '\n')

    def call(self, method, params, callback, guard):
        guard()
        self.calls.append((method, params))
        if method == 'initialize':
            return {}
        if method == 'config/read':
            config = compatibility.parse_policy(self.plan.expected)
            config.update(model='gpt-6-luna', model_reasoning_effort='low', service_tier='default')
            if self.scenario == 'config_mismatch':
                config['web_search'] = 'live'
            return {'config': config}
        if method == 'account/read':
            return {'account': {'type': 'apiKey' if self.scenario == 'api_account' else 'chatgpt'}}
        if method == 'model/list':
            return {'data': [{'model': 'different' if self.scenario == 'model_missing' else 'gpt-6-luna',
                 'supportedReasoningEfforts': [{'reasoningEffort': 'low'}]}], 'nextCursor': None}
        if method == 'thread/start':
            self.path.parent.mkdir()
            self.native({'type': 'session_meta', 'payload': {'id': 'thread1', 'cwd': str(self.plan.workspace)}})
            result = {'model': 'gpt-6-luna', 'reasoningEffort': 'low', 'modelProvider': 'openai',
                'serviceTier': 'default', 'approvalPolicy': 'never', 'cwd': str(self.plan.workspace),
                'activePermissionProfile': {'id': 'experiment'}, 'instructionSources': [],
                'thread': {'id': 'thread1', 'path': str(self.path), 'ephemeral': False, 'turns': []}}
            if self.scenario == 'model_resolved_wrong':
                result['model'] = 'different'
            if self.scenario == 'path_escape':
                result['thread']['path'] = '/tmp/unrelated.jsonl'
            return result
        if method == 'turn/start':
            self.turn_number += 1
            n, turn = self.turn_number, 'turn' + str(self.turn_number)
            declaration = declaration_fixture()
            if self.scenario == 'changed_declaration':
                declaration['tools'][0]['tools'][0]['name'] = 'unreviewed'
            if self.scenario == 'malformed_declaration':
                declaration['role'] = 'assistant'
            if self.scenario != 'missing_declaration':
                self.native({'type': 'response_item', 'payload': declaration})
            if self.scenario == 'native_tool_call':
                self.native({'type': 'response_item', 'payload': {
                    'type': 'custom_tool_call', 'name': 'functions.exec', 'input': 'text(1)'}})
            self.native({'type': 'turn_context', 'payload': {
                'model': 'gpt-6-luna', 'effort': 'high' if self.scenario == 'runtime_effort' else 'low',
                'multi_agent_version': 'disabled', 'cwd': str(self.plan.workspace),
                'approval_policy': 'never', 'active_permission_profile': {'id': 'experiment'},
                'turn_id': turn}})
            usage = counters(100)
            total = {key: value * n for key, value in usage.items()}
            if self.scenario != 'missing_receipt':
                self.native({'type': 'token_usage_record', 'payload': {
                    'thread_id': 'thread1', 'session_id': 'native1', 'turn_id': turn,
                    'response_id': 'response' + str(n), 'usage': usage,
                    'turn_token_usage': usage, 'thread_token_usage': total}})
            if self.scenario == 'notification_mismatch':
                total = counters(102)
            if self.scenario != 'missing_notification':
                self.events.append({'method': 'thread/tokenUsage/updated', 'params': {
                    'threadId': 'thread1', 'turnId': turn,
                    'tokenUsage': {'last': camel(usage), 'total': camel(total)}}})
            item = {'id': 'reply' + str(n), 'type': 'agentMessage', 'phase': 'final_answer',
                    'text': 'SMOKE_' + str(n) + '_OK'}
            if self.scenario == 'wrong_answer':
                item['text'] = 'Something else'
            if self.scenario == 'tool_event':
                item = {'id': 'tool1', 'type': 'commandExecution'}
            self.events.extend([
                {'method': 'item/completed', 'params': {'threadId': 'thread1', 'turnId': turn, 'item': item}},
                {'method': 'turn/completed', 'params': {'threadId': 'thread1',
                    'turn': {'id': turn, 'status': 'completed', 'items': [item]}}}])
            return {'turn': {'id': turn}}
        raise AssertionError('Unexpected RPC ' + method)

    def close(self):
        if self.scenario == 'late_unexpected_turn':
            usage, total = counters(100), {key: value * 3 for key, value in counters(100).items()}
            self.native({'type': 'token_usage_record', 'payload': {
                'thread_id': 'thread1', 'session_id': 'native1', 'turn_id': 'unexpected_turn',
                'response_id': 'unexpected_response', 'usage': usage,
                'turn_token_usage': usage, 'thread_token_usage': total}})
        self.closed = True
        return 0


class SmokeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.audit = self.root / 'audit'
        self.audit.mkdir()
        state = self.root / 'control'
        state.mkdir()
        workspace = self.root / 'workspace'
        workspace.mkdir()
        self.plan = SimpleNamespace(audit=self.audit, state=state, workspace=workspace,
            hashes={}, task=smoke.SMOKE_TASK, selections={'model': 'gpt-6-luna', 'reasoning': 'low'},
            limits={'token_target': 25000, 'max_seconds': 180}, io=settings_io,
            expected='forced_login_method = "chatgpt"\nweb_search = "disabled"\n',
            lab=SimpleNamespace(load_helper=lambda name: {'monitor': monitor,
                'compatibility': compatibility}[name]))
        self.process_guard = patch.object(smoke.subprocess, 'Popen', side_effect=AssertionError('Real process forbidden'))
        self.process_guard.start()

    def tearDown(self):
        self.process_guard.stop()
        self.tmp.cleanup()

    def run_fake(self, scenario='ok'):
        server = FakeServer(self.plan, scenario)
        controller = smoke.Smoke(self.plan, transport_factory=lambda plan: server,
                                 clock=Clock(), emit=lambda message: None)
        return controller.execute(), server

    def test_two_turns_reconcile_no_double_count(self):
        result, server = self.run_fake()
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['model_requests_attempted'], 2)
        self.assertEqual(result['monitor']['recorded_tokens'], 202)
        self.assertEqual(result['monitor']['receipt_count'], 2)
        self.assertTrue(server.closed)
        self.assertFalse(result['research_launch_allowed'])
        self.assertEqual(result['native_tool_declaration']['profile'], 'live_smoke_reviewed_0.172.0')
        turns = [params for method, params in server.calls if method == 'turn/start']
        self.assertIn('CHECK_1', turns[0]['input'][0]['text'])
        self.assertIn('Current request: CHECK_2', turns[1]['input'][0]['text'])
        self.assertIn('24899 tokens', turns[1]['input'][0]['text'])
        self.assertEqual(turns[0]['effort'], 'low')

    def test_exact_known_declaration_profiles(self):
        for profile in smoke.DECLARATION_PROFILES:
            self.assertEqual(smoke.validate_tool_declaration(declaration_fixture(profile))['profile'], profile)

    def test_mixed_and_unknown_declaration_inventories_rejected(self):
        for variant in ('extra_outer', 'extra_nested', 'mixed_profiles', 'missing_namespace', 'duplicate_namespace'):
            with self.subTest(variant=variant):
                d = declaration_fixture()
                if variant == 'extra_outer':
                    d['tools'][0]['tools'].append({'type': 'function', 'name': 'unreviewed',
                        'description': '', 'parameters': {}, 'strict': False})
                elif variant == 'extra_nested':
                    d['tools'][0]['tools'][0]['description'] += '\ndeclare const tools: { unreviewed('
                elif variant == 'mixed_profiles':
                    d['tools'][0]['tools'].append({'type': 'function', 'name': 'send_message_to_user_async',
                        'description': '', 'parameters': {}, 'strict': False})
                elif variant == 'missing_namespace':
                    d['tools'].pop()
                else:
                    d['tools'].append(d['tools'][0])
                with self.assertRaises(ValueError):
                    smoke.validate_tool_declaration(d)

    def test_malformed_declaration_shapes_rejected(self):
        for variant in ('role', 'namespace_type', 'tools_not_list', 'wrong_exec_type', 'wrong_function_type', 'duplicate_nested'):
            with self.subTest(variant=variant):
                d = declaration_fixture()
                if variant == 'role': d['role'] = 'assistant'
                elif variant == 'namespace_type': d['tools'][0]['type'] = 'function'
                elif variant == 'tools_not_list': d['tools'] = {}
                elif variant == 'wrong_exec_type': d['tools'][0]['tools'][0]['type'] = 'function'
                elif variant == 'wrong_function_type': d['tools'][1]['tools'][0]['type'] = 'custom'
                else: d['tools'][0]['tools'][0]['description'] += '\ndeclare const tools: { apply_patch('
                with self.assertRaises(ValueError): smoke.validate_tool_declaration(d)

    def test_real_call_types_still_rejected(self):
        controller = smoke.Smoke(self.plan, transport_factory=lambda _: None, clock=Clock())
        for kind in ('function_call', 'custom_tool_call', 'function_call_output', 'custom_tool_call_output',
                     'web_search_call', 'computer_call', 'unreviewed_response'):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                controller.native([{'type': 'response_item', 'payload': {'type': kind, 'name': 'functions.exec'}}])

    def test_declaration_change_within_session_rejected(self):
        controller = smoke.Smoke(self.plan, transport_factory=lambda _: None, clock=Clock())
        controller.native([{'type': 'response_item', 'payload': declaration_fixture()}])
        with self.assertRaises(ValueError):
            controller.native([{'type': 'response_item', 'payload': declaration_fixture('offline_reviewed_0.172.0')}])

    def test_exclusive_attempt_never_restarts(self):
        self.run_fake()
        with self.assertRaises(FileExistsError):
            self.run_fake()

    def test_private_report(self):
        self.run_fake()
        for name in ('smoke_STARTED.json', 'smoke_monitor.json', 'usage_status.json', 'smoke_report.json'):
            self.assertEqual((self.audit / name).stat().st_mode & 0o777, 0o600)

    def test_standard_monitor_status_is_current(self):
        result, _ = self.run_fake()
        self.assertEqual(json.loads((self.audit / 'usage_status.json').read_text()), result['monitor'])

    def test_unexpected_final_drain_receipt_invalidates_success(self):
        result, _ = self.run_fake('late_unexpected_turn')
        self.assertEqual(result['model_requests_attempted'], 2)
        self.assertEqual(result['status'], 'failed')

    def test_pre_model_checks_no_turn(self):
        for scenario in ('config_mismatch', 'api_account', 'model_missing', 'model_resolved_wrong', 'path_escape'):
            with self.subTest(scenario=scenario):
                self.tearDown(); self.setUp()
                result, server = self.run_fake(scenario)
                self.assertEqual(result['status'], 'failed')
                self.assertEqual(result['model_requests_attempted'], 0)
                self.assertTrue(server.closed)

    def test_no_second_request_on_any_first_turn_problem(self):
        for scenario in ('missing_receipt', 'missing_notification', 'notification_mismatch',
                         'wrong_answer', 'tool_event', 'runtime_effort', 'changed_declaration',
                         'malformed_declaration', 'missing_declaration', 'native_tool_call'):
            with self.subTest(scenario=scenario):
                self.tearDown(); self.setUp()
                result, server = self.run_fake(scenario)
                self.assertEqual(result['status'], 'failed')
                self.assertEqual(result['model_requests_attempted'], 1)
                self.assertTrue(server.closed)

    def test_token_limit_prevents_second_request(self):
        self.plan.limits['token_target'] = 100
        result, server = self.run_fake()
        self.assertEqual(result['model_requests_attempted'], 1)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('token_target', result['monitor']['stop_reasons'])

    def test_time_limit_prevents_second_request(self):
        self.plan.limits['max_seconds'] = .05
        result, server = self.run_fake()
        self.assertEqual(result['status'], 'failed')
        self.assertIn('time_limit', result['monitor']['stop_reasons'])
        self.assertLess(result['model_requests_attempted'], 2)

    def test_unlisted_reasoning_rejected(self):
        with self.assertRaises(ValueError):
            smoke.verify_model([{'model': 'x', 'supportedReasoningEfforts': [{'reasoningEffort': 'low'}]}], 'x', 'high')

    def test_receipt_path_symlink_rejected(self):
        outside = self.root / 'elsewhere'
        outside.mkdir()
        (self.plan.state / 'sessions').symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            smoke.receipt_path(str(self.plan.state / 'sessions/x.jsonl'), self.plan.state)

    def test_changed_input_fails_before_launch(self):
        sample = self.root / 'task.md'
        sample.write_text('initial')
        self.plan.hashes = {str(sample): smoke.sha(sample)}
        sample.write_text('changed')
        result, server = self.run_fake()
        self.assertEqual(result['status'], 'failed')
        self.assertFalse(server.calls)

    def test_cli_preview_never_executes_controller(self):
        with patch.object(smoke, 'preflight', return_value=self.plan), \
             patch.object(smoke, 'Smoke', side_effect=AssertionError('No live controller')), \
             patch('builtins.print'):
            self.assertEqual(smoke.main(['--root', str(self.root), 'synthetic']), 0)

    def test_preflight_bindings_and_no_setup_writes(self):
        run = 'prepared'
        experiment = self.root / run
        audit, state, workspace = experiment / 'audit', experiment / 'control', experiment / 'workspace'
        audit.mkdir(parents=True); state.mkdir(); (workspace / 'inputs').mkdir(parents=True)
        (workspace / 'inputs/task.md').write_text(smoke.SMOKE_TASK)
        (state / 'config.toml').write_text(self.plan.expected)
        cli = experiment / 'synthetic_cli'
        cli.write_text('not executable')
        def record(name, value):
            (audit / name).write_text(json.dumps(value))
        record('setup.json', {'auth_mode': 'chatgpt', 'web_enabled': False})
        fingerprint = {'example': 'synthetic'}
        record('isolation.json', {'status': 'passed', 'fingerprint': fingerprint})
        limits = {'token_target': 25000, 'max_seconds': 180}
        record('monitor_config.json', limits)
        settings = {'schema_version': 1, 'status': 'configured_not_started',
            'auth_mode': 'chatgpt', 'api_fallback': False, 'token_limit_is_hard': False,
            'research_started': False, 'research_launch_allowed': False,
            'model': 'gpt-6-luna', 'reasoning': 'low', 'isolation_fingerprint': fingerprint,
            'monitor_config_sha256': smoke.sha(audit / 'monitor_config.json'), **limits}
        record('launch_settings.json', settings)
        isolation = SimpleNamespace(__file__=str(INSTALLED / 'isolation.py'), evidence_current=lambda *a, **k: True)
        fake_lab = SimpleNamespace(__file__=str(INSTALLED / 'lab.py'),
            resolve_root=lambda root: Path(root), paths=lambda root, run: (workspace, state),
            configuration=lambda *a: self.plan.expected,
            configuration_form=lambda actual, expected: actual if actual == expected else None,
            recorded_cli=lambda *a: cli, load_monitor_settings=lambda *a: limits,
            load_helper=lambda name: {'isolation': isolation, 'monitor': monitor,
                                     'compatibility': compatibility}[name])
        before = {str(p): p.read_bytes() for p in experiment.rglob('*') if p.is_file()}
        result = smoke.preflight(self.root, run, lab=fake_lab, settings_io=settings_io)
        self.assertEqual(result.selections['model'], 'gpt-6-luna')
        self.assertEqual(before, {str(p): p.read_bytes() for p in experiment.rglob('*') if p.is_file()})
        record('isolation.json', {'status': 'failed', 'fingerprint': fingerprint})
        with self.assertRaisesRegex(ValueError, 'changed during the smoke'):
            smoke.check_frozen(result)
        (audit / 'isolation.json').write_bytes(before[str(audit / 'isolation.json')])
        for bad_key, bad_value in (('api_fallback', True), ('research_started', True),
                                   ('token_target', 25001), ('monitor_config_sha256', 'changed'),
                                   ('isolation_fingerprint', {'different': True})):
            with self.subTest(key=bad_key):
                record('launch_settings.json', {**settings, bad_key: bad_value})
                with self.assertRaises(ValueError):
                    smoke.preflight(self.root, run, lab=fake_lab, settings_io=settings_io)
        record('launch_settings.json', settings)
        (workspace / 'inputs/task.md').write_text('Do research instead.')
        with self.assertRaises(ValueError):
            smoke.preflight(self.root, run, lab=fake_lab, settings_io=settings_io)


if __name__ == '__main__':
    unittest.main()
