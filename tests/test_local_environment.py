"""Replay actual credential-free0.172 binding metadata; no processes or model calls."""
import copy
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('local_environment_run', ROOT / 'scripts/run.py')
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)
EVIDENCE = json.loads((ROOT / 'tests/fixtures/local_environment_rpc_0172.json').read_text())


class LocalEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.plan = SimpleNamespace(workspace=Path(EVIDENCE['workspace']))
        self.trap = patch.object(run.subprocess, 'Popen', side_effect=AssertionError('Native process forbidden in fixture replay'))
        self.trap.start()

    def tearDown(self): self.trap.stop()

    def test_real_ephemeral_metadata_has_no_model_turn_or_account_call(self):
        self.assertEqual(EVIDENCE['observed_cli_version'], '0.172.0')
        self.assertEqual(EVIDENCE['model_turns'], 0)
        self.assertEqual(EVIDENCE['account_calls'], 0)
        self.assertTrue(EVIDENCE['results']['initialize_scope']['home_matches_temporary'])
        for mode in ('empty', 'explicit_local'):
            value = EVIDENCE['results'][mode]
            self.assertEqual(value['thread']['turns'], [])
            self.assertTrue(value['thread']['ephemeral'])
            self.assertEqual(value['activePermissionProfile'], {'id': 'experiment', 'extends': ':workspace'})

    def test_real_empty_environment_is_rejected(self):
        with self.assertRaises(ValueError):
            run.verify_thread_environment(self.plan, EVIDENCE['results']['empty'])

    def test_real_explicit_local_binding_is_verified(self):
        run.verify_thread_environment(self.plan, EVIDENCE['results']['explicit_local'])
        run.verify_local_environment(self.plan, EVIDENCE['results']['environment_status'],
                                     EVIDENCE['results']['environment_info'])
        self.assertEqual(run.local_environments(self.plan), EVIDENCE['results']['explicit_local']['thread']['environments'])

    def test_missing_remote_multiple_or_widened_thread_bindings_are_rejected(self):
        variants = ('missing', 'null', 'remote', 'multiple', 'wrong_cwd', 'nested_roots', 'top_roots')
        for variant in variants:
            with self.subTest(variant=variant):
                response = copy.deepcopy(EVIDENCE['results']['explicit_local'])
                if variant == 'missing': del response['thread']['environments']
                elif variant == 'null': response['thread']['environments'] = None
                elif variant == 'remote': response['thread']['environments'][0]['environmentId'] = 'remote'
                elif variant == 'multiple': response['thread']['environments'].append(copy.deepcopy(response['thread']['environments'][0]))
                elif variant == 'wrong_cwd': response['thread']['environments'][0]['cwd'] = '/'
                elif variant == 'nested_roots': response['thread']['environments'][0]['runtimeWorkspaceRoots'].append('/')
                elif variant == 'top_roots': response['runtimeWorkspaceRoots'].append('/')
                with self.assertRaises(ValueError): run.verify_thread_environment(self.plan, response)

    def test_unready_or_wrong_local_environment_info_fails(self):
        for status in ('pending', 'disconnected', 'unknown'):
            with self.subTest(status=status), self.assertRaises(ValueError):
                run.verify_local_environment(self.plan, {'status': status}, EVIDENCE['results']['environment_info'])
        for cwd in ('file://remote/elsewhere', 'file:///', None):
            info = copy.deepcopy(EVIDENCE['results']['environment_info'])
            info['cwd'] = cwd
            with self.subTest(cwd=cwd), self.assertRaises(ValueError):
                run.verify_local_environment(self.plan, {'status': 'ready'}, info)

    def test_standalone_command_failure_is_preserved_without_claiming_readiness(self):
        command = EVIDENCE['results']['standalone_command_probe']
        self.assertEqual(command['exitCode'], 71)
        self.assertIn('sandbox_apply: Operation not permitted', command['stderr'])
        self.assertIn('not model tool routing', EVIDENCE['limitation'])


if __name__ == '__main__': unittest.main()
