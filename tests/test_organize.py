"""Completed archive reorganization without native processes or credential reads."""
import contextlib
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('organize_test', BASE / 'scripts/organize.py')
organize = importlib.util.module_from_spec(spec)
spec.loader.exec_module(organize)


class OrganizeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve() / 'completed'
        self.root.mkdir()
        for name in ('audit/artifacts', 'control', 'participants'):
            (self.root / name).mkdir(parents=True, exist_ok=True)
        (self.root / 'START_HERE.md').write_text('Historical guide.\n')
        self.report = {'schema_version': 1, 'status': 'completed', 'controller_automatic_retry': False,
            'session_mode': 'continued', 'auth_mode': 'chatgpt', 'api_fallback': False,
            'completed_phases': ['research', 'objection', 'response', 'judgment'],
            'recorded_tokens': 70, 'total_soft_token_target': 700, 'artifacts': {},
            'participant_results': {}, 'participant_usage': {}}
        handoff = organize.helper('handoff')
        for role in ('p5', 'fcc', 'judge'):
            workspace = self.root / 'participants' / role / 'workspace'
            (workspace / 'outputs').mkdir(parents=True)
            private = workspace.parent / 'control'; private.mkdir()
            (private / 'auth.json').write_text('{"synthetic_secret":"never publish or read"}')
            (private / 'config.toml').write_text('OLD_ABSOLUTE_PATH = ' + str(workspace))
            usage = {'recorded_tokens': 10 if role == 'judge' else 30, 'token_target': 100,
                'finished': True, 'accounting_status': 'recorded_reconciled', 'stop_reasons': [],
                'uncertainty_reasons': []}
            self.report['participant_usage'][role] = usage
            self.report['participant_results'][role] = {'status': 'completed',
                'native_exit_code': 0, 'monitor': usage}
            for phase, suffix in [('research', 'report'), ('objection', 'objection'),
                                  ('response', 'response'), ('judgment', 'verdict')]:
                if (role == 'judge') != (phase == 'judgment'):
                    continue
                filename = role + '_' + suffix + '.md'
                (workspace / 'outputs' / filename).write_text('Final synthetic ' + filename)
                record = handoff.freeze_output(workspace, filename,
                    self.root / 'audit/artifacts' / phase, role=role, phase=phase)
                self.report['artifacts'][filename] = record
        self.report_path = self.root / 'audit/experiment_report.json'
        self.report_path.write_text(json.dumps(self.report))
        self.stack = contextlib.ExitStack(); self.addCleanup(self.stack.close)
        self.stack.enter_context(patch('subprocess.Popen', side_effect=AssertionError('No model/process calls')))
        self.stack.enter_context(patch('subprocess.run', side_effect=AssertionError('No model/process calls')))
        old_open = Path.open
        def protected_open(path, *args, **kwargs):
            if path.name == 'auth.json':
                raise AssertionError('Credential read forbidden')
            return old_open(path, *args, **kwargs)
        self.stack.enter_context(patch.object(Path, 'open', protected_open))

    def test_preview_does_not_create_or_move(self):
        before = organize.inventory(self.root)
        result = organize.plan(self.root)
        self.assertEqual(result['status'], 'preview_only')
        self.assertEqual(result['model_requests'], 0)
        self.assertFalse((self.root / 'run_details').exists())
        self.assertEqual(organize.inventory(self.root), before)

    def test_move_preserves_history_credentials_and_only_publishes_seven_outputs(self):
        before = organize.inventory(self.root)
        raw = self.report_path.read_bytes()
        result = organize.apply(self.root)
        details = self.root / 'run_details'
        self.assertEqual(result['status'], 'organized_completed_archive')
        self.assertEqual(organize.inventory(details), before)
        self.assertEqual((details / 'audit/experiment_report.json').read_bytes(), raw)
        self.assertEqual({p.name for p in self.root.iterdir()}, {'results', 'run_details'})
        for name, record in self.report['artifacts'].items():
            self.assertEqual(hashlib.sha256((self.root / 'results' / name).read_bytes()).hexdigest(), record['sha256'])
        self.assertTrue((self.root / 'results/RESULTS.md').is_file())
        for p in (self.root / 'results').iterdir():
            self.assertNotIn('never publish or read', p.read_text())
        self.assertFalse(result['historical_run_resumable'])
        with self.assertRaisesRegex(ValueError, 'Already organized'):
            organize.apply(self.root)

    def test_failed_or_unfinished_runs_are_not_moved(self):
        for mutation in ('failure', 'active', 'uncertain'):
            with self.subTest(mutation=mutation):
                d=json.loads(json.dumps(self.report))
                if mutation == 'failure': d['status']='failed'
                if mutation == 'active': d['participant_results']['p5']['monitor']['finished']=False
                if mutation == 'uncertain': d['participant_results']['p5']['monitor']['uncertainty_reasons']=['interruption']
                self.report_path.write_text(json.dumps(d))
                with self.assertRaises(ValueError): organize.apply(self.root)
                self.assertFalse((self.root/'run_details').exists())

    def test_symlink_alias_and_changed_artifact_are_rejected(self):
        alias = self.root.parent / 'alias'; alias.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises((ValueError, OSError)): organize.plan(alias)
        original = self.root / 'participants/p5/workspace/outputs/p5_report.md'
        original.write_text('Changed output')
        with self.assertRaises(ValueError): organize.apply(self.root)
        self.assertFalse((self.root/'run_details').exists())

    def test_publication_failure_restores_original_paths_and_bytes(self):
        before = organize.inventory(self.root)
        raw = self.report_path.read_bytes()
        real = organize.helper
        class Broken:
            def publish_results(self, *args, **kwargs):
                raise OSError('synthetic publication failure')
        with patch.object(organize, 'helper', side_effect=lambda name: Broken() if name=='presentation' else real(name)):
            with self.assertRaises(OSError): organize.apply(self.root)
        self.assertEqual(organize.inventory(self.root), before)
        self.assertEqual(self.report_path.read_bytes(), raw)
        self.assertFalse((self.root/'run_details').exists())
        self.assertFalse((self.root/'results').exists())


if __name__ == '__main__':
    unittest.main()
