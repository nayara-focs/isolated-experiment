"""Coordinator offline tests: fake participants, real input binding and handoff copies."""
import contextlib
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]

def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

experiment = load(BASE / 'scripts/experiment.py', 'experiment_test_target')


class Monitor:
    def __init__(self):
        self.tokens = 0
    def snapshot(self):
        return {'recorded_tokens': self.tokens, 'guarded_tokens': self.tokens,
                'accounting_status': 'recorded_reconciled'}


class CoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.source = self.base / 'briefs'; self.source.mkdir()
        (self.source / 'shared.md').write_text('Approved shared question.')
        for name in ['p5', 'fcc', 'judge']:
            (self.source / (name + '.md')).write_text('Scientific instructions for ' + name)
        (self.source / 'objection.md').write_text('Critique only the opponent report; save the required objection.')
        (self.source / 'response.md').write_text('Respond to objections without inventing a verdict.')
        self.spec = {'schema_version': 2, 'protocol': 'two_advocates_and_judge', 'session_mode': 'continued',
            'name': 'case', 'destination': str(self.base / 'runs'), 'web': False, 'max_seconds': 1000,
            'shared_inputs': ['shared.md'], 'advocates': {}, 'judge': {},
            'stages': {phase: {'token_target': 100 if phase in ('research','judgment') else 50, 'max_seconds': 50}
                       for phase in experiment.PHASES}}
        for role in ['p5','fcc','judge']:
            value = {'model': 'fake-model', 'reasoning': 'low', 'token_target': 100 if role=='judge' else 200,
                'max_seconds': 200, 'inputs': [], 'tasks': {'judgment': 'judge.md'} if role=='judge' else
                {'research': role+'.md', 'objection': 'objection.md', 'response': 'response.md'}}
            if role=='judge': value['id']='judge'; self.spec['judge']=value
            else: self.spec['advocates'][role]=value
        self.path = self.source / 'experiment.json'; self.save()
        self.events, self.instances, self.lock = [], {}, threading.Lock()
        self.scenario = 'success'
        self.barrier = threading.Barrier(2, timeout=3)
        # These tests must never create a native process or read authentication.
        self.stack = contextlib.ExitStack(); self.addCleanup(self.stack.close)
        self.stack.enter_context(patch('subprocess.Popen', side_effect=AssertionError('Native process forbidden')))
        self.stack.enter_context(patch('subprocess.run', side_effect=AssertionError('Native diagnostics forbidden')))
        original = Path.read_bytes
        def read_bytes(path, *args, **kwargs):
            if path.name=='auth.json': raise AssertionError('Credential read forbidden')
            return original(path,*args,**kwargs)
        self.stack.enter_context(patch.object(Path,'read_bytes',read_bytes))

    def save(self): self.path.write_text(json.dumps(self.spec))
    def plan(self): return experiment.load_plan(self.path)

    def prepare_role(self, role, settings):
        value=json.loads(settings.read_text())
        root=Path(value['destination'])/role
        for rel in ['workspace/inputs','workspace/outputs','audit']:
            (root/rel).mkdir(parents=True,mode=0o700,exist_ok=True)
        material = [(Path(value['task']), 'task.md')]+[(Path(p),Path(p).name) for p in value['inputs']]
        hashes={}
        for src,name in material:
            target=root/'workspace/inputs'/name
            target.write_bytes(src.read_bytes())
            hashes[str(target)]=hashlib.sha256(target.read_bytes()).hexdigest()
        return SimpleNamespace(workspace=root/'workspace', audit=root/'audit', hashes=hashes,
            test_role=role, limits={k:value[k] for k in ('token_target','max_seconds')})

    def factory(self, role_plan, cancellation, emit):
        owner=self
        class Participant:
            def __init__(self):
                self.plan=role_plan; self.role=role_plan.test_role; self.monitor=Monitor()
                self.stages=[]; self.cancelled=False; self.closed=False
                owner.instances[self.role]=self
            def start(self):
                with owner.lock: owner.events.append(('start',self.role))
                if self.role=='judge':
                    assert all(owner.instances[r].closed for r in ('p5','fcc'))
            def run_stage(self, phase, prompt, token_target, max_seconds, handoffs):
                assert not self.closed
                assert hashlib.sha256(prompt.encode()).hexdigest()==self.plan.stage_contracts[phase]['prompt_sha256']
                with owner.lock: owner.events.append(('begin',self.role,phase,tuple(p.name for p in handoffs)))
                if phase=='research':
                    assert not handoffs
                    owner.barrier.wait()
                    if owner.scenario in ('peer_failure','deadline'):
                        if self.role=='fcc' and owner.scenario=='peer_failure': return {'status':'failed','receipts_reconciled':False}
                        deadline=time.monotonic()+3
                        while not cancellation() and time.monotonic()<deadline: time.sleep(.01)
                        assert cancellation(), 'Peer cancellation was not observed promptly'
                        return {'status':'failed','receipts_reconciled':False}
                if phase=='objection':
                    assert len(handoffs)==2
                    assert all(('end',r,'research') in owner.events for r in ('p5','fcc'))
                if phase=='response':
                    assert len(handoffs)==4
                    assert all(('end',r,'objection') in owner.events for r in ('p5','fcc'))
                if phase=='judgment': assert len(handoffs)==6
                assert all(p.parent==self.plan.workspace/'incoming' for p in handoffs)
                assert all(p.is_file() and not p.is_symlink() for p in handoffs)
                target=self.plan.workspace/'outputs'/experiment.output_name(self.role,phase)
                if owner.scenario=='bad_artifact' and phase=='research' and self.role=='fcc':
                    target.symlink_to(owner.source/'shared.md')
                else: target.write_text('Synthetic '+self.role+' '+phase+' output.')
                self.monitor.tokens += 10; self.stages.append(phase)
                with owner.lock: owner.events.append(('end',self.role,phase))
                return {'status':'completed','receipts_reconciled':True,'monitor':self.monitor.snapshot(),
                        'final_response':'saved','stage_id':phase}
            def idle_poll(self):
                if owner.scenario=='idle_failure' and self.role=='p5' and self.stages:
                    return {'status':'failed'}
                return {'status':'failed' if cancellation() else 'idle'}
            def cancel(self,reason): self.cancelled=True
            def close(self):
                self.closed=True
                failed=self.cancelled or (owner.scenario=='final_mismatch' and self.role=='p5')
                return {'status':'failed' if failed else 'completed','monitor':self.monitor.snapshot()}
        return Participant()

    def coordinator(self, plan=None):
        return experiment.Coordinator(plan or self.plan(), participant_factory=self.factory,
            prepare_role=self.prepare_role, emit=lambda text:None)

    def test_three_private_roles_four_barriers_one_cumulative_total(self):
        coordinator=self.coordinator(); messages=[]; coordinator.emit=messages.append
        report=coordinator.execute()
        self.assertEqual(report['status'],'completed')
        self.assertEqual(report['completed_phases'],list(experiment.PHASES))
        self.assertEqual(report['recorded_tokens'],70)
        self.assertEqual(len(self.instances),3)
        for role in ('p5','fcc'):
            self.assertEqual(self.instances[role].stages,['research','objection','response'])
            self.assertEqual(self.instances[role].monitor.tokens,30)
        self.assertEqual(self.instances['judge'].stages,['judgment'])
        self.assertEqual(len(report['artifacts']),7)
        self.assertEqual(sum(e[0]=='start' for e in self.events),3)
        for role in self.instances:
            self.assertEqual({p.name for p in (coordinator.role_plans[role].workspace/'inputs').iterdir()}, {'task.md','shared.md'})
        self.assertTrue((coordinator.control/'p5/phase_tasks/objection.md').is_file())
        self.assertTrue((coordinator.control/'p5/phase_tasks/objection_dispatched.md').is_file())
        self.assertEqual({p.name for p in coordinator.plan.destination.iterdir()}, {'results','run_details'})
        self.assertEqual(coordinator.audit, coordinator.plan.destination/'run_details/audit')
        self.assertEqual(coordinator.control, coordinator.plan.destination/'run_details/control')
        self.assertEqual({p.name for p in coordinator.results.iterdir()}, set(report['artifacts'])|{'README.md','RESULTS.md'})
        for name, artifact in report['artifacts'].items():
            self.assertEqual(hashlib.sha256((coordinator.results/name).read_bytes()).hexdigest(), artifact['sha256'])
        self.assertIn('Status: Complete', (coordinator.results/'RESULTS.md').read_text())
        self.assertIn('Readable results: '+str(coordinator.results/'RESULTS.md'),messages)
        self.assertIn('Details report: '+str(coordinator.audit/'experiment_report.json'),messages)
        started=json.loads((coordinator.audit/'STARTED.json').read_text())
        self.assertIn(str(BASE/'scripts/presentation.py'), started['immutable_files'])
        for role_plan in coordinator.role_plans.values():
            self.assertEqual(role_plan.workspace.parent.parent, coordinator.participants)
            self.assertNotIn(str(coordinator.results), role_plan.hashes)

    def test_second_future_failure_cancels_first_and_never_starts_judge(self):
        self.scenario='peer_failure'
        begin=time.monotonic(); report=self.coordinator().execute()
        self.assertEqual(report['status'],'failed')
        self.assertLess(time.monotonic()-begin,2)
        self.assertNotIn('judge',self.instances)
        self.assertFalse(report['completed_phases'])
        self.assertTrue(all(p.closed for p in self.instances.values()))
        self.assertFalse(report['controller_automatic_retry'])
        results=self.base/'runs/case/results'
        self.assertEqual({p.name for p in results.iterdir()}, {'README.md','RESULTS.md'})
        self.assertIn('Status: Partial', (results/'README.md').read_text())

    def test_publication_failure_preserves_prior_results_and_stops_before_further_stages(self):
        coordinator=self.coordinator()
        messages=[]; coordinator.emit=messages.append
        publish=coordinator.presentation.publish_results
        snapshots={}
        calls=[]
        def fail_after_research(*args, **kwargs):
            report=args[1]; calls.append(list(report['completed_phases']))
            if report['completed_phases']==['research','objection']:
                raise ValueError('Synthetic presentation failure')
            result=publish(*args,**kwargs)
            if report['completed_phases']==['research']:
                snapshots.update({p.name:p.read_bytes() for p in coordinator.results.iterdir()})
            return result
        with patch.object(coordinator.presentation,'publish_results',side_effect=fail_after_research):
            report=coordinator.execute()
        self.assertEqual(report['status'],'failed')
        self.assertEqual(report['presentation_error'],'Synthetic presentation failure')
        self.assertIn('Result publication: Synthetic presentation failure',messages)
        self.assertTrue(any(message.startswith('Reason: ') for message in messages))
        self.assertFalse(any(message.startswith('Readable results: ') for message in messages))
        self.assertEqual(calls,[[],['research'],['research','objection']])
        self.assertNotIn('judge',self.instances)
        self.assertFalse(any(event[:1]==('begin',) and event[2]=='response' for event in self.events))
        self.assertTrue(all(p.closed for p in self.instances.values()))
        self.assertEqual({p.name:p.read_bytes() for p in coordinator.results.iterdir()},snapshots)
        self.assertIn('Partial',(coordinator.results/'RESULTS.md').read_text())
        self.assertTrue((coordinator.audit/'artifacts/research/p5_report.md').is_file())
        self.assertEqual(json.loads((coordinator.audit/'experiment_report.json').read_text())['status'],'failed')
        self.assertEqual((self.source/'shared.md').read_text(),'Approved shared question.')

    def test_redirected_results_refuses_writes_and_never_starts_a_model(self):
        coordinator=self.coordinator()
        outside=self.base/'outside'; outside.mkdir()
        original=self.prepare_role
        def redirect(role,settings):
            prepared=original(role,settings)
            if role=='p5':
                coordinator.results.rmdir()
                coordinator.results.symlink_to(outside,target_is_directory=True)
            return prepared
        coordinator.prepare_override=redirect
        report=coordinator.execute()
        self.assertEqual(report['status'],'failed')
        self.assertIn('presentation_error',report)
        self.assertFalse(self.instances)
        self.assertFalse(list(outside.iterdir()))
        self.assertTrue((coordinator.audit/'experiment_report.json').is_file())

    def test_global_deadline_stops_parallel_work_and_blocks_judge(self):
        self.scenario='deadline'
        self.spec['max_seconds']=0.4; self.save()
        begin=time.monotonic(); report=self.coordinator().execute()
        self.assertEqual(report['status'],'failed')
        self.assertLess(time.monotonic()-begin,2)
        self.assertNotIn('judge',self.instances)
        self.assertFalse(report['completed_phases'])
        self.assertTrue(all(p.closed for p in self.instances.values()))

    def test_bad_artifact_idle_failure_and_final_mismatch_block_judge(self):
        for scenario in ('bad_artifact','idle_failure','final_mismatch'):
            with self.subTest(scenario=scenario):
                self.spec['name']=scenario; self.save(); self.scenario=scenario
                self.instances={}; self.events=[]; self.barrier=threading.Barrier(2,timeout=3)
                report=self.coordinator().execute()
                self.assertEqual(report['status'],'failed')
                self.assertNotIn('judge',self.instances)
                self.assertNotIn('judgment',report['completed_phases'])

    def test_preview_allows_visible_pending_choices_without_writes(self):
        self.spec['advocates']['p5']['model']=None
        self.spec['stages']['objection']['token_target']=None
        self.save(); plan=self.plan(); result=experiment.preview(plan)
        self.assertIn('p5.model',result['pending_settings'])
        self.assertEqual(result['model_requests'],0)
        self.assertFalse(plan.destination.exists())
        with self.assertRaisesRegex(ValueError,'pending'):
            self.coordinator(plan).execute()
        self.assertFalse(plan.destination.exists())

    def test_changed_source_refused_before_any_setup(self):
        plan=self.plan(); (self.source/'objection.md').write_text('Unapproved changed task')
        with self.assertRaises(ValueError): self.coordinator(plan).execute()
        self.assertFalse(plan.destination.exists())
        self.assertFalse(self.instances)

    def test_existing_destination_race_preserved_no_failure_report_written(self):
        plan=self.plan(); (plan.destination/'audit').mkdir(parents=True)
        marker=plan.destination/'audit/experiment_report.json'; marker.write_text('user result')
        with self.assertRaises(ValueError): self.coordinator(plan).execute()
        self.assertEqual(marker.read_text(),'user result')
        self.assertEqual(set((plan.destination/'audit').iterdir()),{marker})

    def test_duplicate_unknown_and_bad_limits_rejected(self):
        for modify in (lambda s:s.update(extra=True), lambda s:s.update(session_mode='fresh'),
                       lambda s:s['stages']['research'].update(token_target=True),
                       lambda s:s['stages']['research'].update(token_target=201),
                       lambda s:s['stages']['research'].update(max_seconds=201),
                       lambda s:s['judge'].update(id='p5'), lambda s:s.update(max_seconds=0)):
            with self.subTest(modify=modify):
                original=json.loads(json.dumps(self.spec)); modify(self.spec); self.save()
                with self.assertRaises(ValueError): self.plan()
                self.spec=original
        self.path.write_text('{"schema_version":2,"schema_version":2}')
        with self.assertRaises(ValueError): self.plan()

    def test_private_settings_cannot_be_copied_to_participant(self):
        alias=self.source/'settings.md'; alias.hardlink_to(self.path)
        self.spec['shared_inputs'].append(str(alias)); self.save()
        with self.assertRaisesRegex(ValueError,'private'):
            self.plan()

    def test_cli_default_previews_and_never_constructs_coordinator(self):
        with patch.object(experiment,'Coordinator',side_effect=AssertionError('Preview must not prepare')), \
             patch('builtins.print'):
            self.assertEqual(experiment.main([str(self.path)]),0)


if __name__=='__main__': unittest.main()
