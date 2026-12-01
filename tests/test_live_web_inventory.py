"""Replay sanitized observed startup metadata offline; never create a model session."""
import copy
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location('inventory_' + name, ROOT / 'scripts' / (name + '.py'))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


run, smoke, monitor = load('run'), load('smoke'), load('monitor')
FIXTURE = json.loads((ROOT / 'tests/fixtures/startup_tools_web_0172.json').read_text())
LUNA_FIXTURE = json.loads((ROOT / 'tests/fixtures/startup_tools_luna_web_0172.json').read_text())


def declaration():
    return copy.deepcopy(FIXTURE['declaration'])


def exec_tool(value):
    return next(tool for namespace in value['tools'] if namespace['name'] == 'functions'
                for tool in namespace['tools'] if tool['name'] == 'exec')


class LiveWebInventoryTests(unittest.TestCase):
    def setUp(self):
        self.process_trap = patch.object(run.subprocess, 'Popen', side_effect=AssertionError('Live process forbidden'))
        self.process_trap.start()

    def tearDown(self):
        self.process_trap.stop()

    def validate(self, value, web=True):
        return run.validate_tool_declaration(value, smoke=smoke, web_enabled=web)

    def controller(self, web=True):
        plan = SimpleNamespace(web_enabled=web, limits={'token_target': 1000, 'max_seconds': 60},
                               lab=SimpleNamespace(load_helper=lambda name: monitor))
        return run.TaskRun(plan, smoke=smoke, emit=lambda message: None)

    def test_actual_shape_has_provenance_for_both_failed_roles(self):
        self.assertEqual(FIXTURE['observed_cli_version'], '0.172.0')
        self.assertEqual({p['role'] for p in FIXTURE['provenance']}, {'p5', 'fcc'})
        self.assertEqual({p['line_number'] for p in FIXTURE['provenance']}, {3})
        self.assertEqual(len({p['declaration_sha256'] for p in FIXTURE['provenance']}), 1)
        for namespace in declaration()['tools']:
            for tool in namespace['tools']:
                if tool['name'] == 'exec':
                    self.assertEqual(tool['type'], 'custom')
                    self.assertIsInstance(tool['format'], dict)
                else:
                    self.assertEqual(tool['type'], 'function')
                    self.assertIsInstance(tool['parameters'], dict)
                    self.assertIs(tool['strict'], False)

    def test_exact_observed_inventory_accepted_for_approved_web(self):
        result = self.validate(declaration())
        self.assertEqual(result['profile'], 'live_research_web_reviewed_0.172.0')
        self.assertTrue(result['declarations_only'])
        self.assertEqual(set(result['outer_tools']), {
            'functions.exec', 'functions.wait', 'functions.request_user_input',
            'functions.request_user_input_async', 'functions.send_message_to_user_async', 'clock.sleep'})
        self.assertEqual(set(result['nested_tools']), {
            'apply_patch', 'exec_command', 'list_mcp_resource_templates', 'list_mcp_resources',
            'read_mcp_resource', 'view_image', 'write_stdin', 'clock__curr_time',
            'create_goal', 'get_goal', 'update_goal', 'web__run'})

    def test_actual_luna_web_metadata_has_its_own_exact_profile(self):
        value = copy.deepcopy(LUNA_FIXTURE['additional_tools'])
        result = self.validate(value)
        self.assertEqual(result['profile'], 'live_luna_web_reviewed_0.172.0')
        self.assertEqual(result['outer_tools'], LUNA_FIXTURE['provenance']['outer_tools'])
        self.assertEqual(result['nested_tools'], LUNA_FIXTURE['provenance']['nested_tools'])
        self.assertNotIn('functions.send_message_to_user_async', result['outer_tools'])
        self.assertEqual(set(result['nested_tools']), set(self.validate(declaration())['nested_tools']))
        self.assertEqual(LUNA_FIXTURE['provenance']['source_line'], 3)

    def test_actual_luna_web_metadata_is_rejected_without_web(self):
        with self.assertRaises(ValueError):
            self.validate(copy.deepcopy(LUNA_FIXTURE['additional_tools']), web=False)

    def test_actual_luna_native_replay_keeps_execution_and_rpc_restrictions(self):
        controller = self.controller()
        controller.native([{'type': 'response_item', 'payload': copy.deepcopy(LUNA_FIXTURE['additional_tools'])}])
        self.assertEqual(controller.native_declaration['profile'], 'live_luna_web_reviewed_0.172.0')
        self.assertEqual(controller.requests, 0)
        self.assertIsNone(controller.transport)
        with self.assertRaises(ValueError):
            controller.native_item({'type': 'function_call', 'name': 'functions.send_message_to_user_async', 'call_id': 'bad'})
        with self.assertRaises(ValueError):
            controller.event({'id': 7, 'method': 'item/commandExecution/requestApproval', 'params': {}})

    def test_luna_unknown_nested_tools_or_partial_goal_sets_still_fail(self):
        for name in ('browser__navigate', 'read_private_chat', 'mcp__drive__search', 'spawn_agent'):
            with self.subTest(extra=name):
                value = copy.deepcopy(LUNA_FIXTURE['additional_tools'])
                exec_tool(value)['description'] += '\ndeclare const tools: { ' + name + '(args: {}): Promise<unknown>; };'
                with self.assertRaises(ValueError): self.validate(value)
        for removed in ('create_goal', 'get_goal', 'update_goal'):
            with self.subTest(removed=removed):
                value = copy.deepcopy(LUNA_FIXTURE['additional_tools'])
                exec_tool(value)['description'] = '\n'.join(line for line in exec_tool(value)['description'].splitlines()
                                                          if ' { ' + removed + '(' not in line)
                with self.assertRaises(ValueError): self.validate(value)

    def test_observed_web_inventory_rejected_when_web_disabled(self):
        with self.assertRaises(ValueError): self.validate(declaration(), web=False)

    def test_sanitized_native_declaration_replay_without_launch(self):
        controller = self.controller()
        controller.native([{'type': 'response_item', 'payload': declaration()}])
        self.assertEqual(controller.native_declaration['profile'], 'live_research_web_reviewed_0.172.0')
        self.assertEqual(controller.requests, 0)
        self.assertIsNone(controller.transport)
        self.assertEqual(controller.monitor.snapshot()['receipt_count'], 0)

    def test_declaration_acceptance_does_not_authorize_user_contact_or_new_calls(self):
        controller = self.controller()
        controller.native([{'type': 'response_item', 'payload': declaration()}])
        for name in ('send_message_to_user_async', 'functions.send_message_to_user_async',
                     'functions.request_user_input', 'create_goal', 'browser.navigate', 'collaboration.spawn_agent'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                controller.native_item({'type': 'function_call', 'name': name, 'call_id': 'forbidden'})
        self.assertEqual(run.SAFE_NATIVE_CALLS, {'functions.exec', 'functions.wait', 'clock.sleep'})
        with self.assertRaises(ValueError):
            controller.event({'id': 99, 'method': 'item/commandExecution/requestApproval', 'params': {}})

    def test_existing_exec_call_and_matching_output_remain_allowed(self):
        controller = self.controller()
        controller.native([{'type': 'response_item', 'payload': declaration()}])
        controller.native_item({'type': 'custom_tool_call', 'name': 'exec', 'call_id': 'safe', 'input': 'text(1)'})
        controller.native_item({'type': 'custom_tool_call_output', 'call_id': 'safe', 'output': []})
        self.assertEqual(controller.native_outputs, {'safe'})

    def test_unknown_private_connector_browser_and_delegation_names_rejected(self):
        for name in ('read_private_chat', 'mcp__google_drive__search', 'browser__navigate',
                     'collaboration__spawn_agent', 'unexpected_future_tool'):
            with self.subTest(name=name):
                value = declaration()
                exec_tool(value)['description'] += '\ndeclare const tools: { ' + name + '(args: {}): Promise<unknown>; };'
                with self.assertRaises(ValueError): self.validate(value)

    def test_partial_goal_sets_and_unobserved_mixed_inventory_rejected(self):
        for removed in ('create_goal', 'get_goal', 'update_goal'):
            with self.subTest(removed=removed):
                value = declaration()
                exec_tool(value)['description'] = '\n'.join(line for line in exec_tool(value)['description'].splitlines()
                    if ' { ' + removed + '(' not in line)
                with self.assertRaises(ValueError): self.validate(value)
        value = declaration()
        for namespace in value['tools']:
            namespace['tools'] = [tool for tool in namespace['tools'] if tool['name'] != 'request_user_input_async']
        with self.assertRaises(ValueError): self.validate(value)

    def test_prior_profiles_remain_accepted_without_new_union_logic(self):
        value = declaration()
        lines = exec_tool(value)['description'].splitlines()
        exec_tool(value)['description'] = '\n'.join(line for line in lines if not any(
            ' { ' + name + '(' in line for name in ('create_goal', 'get_goal', 'update_goal')))
        self.assertEqual(self.validate(value)['profile'], 'research_web_reviewed_0.171.0')
        exec_tool(value)['description'] = '\n'.join(line for line in exec_tool(value)['description'].splitlines()
                                                       if ' { web__run(' not in line)
        self.assertEqual(self.validate(value, web=False)['profile'], 'offline_reviewed_0.172.0')
        value = declaration()
        exec_tool(value)['description'] = '\n'.join(line for line in exec_tool(value)['description'].splitlines()
                                                       if ' { web__run(' not in line)
        for namespace in value['tools']:
            namespace['tools'] = [tool for tool in namespace['tools'] if tool['name'] != 'send_message_to_user_async']
        self.assertEqual(self.validate(value, web=False)['profile'], 'live_smoke_reviewed_0.172.0')

    def test_unknown_namespace_and_malformed_shape_rejected(self):
        value = declaration()
        value['tools'].append({'type': 'namespace', 'name': 'browser', 'description': '', 'tools': [
            {'type': 'function', 'name': 'navigate', 'description': '', 'parameters': {}, 'strict': False}]})
        with self.assertRaises(ValueError): self.validate(value)
        value = declaration()
        exec_tool(value)['format'] = 'not the recorded metadata shape'
        with self.assertRaises(ValueError): self.validate(value)


if __name__ == '__main__': unittest.main()
