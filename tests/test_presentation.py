"""Publication tests use only synthetic local artifacts, never models or credentials."""
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('presentation_target', ROOT / 'scripts/presentation.py')
presentation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(presentation)


class PresentationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve() / 'run'
        self.results = self.root / 'results'
        self.results.mkdir(parents=True)
        self.archive = self.root / 'run_details/audit/artifacts'
        self.handoff = presentation.helper()
        self.report = {'status': 'completed', 'completed_phases': list(presentation.PHASES),
                       'recorded_tokens': 70, 'artifacts': {},
                       'private_field': 'SYNTHETIC_PRIVATE_TOKEN_AND_ACCOUNT'}
        for phase in presentation.PHASES:
            for role in (['judge'] if phase == 'judgment' else ['alpha', 'beta']):
                workspace = self.root / 'run_details/participants' / role / 'workspace'
                (workspace / 'outputs').mkdir(parents=True, exist_ok=True)
                name = role + '_' + presentation.SUFFIX[phase] + '.md'
                (workspace / 'outputs' / name).write_text('# ' + name + '\n\nSynthetic approved text.\n')
                self.report['artifacts'][name] = self.handoff.freeze_output(workspace, name,
                    self.archive / phase, role=role, phase=phase)
        private = self.root / 'run_details/control'
        private.mkdir(parents=True)
        (private / 'auth.json').write_text('PRIVATE_CREDENTIAL_SENTINEL')
        self.process = patch('subprocess.Popen', side_effect=AssertionError('No native process'))
        self.process.start(); self.addCleanup(self.process.stop)

    def publish(self, report=None, previous=None):
        return presentation.publish_results(self.results, report or self.report,
            advocates=['alpha', 'beta'], judge='judge', archive_root=self.archive, previous=previous)

    def test_completed_seven_exact_copies_and_combined_reading_view_without_private_records(self):
        manifest = self.publish()
        self.assertEqual(set(p.name for p in self.results.iterdir()), set(self.report['artifacts']) | {'README.md', 'RESULTS.md'})
        for name, record in self.report['artifacts'].items():
            self.assertEqual((self.results / name).read_bytes(), Path(record['path']).read_bytes())
            self.assertEqual(manifest['artifact_sha256'][name], record['sha256'])
            self.assertIn((self.results / name).read_text().rstrip(), (self.results / 'RESULTS.md').read_text())
        readme = (self.results / 'README.md').read_text()
        self.assertIn('Status: Complete', readme)
        self.assertIn('../run_details/audit/experiment_report.json', readme)
        for file in self.results.iterdir():
            self.assertNotIn('PRIVATE_CREDENTIAL_SENTINEL', file.read_text())
            self.assertNotIn('SYNTHETIC_PRIVATE_TOKEN_AND_ACCOUNT', file.read_text())
        self.assertEqual(self.publish(previous=manifest), manifest)

    def test_partial_then_completed_views_only_add_accepted_phase_artifacts(self):
        partial = {**self.report, 'status': 'failed', 'completed_phases': ['research']}
        first = self.publish(partial)
        self.assertEqual(set(first['artifact_sha256']), {'alpha_report.md', 'beta_report.md'})
        self.assertIn('Status: Partial', (self.results / 'RESULTS.md').read_text())
        self.assertNotIn('judge_verdict.md', (self.results / 'RESULTS.md').read_text())
        # A later publication here models phase boundaries, not a model retry/resume.
        second = self.publish(previous=first)
        self.assertEqual(len(second['artifact_sha256']), 7)
        self.assertEqual((self.results / 'alpha_report.md').read_bytes(),
                         Path(self.report['artifacts']['alpha_report.md']['path']).read_bytes())

    def test_unrecognized_private_artifact_or_noncanonical_snapshot_is_refused(self):
        report = {**self.report, 'artifacts': {**self.report['artifacts'], 'auth.json': {}}}
        with self.assertRaises(ValueError): self.publish(report)
        record = {**self.report['artifacts']['alpha_report.md'],
                  'path': str(self.root / 'run_details/control/auth.json')}
        report = {**self.report, 'artifacts': {**self.report['artifacts'], 'alpha_report.md': record}}
        with self.assertRaises(ValueError): self.publish(report)
        self.assertFalse(list(self.results.iterdir()))

    def test_changed_frozen_bytes_are_refused_before_any_publication(self):
        path = Path(self.report['artifacts']['beta_report.md']['path'])
        path.write_text('tampered source')
        with self.assertRaises(ValueError): self.publish()
        self.assertFalse(list(self.results.iterdir()))

    def test_existing_unknown_file_and_changed_published_copy_are_preserved(self):
        marker = self.results / 'notes.md'; marker.write_text('user notes')
        with self.assertRaises(ValueError): self.publish()
        self.assertEqual(marker.read_text(), 'user notes')
        marker.unlink()
        manifest = self.publish()
        output = self.results / 'alpha_report.md'; output.write_text('user change')
        with self.assertRaises(ValueError): self.publish(previous=manifest)
        self.assertEqual(output.read_text(), 'user change')

    def test_results_directory_redirect_is_refused(self):
        self.results.rmdir()
        outside = self.root.parent / 'outside'; outside.mkdir()
        self.results.symlink_to(outside, target_is_directory=True)
        with self.assertRaises((OSError, ValueError)): self.publish()
        self.assertFalse(list(outside.iterdir()))

    def test_published_symlink_and_hardlink_are_refused_without_following(self):
        manifest = self.publish()
        target = self.results / 'README.md'; target.unlink()
        outside = self.root.parent / 'sentinel'; outside.write_text('do not change')
        for link in ('symlink', 'hardlink'):
            with self.subTest(link=link):
                if link == 'symlink': target.symlink_to(outside)
                else: target.hardlink_to(outside)
                with self.assertRaises((OSError, ValueError)): self.publish(previous=manifest)
                self.assertEqual(outside.read_text(), 'do not change')
                target.unlink()

    def test_completed_status_cannot_hide_missing_or_unfinished_phases(self):
        with self.assertRaises(ValueError): self.publish({**self.report, 'completed_phases': ['research']})
        artifacts = dict(self.report['artifacts']); artifacts.pop('judge_verdict.md')
        with self.assertRaises(ValueError): self.publish({**self.report, 'artifacts': artifacts})
        self.assertFalse(list(self.results.iterdir()))


if __name__ == '__main__': unittest.main()
