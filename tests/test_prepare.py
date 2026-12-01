"""Preparation tests use synthetic inputs, mocked diagnostics and no model process."""
import contextlib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock


STAGE = Path(__file__).resolve().parents[1]
SCRIPTS = Path(os.environ.get('ISOLATED_EXPERIMENT_SCRIPTS', str(STAGE / 'scripts')))


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


prepare = load(STAGE / 'scripts/prepare.py', 'prepare_test_target')
lab = load(SCRIPTS / 'lab.py', 'prepare_lab')
configuration = load(SCRIPTS / 'configure_run.py', 'prepare_config')
smoke = load(SCRIPTS / 'smoke.py', 'prepare_smoke')


class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.briefs = self.base / 'briefs'
        self.briefs.mkdir()
        self.task = self.briefs / 'task.md'
        self.task.write_text('# Approved task\nExplore this synthetic example.\n')
        self.support = self.briefs / 'support.txt'
        self.support.write_text('Approved supporting material.')
        self.path = self.briefs / 'experiment.json'
        self.spec = {'schema_version': 1, 'name': 'case', 'destination': '../runs',
            'task': 'task.md', 'inputs': ['support.txt'], 'web': False,
            'model': 'gpt-6-luna', 'reasoning': 'low', 'token_target': 25000, 'max_seconds': 180}
        self.write_spec()
        self.experiment = self.base / 'runs/case'
        self.cli = self.base / 'inert-codex'
        self.cli.write_text('never execute')
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(configuration, 'load_lab', return_value=lab))
        self.stack.enter_context(patch.object(lab, 'recorded_cli', return_value=self.cli))
        self.current = Mock(return_value=True)
        self.isolation = SimpleNamespace(evidence_current=self.current)
        real_helper = lab.load_helper
        self.stack.enter_context(patch.object(lab, 'load_helper', side_effect=lambda name:
            self.isolation if name == 'isolation' else real_helper(name)))
        self.created = self.stack.enter_context(patch.object(lab, 'create', side_effect=self.create_fake))
        self.validated = self.stack.enter_context(patch.object(lab, 'validate_setup', side_effect=self.validate_fake))
        self.configured = self.stack.enter_context(patch.object(configuration, 'configure', wraps=configuration.configure))
        for owner, name in [(lab.subprocess, 'run'), (lab.subprocess, 'Popen'), (lab.os, 'execve')]:
            self.stack.enter_context(patch.object(owner, name, side_effect=AssertionError('Process forbidden in preparation tests')))
        original_text, original_bytes = Path.read_text, Path.read_bytes
        def safe_text(path, *args, **kwargs):
            if path.name == 'auth.json':
                raise AssertionError('Credential contents must not be read by the wrapper')
            return original_text(path, *args, **kwargs)
        def safe_bytes(path, *args, **kwargs):
            if path.name == 'auth.json':
                raise AssertionError('Credential contents must not be read by the wrapper')
            return original_bytes(path, *args, **kwargs)
        self.stack.enter_context(patch.object(Path, 'read_text', safe_text))
        self.stack.enter_context(patch.object(Path, 'read_bytes', safe_bytes))

    def write_spec(self, spec=None):
        self.path.write_text(json.dumps(self.spec if spec is None else spec))

    def create_fake(self, root, name, cli_value=None, task=None, inputs=None, web_enabled=None):
        experiment = root / name
        for rel in ['workspace/inputs', 'workspace/outputs', 'workspace/tmp', 'control/sqlite', 'audit']:
            (experiment / rel).mkdir(parents=True, mode=0o700)
        workspace, state = experiment / 'workspace', experiment / 'control'
        config = lab.configuration(experiment, workspace, state, web_enabled)
        (state / 'config.toml').write_text(config)
        (state / 'auth.json').write_text('SYNTHETIC_NEVER_READ')
        materials = lab.read_approved_inputs(task, inputs)
        for entry in materials:
            (experiment / entry['record']['destination']).write_bytes(entry['content'])
        manifest = {'auth_mode': 'chatgpt', 'web_enabled': web_enabled,
            'inputs': [entry['record'] for entry in materials]}
        (experiment / 'audit/setup.json').write_text(json.dumps(manifest))
        (experiment / 'START_HERE.md').write_text('Synthetic fixture')
        print('INTERNAL_CREATE_JSON_SHOULD_NOT_APPEAR')

    def validate_fake(self, root, name, cli, actual):
        result = {'status': 'passed', 'fingerprint': {'synthetic': 'current'}}
        lab.save_audit_json(root / name / 'audit/isolation.json', result)
        return result

    def plan(self):
        return prepare.load_plan(self.path, lab=lab, configuration=configuration)

    def run_prepare(self):
        return prepare.prepare(self.plan(), emit=lambda s: None, smoke=smoke)

    def test_one_command_composes_creation_validation_configuration_without_launch(self):
        result = self.run_prepare()
        self.assertEqual(result['status'], 'configured_not_started')
        self.assertEqual(result['execution_kind'], 'task')
        self.assertEqual(result['launch_command'], result['task_launch_command'])
        self.assertEqual(result['task_launch_command'][-2:], ['--run-live', str(self.path)])
        self.assertFalse(result['research_launch_allowed'])
        self.assertIsNone(result['smoke_launch_command'])
        self.assertEqual(result['model_requests'], 0)
        self.created.assert_called_once()
        self.validated.assert_called_once()
        self.configured.assert_called_once()
        saved = json.loads((self.experiment / 'audit/launch_settings.json').read_text())
        self.assertEqual(saved['token_target'], 25000)
        self.assertEqual((self.experiment / 'workspace/inputs/task.md').read_bytes(), self.task.read_bytes())
        self.assertEqual((self.experiment / 'audit/approved_settings.json').read_bytes(), self.path.read_bytes())
        self.assertEqual(set(p.name for p in self.experiment.iterdir()), {'workspace', 'control', 'audit', 'START_HERE.md'})
        self.assertFalse((self.experiment / 'audit/smoke_STARTED.json').exists())
        guide = self.experiment / 'START_HERE.md'
        self.assertIn('Status: `configured_not_started`', guide.read_text())
        self.assertIn('Local isolation validation: passed', guide.read_text())
        self.assertIn('separately launched task', guide.read_text())
        self.assertIn('--run-live', guide.read_text())
        self.assertFalse((self.experiment / 'audit/run_STARTED.json').exists())
        self.assertEqual(guide.stat().st_mode & 0o777, 0o600)

    def test_preview_reads_approved_inputs_but_creates_nothing(self):
        result = prepare.preview(self.plan())
        self.assertEqual(result['status'], 'preview_only')
        self.assertEqual(result['experiment'], str(self.experiment))
        self.assertFalse((self.base / 'runs').exists())
        self.created.assert_not_called()
        self.validated.assert_not_called()

    def test_coordinator_preparation_has_no_individual_launch_command(self):
        messages = []
        result = prepare.prepare(self.plan(), emit=messages.append, smoke=smoke,
                                 managed_by_coordinator=True)
        saved = json.loads((self.experiment / 'audit/preparation.json').read_text())
        self.assertEqual(saved, result)
        self.assertTrue(saved['launch_managed_by_coordinator'])
        for field in ('launch_command', 'task_launch_command', 'smoke_launch_command'):
            self.assertIsNone(saved[field])
        self.assertEqual(saved['model_requests'], 0)
        guide = (self.experiment / 'START_HERE.md').read_text()
        self.assertNotIn('--run-live', guide)
        self.assertFalse(any('Launch the task yourself:' in message for message in messages))
        self.assertFalse((self.experiment / 'audit/run_STARTED.json').exists())

    def test_smoke_gets_its_own_launch_command(self):
        self.task.write_text(smoke.SMOKE_TASK)
        result = self.run_prepare()
        self.assertIn('--run-live', result['smoke_launch_command'])
        self.assertEqual(result['smoke_launch_command'][-1], 'case')
        self.assertEqual(result['execution_kind'], 'smoke')
        self.assertIsNone(result['task_launch_command'])
        self.assertEqual(result['launch_command'], result['smoke_launch_command'])
        guide = (self.experiment / 'START_HERE.md').read_text()
        self.assertIn('Status: `configured_not_started`', guide)
        self.assertIn('Local isolation validation: passed', guide)
        self.assertIn('--run-live case', guide)
        self.assertIn('25000', guide)
        self.assertIn('180', guide)
        self.assertNotIn('prepared_not_validated', guide)

    def test_web_enabled_task_does_not_use_special_smoke_runner(self):
        self.task.write_text(smoke.SMOKE_TASK)
        self.spec['web'] = True
        self.write_spec()
        result = self.run_prepare()
        self.assertIsNone(result['smoke_launch_command'])
        self.assertEqual(result['execution_kind'], 'task')
        self.assertEqual(result['launch_command'], result['task_launch_command'])

    def test_missing_unknown_duplicate_and_wrong_types_fail_before_creation(self):
        cases = [dict(self.spec, token_target=True), dict(self.spec, web='no'),
            dict(self.spec, schema_version=True), dict(self.spec, inputs='support.txt'),
            dict(self.spec, model='--flag'), dict(self.spec, token_target=0),
            dict(self.spec, max_seconds=float('inf')), dict(self.spec, api_key='secret'),
            {k:v for k,v in self.spec.items() if k != 'reasoning'}]
        for case in cases:
            with self.subTest(case=case):
                self.write_spec(case)
                with self.assertRaises(ValueError): self.plan()
        self.path.write_text('{"schema_version":1,"schema_version":1}')
        with self.assertRaises(ValueError): self.plan()
        self.created.assert_not_called()
        self.assertFalse((self.base / 'runs').exists())

    def test_missing_input_and_settings_symlink_rejected_without_writes(self):
        self.support.unlink()
        with self.assertRaises(OSError): self.plan()
        self.support.write_text('restored')
        alias = self.briefs / 'alias.json'
        alias.symlink_to(self.path)
        with self.assertRaises(ValueError): prepare.load_plan(alias, lab=lab, configuration=configuration)
        self.created.assert_not_called()

    def test_settings_file_cannot_include_itself_as_input(self):
        (self.briefs / 'sub').mkdir()
        for value in ['experiment.json', './sub/../experiment.json', str(self.path)]:
            with self.subTest(value=value):
                self.spec['inputs'] = ['support.txt', value]
                self.write_spec()
                with self.assertRaisesRegex(ValueError, 'private control data'):
                    self.plan()
        self.created.assert_not_called()
        self.assertFalse((self.base / 'runs').exists())

    def test_settings_hardlink_cannot_be_a_supporting_input(self):
        alias = self.briefs / 'settings-copy.txt'
        os.link(self.path, alias)
        self.spec['inputs'] = ['support.txt', alias.name]
        self.write_spec()
        with self.assertRaisesRegex(ValueError, 'private control data'):
            self.plan()
        self.created.assert_not_called()

    def test_settings_hardlink_cannot_be_a_markdown_task(self):
        alias = self.briefs / 'settings-copy.md'
        os.link(self.path, alias)
        self.spec['task'] = alias.name
        self.write_spec()
        with self.assertRaisesRegex(ValueError, 'private control data'):
            self.plan()
        self.created.assert_not_called()

    def test_unrelated_file_named_experiment_json_can_be_approved(self):
        folder = self.briefs / 'support'
        folder.mkdir()
        other = folder / 'experiment.json'
        other.write_text('{"approved_example": true}')
        self.spec['inputs'] = ['support/experiment.json']
        self.write_spec()
        plan = self.plan()
        self.assertEqual(plan.materials[1]['record']['source'], str(other))

    def test_existing_destination_preserved_and_never_retried(self):
        self.experiment.mkdir(parents=True)
        marker = self.experiment / 'keep.txt'; marker.write_text('keep')
        with self.assertRaises(ValueError): self.plan()
        self.assertEqual(marker.read_text(), 'keep')
        self.created.assert_not_called()

    def test_existing_plan_can_be_inspected_but_cannot_be_prepared_again(self):
        self.run_prepare()
        self.created.reset_mock()
        plan = prepare.load_plan(self.path, lab=lab, configuration=configuration, require_new=False)
        self.assertEqual(plan.experiment, self.experiment)
        with self.assertRaisesRegex(ValueError, 'already exists'):
            prepare.prepare(plan, emit=lambda s: None, smoke=smoke)
        self.created.assert_not_called()
        self.spec['token_target'] = True
        self.write_spec()
        with self.assertRaises(ValueError):
            prepare.load_plan(self.path, lab=lab, configuration=configuration, require_new=False)

    def test_spec_change_between_plan_and_creation_is_refused(self):
        plan = self.plan()
        self.path.write_text(self.path.read_text() + '\n')
        with self.assertRaises(ValueError): prepare.prepare(plan, emit=lambda s: None, smoke=smoke)
        self.created.assert_not_called()

    def test_changed_input_during_creation_preserves_setup_and_stops(self):
        old_create = self.create_fake
        def changed(*a, **kw):
            self.task.write_text('Changed without approval')
            old_create(*a, **kw)
        self.created.side_effect = changed
        with self.assertRaises(ValueError): self.run_prepare()
        self.assertTrue(self.experiment.exists())
        self.validated.assert_not_called()
        self.configured.assert_not_called()
        record=json.loads((self.experiment/'audit/preparation.json').read_text())
        self.assertEqual(record['stage'], 'creation')

    def test_failed_validation_preserves_evidence_and_never_configures(self):
        def failed(root, name, *args):
            result={'status':'failed','checks':[{'name':'synthetic','passed':False}]}
            lab.save_audit_json(root/name/'audit/isolation.json',result)
            return result
        self.validated.side_effect=failed
        with self.assertRaises(ValueError): self.run_prepare()
        self.configured.assert_not_called()
        self.assertTrue((self.experiment/'audit/isolation.json').exists())
        self.assertFalse((self.experiment/'audit/launch_settings.json').exists())
        self.assertEqual(json.loads((self.experiment/'audit/preparation.json').read_text())['stage'],'validation')
        self.assertEqual((self.experiment/'START_HERE.md').read_text(), 'Synthetic fixture')

    def test_stale_validation_never_configures(self):
        self.current.return_value=False
        with self.assertRaises(ValueError): self.run_prepare()
        self.configured.assert_not_called()

    def test_configuration_failure_preserves_validation(self):
        self.configured.side_effect=ValueError('Synthetic configuration failure')
        with self.assertRaises(ValueError): self.run_prepare()
        self.assertTrue((self.experiment/'audit/isolation.json').exists())
        self.assertEqual(json.loads((self.experiment/'audit/preparation.json').read_text())['stage'],'configuration')
        self.assertEqual((self.experiment/'START_HERE.md').read_text(), 'Synthetic fixture')

    def test_guide_write_failure_keeps_original_guide_and_reports_failure(self):
        original_replace = os.replace
        def fail_guide(source, destination, *args, **kwargs):
            if Path(destination).name == 'START_HERE.md':
                raise OSError('Synthetic guide publication failure')
            return original_replace(source, destination, *args, **kwargs)
        with patch.object(prepare.os, 'replace', side_effect=fail_guide):
            with self.assertRaises(OSError): self.run_prepare()
        self.assertEqual((self.experiment/'START_HERE.md').read_text(), 'Synthetic fixture')
        self.assertFalse(list(self.experiment.glob('.START_HERE-*')))
        self.assertTrue((self.experiment/'audit/launch_settings.json').exists())
        self.assertEqual(json.loads((self.experiment/'audit/preparation.json').read_text())['stage'], 'finalization')

    def test_changed_guide_is_not_overwritten(self):
        path = self.base / 'guide.md'
        path.write_text('user edit')
        with self.assertRaisesRegex(ValueError, 'changed'):
            prepare.replace_guide(path, 'replacement', b'original')
        self.assertEqual(path.read_text(), 'user edit')

    def test_cli_preview_cannot_call_prepare(self):
        with patch.object(prepare,'load_plan',return_value=self.plan()), \
             patch.object(prepare,'prepare',side_effect=AssertionError('Preview cannot prepare')), \
             patch('builtins.print'):
            self.assertEqual(prepare.main([str(self.path),'--preview']),0)


if __name__ == '__main__':
    unittest.main()
