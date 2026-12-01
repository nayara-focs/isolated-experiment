"""Continued stages tested only with synthetic files, receipts and in-memory RPC."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

STAGE = Path(__file__).resolve().parents[1]
SCRIPTS = Path(os.environ.get('ISOLATED_EXPERIMENT_SCRIPTS', str(STAGE / 'scripts')))


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


persistent = load(STAGE / 'scripts/persistent.py', 'persistent_target')
run = persistent.run
fixtures = load(SCRIPTS.parent / 'tests/test_smoke.py', 'persistent_offline_fixtures')
smoke = load(SCRIPTS / 'smoke.py', 'persistent_smoke')
monitor = load(SCRIPTS / 'monitor.py', 'persistent_monitor')
compatibility = load(SCRIPTS / 'compatibility.py', 'persistent_compatibility')
settings_io = load(SCRIPTS / 'configure_run.py', 'persistent_settings')


def counters():
    return dict(input_tokens=100, cached_input_tokens=20, output_tokens=10,
                reasoning_output_tokens=3, total_tokens=110)


class Clock:
    def __init__(self): self.now = 0
    def __call__(self):
        self.now += .001
        return self.now


class FakeServer(fixtures.FakeServer):
    def __init__(self, plan, scenario='ok'):
        super().__init__(plan, scenario)
        self.sent = []
        self.cancel_callback = None

    def send(self, value):
        self.sent.append(value)

    def call(self, method, params, callback, guard):
        if method == 'environment/status':
            guard()
            self.calls.append((method, params))
            return {'status': 'ready'}
        if method == 'environment/info':
            guard()
            self.calls.append((method, params))
            return {'cwd': self.plan.workspace.as_uri(), 'shell': {'name': 'zsh', 'path': '/bin/zsh'}}
        if method == 'thread/start':
            response = super().call(method, params, callback, guard)
            response['runtimeWorkspaceRoots'] = params['runtimeWorkspaceRoots']
            response['thread']['environments'] = params['environments']
            return response
        if method != 'turn/start':
            return super().call(method, params, callback, guard)
        guard()
        self.calls.append((method, params))
        self.turn_number += 1
        n = self.turn_number
        if self.scenario == 'lost_turn_response':
            raise ValueError('Synthetic lost response before a turn id was returned.')
        turn = 'turn' + str(n)
        self.native({'type': 'response_item', 'payload': fixtures.declaration_fixture()})
        self.native({'type': 'turn_context', 'payload': {'model': 'gpt-6-luna', 'effort': 'low',
            'multi_agent_version': 'disabled', 'cwd': str(self.plan.workspace), 'approval_policy': 'never',
            'active_permission_profile': {'id': 'experiment'}, 'turn_id': turn}})
        self.native({'type': 'response_item', 'payload': {'type': 'custom_tool_call', 'name': 'exec',
            'call_id': 'call' + str(n), 'input': 'text("synthetic")'}})
        self.native({'type': 'response_item', 'payload': {'type': 'custom_tool_call_output',
            'call_id': 'call' + str(n), 'output': []}})
        for i in (1, 2):
            if self.scenario == 'missing_receipt' and n == 2 and i == 2:
                continue
            self.receipt(n, i)
        total = {k: v * n * 2 for k, v in counters().items()}
        self.events.append({'method': 'thread/tokenUsage/updated', 'params': {
            'threadId': 'thread1', 'turnId': turn,
            'tokenUsage': {'last': fixtures.camel(counters()), 'total': fixtures.camel(total)}}})
        (self.plan.workspace / 'outputs' / ('stage' + str(n) + '.md')).write_text('Synthetic draft ' + str(n))
        if self.scenario == 'mutated_input' and n == 2:
            (self.plan.workspace / 'inputs/task.md').write_text('Participant changed approved input.')
        item = {'id': 'reply' + str(n), 'type': 'agentMessage', 'phase': 'final_answer', 'text': 'Stage ' + str(n) + ' complete.'}
        self.events.extend([
            {'method': 'item/completed', 'params': {'threadId': 'thread1', 'turnId': turn, 'item': item}},
            {'method': 'turn/completed', 'params': {'threadId': 'thread1',
                'turn': {'id': turn, 'status': 'completed', 'items': [item]}}}])
        if self.cancel_callback and n == 2:
            self.cancel_callback()
        return {'turn': {'id': turn}}

    def receipt(self, n, i):
        self.native({'type': 'token_usage_record', 'payload': {'thread_id': 'thread1', 'session_id': 'native1',
            'turn_id': 'turn' + str(n), 'response_id': 'response' + str(n) + '-' + str(i), 'usage': counters(),
            'turn_token_usage': {k: v * i for k, v in counters().items()},
            'thread_token_usage': {k: v * ((n - 1) * 2 + i) for k, v in counters().items()}}})

    def close(self):
        self.closed = True
        return 0


class PersistentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        audit, state, workspace = [self.root / n for n in ('audit', 'control', 'workspace')]
        for p in (audit, state, workspace, workspace / 'inputs', workspace / 'outputs', workspace / 'incoming'):
            p.mkdir()
        task = workspace / 'inputs/task.md'
        task.write_text('Research only in the first approved phase.')
        self.prompts = {'research': 'Research the approved question.',
            'objections': 'Read the supplied report and write objections only.',
            'reply': 'Read the objections and write your reply only.'}
        self.plan = SimpleNamespace(audit=audit, state=state, workspace=workspace,
            hashes={str(task): run.file_digest(task)}, task=task.read_text(), input_names=['task.md'],
            selections={'model': 'gpt-6-luna', 'reasoning': 'low'}, web_enabled=False,
            limits={'token_target': 1500, 'max_seconds': 300}, io=settings_io,
            expected='forced_login_method = "chatgpt"\nweb_search = "disabled"\n',
            lab=SimpleNamespace(load_helper=lambda name: {'monitor': monitor, 'compatibility': compatibility}[name],
                write_bytes_private=self.write_private),
            stage_contracts={name: {'prompt_sha256': run.digest(text.encode()), 'token_target': 400,
                'max_seconds': 60} for name, text in self.prompts.items()})
        self.clock = Clock()
        self.guard = patch.object(run.subprocess, 'Popen', side_effect=AssertionError('Real subprocess forbidden'))
        self.guard.start()

    def tearDown(self):
        self.guard.stop()
        self.tmp.cleanup()

    def write_private(self, path, data):
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), 'wb') as stream:
            stream.write(data)

    def create(self, scenario='ok', cancellation=None):
        server = FakeServer(self.plan, scenario)
        participant = persistent.PersistentParticipant(self.plan, cancellation=cancellation,
            transport_factory=lambda p: server, clock=self.clock, emit=lambda text: None, smoke=smoke)
        participant.start()
        return participant, server

    def stage(self, participant, name, handoffs=None):
        contract = self.plan.stage_contracts[name]
        return participant.run_stage(name, self.prompts[name], contract['token_target'], contract['max_seconds'], handoffs)

    def test_three_stages_share_thread_and_cumulative_cache_adjusted_monitor(self):
        participant, server = self.create()
        results = [self.stage(participant, name) for name in self.prompts]
        for i, result in enumerate(results, 1):
            self.assertEqual(result['status'], 'completed', result)
            self.assertTrue(result['receipts_reconciled'])
            self.assertEqual(result['monitor']['recorded_tokens'], i * 180)
            self.assertEqual(result['stage_usage']['recorded_tokens'], 180)
            self.assertEqual(result['final_response'], 'Stage ' + str(i) + ' complete.')
        report = participant.close()
        self.assertEqual(report['status'], 'completed', report)
        self.assertEqual(report['monitor']['recorded_tokens'], 540)
        self.assertEqual(report['completed_response_receipts'], 6)
        self.assertEqual(report['monitor']['totals']['reasoning_output_tokens'], 18)
        self.assertEqual(sum(m == 'thread/start' for m, _ in server.calls), 1)
        turns = [p for m, p in server.calls if m == 'turn/start']
        self.assertEqual({p['threadId'] for p in turns}, {'thread1'})
        self.assertTrue(all(p['environments'] == run.local_environments(self.plan) for p in turns))
        self.assertTrue(all(p['runtimeWorkspaceRoots'] == [str(self.plan.workspace)] for p in turns))
        self.assertNotIn('Research only in the first', turns[1]['input'][0]['text'])
        self.assertTrue(turns[1]['input'][0]['text'].startswith(self.prompts['objections']))
        self.assertTrue(server.closed)

    def prompt_status(self, stage_id, target):
        return {'role_remaining_tokens': 110000, 'role_remaining_wall_seconds': 1800,
            'stage': {'stage_id': stage_id, 'token_target': target,
                      'remaining_tokens': target, 'remaining_seconds': 900}}

    def test_research_finalization_checkpoint_preserves_task_and_budgets(self):
        participant, server = self.create()
        before = json.dumps([self.plan.stage_contracts, self.plan.limits, self.plan.selections], sort_keys=True)
        with patch.object(participant, 'public_status', return_value=self.prompt_status('research', 80000)):
            text = participant.stage_prompt(self.prompts['research'], [])
        self.assertTrue(text.startswith(self.prompts['research'] + '\n\n<experiment_runtime>'))
        self.assertIn('early_finalization_v2', text)
        self.assertIn('FIRST of 30000 guarded stage tokens used', text)
        self.assertIn('nominal writing reserve is 50000 stage tokens; it is not guaranteed', text)
        self.assertIn('3 focused hosted-web batches, or sufficient evidence', text)
        self.assertIn('at most 2 focused queries or page opens', text)
        self.assertIn('Read usage_status.json as part of every tool batch', text)
        self.assertIn('Do not assume the next input will be cached', text)
        self.assertIn('soft targets, not hard caps', text)
        self.assertEqual(before, json.dumps([self.plan.stage_contracts, self.plan.limits,
                                            self.plan.selections], sort_keys=True))
        self.assertFalse(any(method == 'turn/start' for method, _ in server.calls))
        participant.close()

    def test_research_checkpoint_scales_down_and_caps_without_increasing_allowance(self):
        participant, _ = self.create()
        for target, checkpoint, reserve in ((8000, 3000, 5000), (160000, 30000, 130000)):
            with self.subTest(target=target), patch.object(participant, 'public_status',
                    return_value=self.prompt_status('research', target)):
                text = participant.stage_prompt('Approved research task.', [])
                self.assertIn('FIRST of ' + str(checkpoint) + ' guarded stage tokens used', text)
                self.assertIn('nominal writing reserve is ' + str(reserve) + ' stage tokens', text)
                self.assertIn('remaining stage tokens: ' + str(target), text)
        participant.close()

    def test_research_runtime_rule_is_identical_for_both_advocates(self):
        participant, _ = self.create()
        with patch.object(participant, 'public_status', return_value=self.prompt_status('research', 80000)):
            p5 = participant.stage_prompt('Approved task: advocate P5.', [])
            fcc = participant.stage_prompt('Approved task: advocate FCC.', [])
        self.assertEqual(p5.split('<experiment_runtime>', 1)[1], fcc.split('<experiment_runtime>', 1)[1])
        participant.close()

    def test_later_stage_reads_handoffs_then_writes_without_restarting_research(self):
        participant, _ = self.create()
        handoff = self.plan.workspace / 'incoming' / 'peer_report.md'
        for phase, target in (('objection', 15000), ('response', 15000), ('judgment', 50000)):
            with self.subTest(phase=phase), patch.object(participant, 'public_status',
                    return_value=self.prompt_status(phase, target)):
                text = participant.stage_prompt('Approved ' + phase + ' task.', [handoff])
                self.assertTrue(text.startswith('Approved ' + phase + ' task.\n\n<experiment_runtime>'))
                self.assertIn('incoming/peer_report.md', text)
                self.assertIn('write the required artifact in the next necessary batch', text)
                self.assertIn('max_output_tokens large enough for the new text to avoid truncation', text)
                self.assertIn('If a hash does not match, stop and report it', text)
                if phase == 'objection':
                    self.assertIn('Read both frozen reports in one batch', text)
                    self.assertIn('verify equal SHA256 hashes, and print only the hash and match result', text)
                    self.assertIn('other advocate\'s complete report and SHA256 hash exactly once', text)
                    self.assertNotIn('fresh judge', text)
                elif phase == 'response':
                    self.assertIn('Read the supplied frozen reports and objections for verification', text)
                    self.assertIn('verify the other report against the SHA256 hash printed when you first read it', text)
                    self.assertIn('Print only the NEW opponent objection in full', text)
                    self.assertNotIn('fresh judge', text)
                else:
                    self.assertIn('fresh judge, read all six supplied reports, objections and responses once', text)
                    self.assertIn('you do not have the advocates\' private session context', text)
                self.assertIn('do not start exploratory web research', text)
                self.assertIn('if web is allowed', text)
                self.assertIn('Hosted web and direct network access are disabled.', text)
                self.assertNotIn('Research writing checkpoint:', text)
                self.assertIn('remaining stage tokens: ' + str(target), text)
        participant.close()

    def test_context_reuse_rules_reach_each_turn_in_same_original_session(self):
        self.prompts = {'research': 'Original research task.',
            'objection': 'Original task: read both reports and write objections.',
            'response': 'Original task: read reports and objections, then respond.'}
        self.plan.stage_contracts = {name: {'prompt_sha256': run.digest(text.encode()),
            'token_target': 400, 'max_seconds': 60} for name, text in self.prompts.items()}
        original = json.dumps([self.plan.stage_contracts, self.plan.limits, self.plan.selections], sort_keys=True)
        participant, server = self.create()
        for phase in self.prompts:
            self.assertEqual(self.stage(participant, phase)['status'], 'completed')
        turns = [params for method, params in server.calls if method == 'turn/start']
        self.assertEqual({turn['threadId'] for turn in turns}, {'thread1'})
        for phase, turn in zip(self.prompts, turns):
            text = turn['input'][0]['text']
            self.assertTrue(text.startswith(self.prompts[phase] + '\n\n<experiment_runtime>'))
            self.assertIn('early_finalization_v2', text)
        self.assertIn('Read both frozen reports', turns[1]['input'][0]['text'])
        self.assertIn('Print only the NEW opponent objection', turns[2]['input'][0]['text'])
        self.assertEqual(original, json.dumps([self.plan.stage_contracts, self.plan.limits,
                                               self.plan.selections], sort_keys=True))
        report = participant.close()
        self.assertEqual(report['monitor']['recorded_tokens'], 540)

    def test_only_explicit_new_handoffs_may_extend_frozen_hashes(self):
        participant, _ = self.create()
        self.assertEqual(self.stage(participant, 'research')['status'], 'completed')
        handoff = self.plan.workspace / 'incoming/report.md'
        handoff.write_text('Approved opponent report.')
        self.plan.hashes[str(handoff)] = run.file_digest(handoff)
        result = self.stage(participant, 'objections', [handoff])
        self.assertEqual(result['status'], 'completed', result)
        self.assertIn(str(handoff), participant.accepted_hashes)
        participant.close()

    def test_old_hash_cannot_be_rebased(self):
        participant, _ = self.create()
        self.stage(participant, 'research')
        task = self.plan.workspace / 'inputs/task.md'
        task.write_text('New unapproved task.')
        self.plan.hashes[str(task)] = run.file_digest(task)
        result = self.stage(participant, 'objections')
        self.assertEqual(result['status'], 'failed')
        self.assertIn('hashes', result['reason'])
        self.assertEqual(participant.close()['status'], 'failed')

    def test_unselected_handoff_hash_rejected(self):
        participant, _ = self.create()
        self.stage(participant, 'research')
        extra = self.plan.workspace / 'incoming/extra.md'
        extra.write_text('not selected')
        self.plan.hashes[str(extra)] = run.file_digest(extra)
        self.assertEqual(self.stage(participant, 'objections')['status'], 'failed')
        participant.close()

    def test_stage_target_stop_is_terminal_without_global_reset(self):
        self.plan.stage_contracts['research']['token_target'] = 150
        participant, server = self.create()
        result = self.stage(participant, 'research')
        self.assertEqual(result['status'], 'stopped', result)
        self.assertEqual(result['monitor']['recorded_tokens'], 180)
        self.assertEqual(result['monitor']['token_target'], 1500)
        with self.assertRaises(ValueError): self.stage(participant, 'objections')
        self.assertTrue(server.closed)
        self.assertEqual(participant.close()['monitor']['accounting_status'], 'uncertain')

    def test_stage_active_deadline_does_not_reset_or_exhaust_role_wall_clock(self):
        self.plan.stage_contracts['research']['max_seconds'] = .0001
        participant, server = self.create()
        result = self.stage(participant, 'research')
        self.assertEqual(result['status'], 'stopped', result)
        self.assertEqual(result['reason'], 'Stage active-time limit reached.')
        self.assertNotIn('time_limit', result['monitor']['stop_reasons'])
        self.assertLess(result['monitor']['elapsed_seconds'], 300)
        self.assertTrue(server.closed)
        self.assertEqual(participant.close()['status'], 'failed')

    def test_cancellation_interrupts_active_peer_and_preserves_partial_outputs(self):
        participant, server = self.create()
        self.stage(participant, 'research')
        server.cancel_callback = lambda: participant.cancel('Peer failed')
        result = self.stage(participant, 'objections')
        self.assertEqual(result['status'], 'stopped', result)
        self.assertTrue(server.closed)
        self.assertTrue((self.plan.workspace / 'outputs/stage2.md').exists())
        self.assertTrue(any(v.get('method') == 'turn/interrupt' for v in server.sent))
        self.assertEqual(participant.close()['status'], 'failed')

    def test_cancellation_callback_stops_idle_peer(self):
        cancelled = [False]
        participant, server = self.create(cancellation=lambda: cancelled[0])
        self.stage(participant, 'research')
        cancelled[0] = True
        self.assertEqual(participant.idle_poll()['status'], 'failed')
        self.assertTrue(server.closed)
        self.assertEqual(participant.close()['status'], 'failed')

    def test_global_wall_time_includes_idle_barrier_wait(self):
        participant, server = self.create()
        result = self.stage(participant, 'research')
        stage_elapsed = result['stage_usage']['elapsed_seconds']
        self.clock.now += 301
        self.assertEqual(participant.idle_poll()['status'], 'failed')
        self.assertTrue(server.closed)
        self.assertEqual(participant.stage_snapshot()['elapsed_seconds'], stage_elapsed)
        self.assertIn('time_limit', participant.close()['monitor']['stop_reasons'])

    def test_late_new_receipt_invalidates_closed_stage_before_handoff(self):
        participant, server = self.create()
        self.stage(participant, 'research')
        server.receipt(1, 3)
        result = participant.idle_poll()
        self.assertEqual(result['status'], 'failed', result)
        self.assertIn('already reconciled', result['reason'])
        with self.assertRaises(ValueError): self.stage(participant, 'objections')
        self.assertEqual(participant.close()['status'], 'failed')

    def test_missing_stage_receipt_preserves_final_but_blocks_next_stage(self):
        participant, _ = self.create('missing_receipt')
        self.stage(participant, 'research')
        result = self.stage(participant, 'objections')
        self.assertEqual(result['status'], 'failed', result)
        self.assertFalse(result['receipts_reconciled'])
        self.assertEqual(result['final_response'], 'Stage 2 complete.')
        self.assertTrue((self.plan.audit / 'stages/objections/final_response.md').exists())
        self.assertEqual(participant.close()['monitor']['accounting_status'], 'uncertain')

    def test_no_response_identity_on_interruption_still_closes_transport(self):
        participant, server = self.create('lost_turn_response')
        result = self.stage(participant, 'research')
        self.assertEqual(result['status'], 'failed')
        self.assertTrue(server.closed)
        self.assertIsNone(participant.current)
        self.assertEqual(participant.close()['monitor']['accounting_status'], 'uncertain')

    def test_stage_inputs_changed_during_work_fail_and_do_not_continue(self):
        participant, _ = self.create('mutated_input')
        self.stage(participant, 'research')
        self.assertEqual(self.stage(participant, 'objections')['status'], 'failed')
        self.assertEqual(participant.close()['status'], 'failed')

    def test_changed_prompt_or_allowance_or_order_cannot_start_a_turn(self):
        participant, server = self.create()
        for stage, prompt, tokens, seconds in [('research', 'changed', 400, 60),
                ('research', self.prompts['research'], 401, 60), ('reply', self.prompts['reply'], 400, 60)]:
            with self.assertRaises(ValueError): participant.run_stage(stage, prompt, tokens, seconds)
        self.assertEqual(server.turn_number, 0)
        participant.close()

    def test_contract_allocations_cannot_exceed_role_limit(self):
        self.plan.limits['token_target'] = 1000
        with self.assertRaises(ValueError):
            persistent.PersistentParticipant(self.plan, transport_factory=lambda _: None, clock=self.clock, smoke=smoke)

    def test_close_is_idempotent_and_run_is_not_resumable(self):
        participant, _ = self.create()
        self.stage(participant, 'research')
        report = participant.close()
        self.assertEqual(report['status'], 'failed')
        self.assertIs(participant.close(), report)
        with self.assertRaises(ValueError): participant.start()
        with self.assertRaises(ValueError): self.stage(participant, 'objections')

    def test_public_status_distinguishes_stage_and_role_allowances(self):
        participant, _ = self.create()
        self.stage(participant, 'research')
        state = json.loads((self.plan.workspace / 'usage_status.json').read_text())
        self.assertEqual(state['role_remaining_tokens'], 1320)
        self.assertEqual(state['stage']['remaining_tokens'], 220)
        self.assertFalse(state['stage']['active'])
        self.assertTrue(state['role_wall_time_includes_idle'])
        self.assertNotIn('response_receipts', state)
        participant.close()

    def test_public_status_failure_rewrites_private_stage_outcome(self):
        participant, _ = self.create()
        original = participant.save_monitor
        def fail_only_after_completed_stage():
            if participant.stage_results:
                raise ValueError('Synthetic public feedback failure')
            return original()
        participant.save_monitor = fail_only_after_completed_stage
        result = self.stage(participant, 'research')
        self.assertEqual(result['status'], 'failed')
        saved = json.loads((self.plan.audit / 'stages/research/stage_report.json').read_text())
        self.assertEqual(saved['status'], 'failed')
        self.assertFalse(saved['receipts_reconciled'])
        self.assertEqual(participant.close()['status'], 'failed')

    def test_existing_stage_directory_is_not_overwritten(self):
        existing = self.plan.audit / 'stages/research'
        existing.mkdir(parents=True)
        report = existing / 'stage_report.json'
        report.write_text('prior evidence')
        participant, _ = self.create()
        result = self.stage(participant, 'research')
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(report.read_text(), 'prior evidence')
        participant.close()

    def test_in_memory_role_settings_cannot_be_widened(self):
        participant, server = self.create()
        self.plan.limits['token_target'] = 99999
        result = self.stage(participant, 'research')
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(server.turn_number, 0)
        self.assertEqual(participant.close()['status'], 'failed')


if __name__ == '__main__': unittest.main()
