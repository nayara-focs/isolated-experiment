"""Offline monitor tests. All subprocesses are synthetic Python event producers.

Notification fixture names match the Codex 0.172.0 generated protocol schema.
Receipt fixtures match the native token_usage_record adapter in the earlier
local session_runner.py. No test accesses a Codex session or credentials.
"""
import importlib.util
import json
import os
from pathlib import Path
import signal
import stat
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

PATH = Path(__file__).resolve().parents[1] / 'scripts' / 'monitor.py'
spec = importlib.util.spec_from_file_location('isolated_monitor_test', PATH)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def usage(i=100, cached=60, output=10, reasoning=2):
    return dict(input_tokens=i, cached_input_tokens=cached, output_tokens=output,
                reasoning_output_tokens=reasoning, total_tokens=i + output)


def receipt(response='r1', turn='t1', current=None, turn_total=None, thread_total=None):
    current = current or usage()
    return {'type': 'token_usage_record', 'payload': {
        'thread_id': 'thread', 'session_id': 'session', 'response_id': response,
        'turn_id': turn, 'usage': current, 'turn_token_usage': turn_total or current,
        'thread_token_usage': thread_total or current}}


def notification(total=None, last=None):
    total = total or usage()
    last = last or total
    camel = lambda v: dict(zip(m.CAMEL, [v[k] for k in m.KEYS]))
    return {'method': 'thread/tokenUsage/updated', 'params': {
        'threadId': 'thread', 'turnId': 't1',
        'tokenUsage': {'last': camel(last), 'total': camel(total)}}}


class AccountingTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.monitor = m.UsageMonitor(1000, 10, clock=lambda: self.now)

    def test_count_cached_and_reasoning_once(self):
        self.monitor.consume(receipt())
        snap = self.monitor.finish()
        self.assertEqual(snap['recorded_tokens'], 50)
        self.assertEqual(snap['totals']['cached_input_tokens'], 60)
        self.assertEqual(snap['totals']['reasoning_output_tokens'], 2)
        self.assertEqual(snap['remaining_tokens'], 950)
        self.assertEqual(snap['accounting_status'], 'recorded_reconciled')
        self.assertFalse(snap['usage_complete_for_billing'])

    def test_many_turns_accumulate_and_duplicates_do_not(self):
        one = receipt()
        self.monitor.consume(one)
        self.assertFalse(self.monitor.consume(one))
        two = usage(200, 100, 20)
        total = m.plus(usage(), two)
        self.monitor.consume(receipt('r2', 't2', two, thread_total=total))
        self.monitor.consume(notification(total, two))
        snap = self.monitor.finish()
        self.assertEqual(snap['recorded_tokens'], 170)
        self.assertEqual(snap['receipt_count'], 2)
        self.assertEqual(snap['uncertainty_reasons'], [])

    def test_conflicting_duplicate_stops_without_double_charge(self):
        self.monitor.consume(receipt())
        self.monitor.consume(receipt(current=usage(output=11)))
        self.assertEqual(self.monitor.snapshot()['recorded_tokens'], 50)
        self.assertIn('invalid_usage_event', self.monitor.snapshot()['uncertainty_reasons'])

    def test_notification_ahead_guards_but_is_not_another_charge(self):
        self.monitor.consume(notification())
        self.assertEqual(self.monitor.snapshot()['guarded_tokens'], 50)
        self.assertEqual(self.monitor.snapshot()['recorded_tokens'], 0)
        self.monitor.consume(receipt())
        self.monitor.consume(notification())
        self.assertEqual(self.monitor.finish()['recorded_tokens'], 50)
        self.assertEqual(self.monitor.snapshot()['unreconciled_guard_tokens'], 0)

    def test_native_and_rpc_same_cumulative_not_double_counted(self):
        self.monitor.consume(receipt())
        self.monitor.consume(notification())
        self.monitor.consume({'type': 'event_msg', 'payload': {'type': 'token_count',
            'info': {'last_token_usage': usage(), 'total_token_usage': usage()}}})
        self.assertEqual(self.monitor.finish()['guarded_tokens'], 50)

    def test_notification_lag_allowed_until_final_reconciliation(self):
        self.monitor.consume(receipt())
        self.monitor.consume(notification())
        two = usage(200, 100, 20)
        total = m.plus(usage(), two)
        self.monitor.consume(receipt('r2', 't2', two, thread_total=total))
        self.assertFalse(self.monitor.snapshot()['stop_requested'])
        self.monitor.consume(notification(total, two))
        self.assertEqual(self.monitor.finish()['uncertainty_reasons'], [])

    def test_notification_only_is_incomplete(self):
        self.monitor.consume(notification())
        snap = self.monitor.finish()
        self.assertEqual(snap['recorded_tokens'], 0)
        self.assertEqual(snap['guarded_tokens'], 50)
        self.assertIn('missing_response_receipts', snap['uncertainty_reasons'])

    def test_receipt_gap_stops_and_preserves_guard(self):
        total = usage(200, 100, 20)
        self.monitor.consume(receipt(thread_total=total))
        snap = self.monitor.finish()
        self.assertEqual(snap['recorded_tokens'], 50)
        self.assertEqual(snap['guarded_tokens'], 120)
        self.assertIn('receipt_cumulative_mismatch', snap['uncertainty_reasons'])

    def test_compaction_does_not_reset_receipt_allowance(self):
        self.monitor.consume(receipt())
        self.monitor.consume({'type': 'compacted', 'payload': {'message': 'not retained'}})
        two = usage(120, 90, 8)
        self.monitor.consume(receipt('r2', 't2', two, thread_total=m.plus(usage(), two)))
        self.assertEqual(self.monitor.finish()['recorded_tokens'], 88)

    def test_counter_decrease_marks_uncertainty_and_keeps_high_water(self):
        self.monitor.consume(notification(usage(200, 100, 20)))
        self.monitor.consume(notification())
        snap = self.monitor.finish()
        self.assertEqual(snap['guarded_tokens'], 120)
        self.assertIn('usage_counter_reset', snap['uncertainty_reasons'])

    def test_cumulative_cache_correction_cannot_restore_allowance(self):
        self.monitor.consume(notification(usage(100, 0, 10)))
        self.monitor.consume(notification(usage(100, 100, 10)))
        snap = self.monitor.finish()
        self.assertEqual(snap['guarded_tokens'], 110)
        self.assertEqual(snap['remaining_tokens'], 890)
        self.assertIn('usage_cumulative_correction', snap['uncertainty_reasons'])

    def test_invalid_counters_fail_closed(self):
        bad = [usage(-1, 0), usage(10, 20), usage(reasoning=11)]
        bad += [{**usage(), 'input_tokens': True}, {**usage(), 'total_tokens': 1}]
        bad += [{k: v for k, v in usage().items() if k != 'output_tokens'}]
        for value in bad:
            with self.subTest(value=value):
                monitor = m.UsageMonitor(1000, 10)
                monitor.consume(receipt(current=value))
                self.assertIn('invalid_usage_event', monitor.snapshot()['uncertainty_reasons'])
                self.assertEqual(monitor.snapshot()['recorded_tokens'], 0)

    def test_foreign_identity_stops(self):
        for key in ('thread_id', 'session_id'):
            with self.subTest(key=key):
                monitor = m.UsageMonitor(1000, 10)
                monitor.consume(receipt())
                event = receipt('r2')
                event['payload'][key] = 'foreign'
                monitor.consume(event)
                self.assertTrue(monitor.snapshot()['stop_requested'])

    def test_invalid_event_shapes_do_not_raise_or_expose_text(self):
        for event in ([], {'type': 'token_usage_record', 'payload': []},
                      {'method': 'thread/tokenUsage/updated', 'params': 'secret'}):
            self.monitor.consume(event)
        self.assertIn('invalid_usage_event', self.monitor.snapshot()['uncertainty_reasons'])
        self.assertNotIn('secret', json.dumps(self.monitor.snapshot()))

    def test_budget_soft_overshoot_visible_and_sticky(self):
        monitor = m.UsageMonitor(40, 10)
        monitor.consume(receipt())
        snap = monitor.snapshot()
        self.assertEqual(snap['remaining_tokens'], 0)
        self.assertEqual(snap['overshoot_tokens'], 10)
        self.assertIn('token_target', snap['stop_reasons'])

    def test_elapsed_time_limit_without_usage(self):
        self.now = 10
        self.assertTrue(self.monitor.tick())
        self.assertIn('time_limit', self.monitor.snapshot()['stop_reasons'])
        self.assertIn('missing_response_receipts', self.monitor.finish()['uncertainty_reasons'])

    def test_interruption_and_final_missing_usage_are_explicit(self):
        self.monitor.consume(receipt())
        self.assertIn('interrupted_unreported_usage_possible',
                      self.monitor.finish(interrupted=True)['uncertainty_reasons'])
        with self.assertRaises(ValueError):
            self.monitor.consume(receipt())

    def test_public_status_has_no_ids_or_receipts(self):
        self.monitor.consume(receipt())
        snap = self.monitor.public_snapshot()
        self.assertEqual(snap['remaining_tokens'], 950)
        self.assertNotIn('thread_id', snap)
        self.assertNotIn('response_receipts', snap)
        self.assertNotIn('session_id', snap)

    def test_settings_reject_unbounded_or_boolean_limits(self):
        for target, seconds in ((0, 1), (True, 1), (100, 0), (100, True),
                                (100, float('nan')), (100, float('inf'))):
            with self.subTest(target=target, seconds=seconds), self.assertRaises(ValueError):
                m.validate_settings(target, seconds)


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='monitor-unit-')
        self.root = Path(self.temp.name).resolve()
        self.status = self.root / 'status.json'
        self.public = self.root / 'budget.json'
        self.env = {'PATH': '/usr/bin:/bin', 'PYTHONDONTWRITEBYTECODE': '1'}

    def tearDown(self):
        self.temp.cleanup()

    def run_child(self, script, target=1000, seconds=2, callback=None):
        return m.supervise([sys.executable, '-c', script], cwd=self.root, env=self.env,
                           token_target=target, max_seconds=seconds, status_path=self.status,
                           public_status_path=self.public, on_update=callback,
                           poll_seconds=.01, grace_seconds=.05)

    def test_fake_events_saved_atomically_without_content(self):
        events = [receipt(), notification(), {'type': 'message', 'text': 'PRIVATE CONTENT'}]
        code = 'import json\nfor row in ' + repr(events) + ': print(json.dumps(row), flush=True)'
        seen = []
        snap = self.run_child(code, callback=seen.append)
        self.assertEqual(snap['recorded_tokens'], 50)
        self.assertEqual(snap['accounting_status'], 'recorded_reconciled')
        self.assertEqual(json.loads(self.status.read_text()), snap)
        self.assertEqual(json.loads(self.public.read_text())['remaining_tokens'], 950)
        self.assertNotIn('PRIVATE CONTENT', self.status.read_text())
        self.assertEqual(stat.S_IMODE(self.status.stat().st_mode), 0o600)
        self.assertTrue(seen[0]['receipt_count'] == 0 and seen[-1]['finished'])
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ['budget.json', 'status.json'])

    def test_soft_target_terminates_running_child(self):
        code = ('import json,time\nprint(json.dumps(' + repr(receipt()) + '),flush=True)\ntime.sleep(30)')
        before = time.monotonic()
        snap = self.run_child(code, target=40)
        self.assertLess(time.monotonic() - before, 2)
        self.assertEqual(snap['overshoot_tokens'], 10)
        self.assertIn('token_target', snap['stop_reasons'])
        self.assertIn('interrupted_unreported_usage_possible', snap['uncertainty_reasons'])

    def test_silent_child_time_limit_and_missing_usage(self):
        snap = self.run_child('import time; time.sleep(30)', seconds=.1)
        self.assertIn('time_limit', snap['stop_reasons'])
        self.assertIn('missing_response_receipts', snap['uncertainty_reasons'])

    def test_sigterm_ignoring_child_is_killed_after_grace(self):
        code = ('import signal,json,time\n'
                'signal.signal(signal.SIGTERM, signal.SIG_IGN)\n'
                'print(json.dumps(' + repr(receipt()) + '),flush=True)\ntime.sleep(30)')
        before = time.monotonic()
        snap = self.run_child(code, target=40)
        self.assertLess(time.monotonic() - before, 2)
        self.assertEqual(snap['exit_code'], -signal.SIGKILL)
        self.assertIn('interrupted_unreported_usage_possible', snap['uncertainty_reasons'])

    def test_malformed_and_truncated_streams_are_uncertain(self):
        for code, reason in [("print('not json',flush=True)", 'invalid_event_stream'),
                             ("import sys; sys.stdout.write('{')", 'truncated_event_stream')]:
            with self.subTest(reason=reason):
                snap = self.run_child(code)
                self.assertIn(reason, snap['uncertainty_reasons'])

    def test_no_child_started_if_status_path_is_invalid(self):
        self.status.symlink_to(self.root / 'unrelated')
        with patch.object(m.subprocess, 'Popen') as start:
            with self.assertRaises(ValueError):
                self.run_child('pass')
            start.assert_not_called()

    def test_snapshot_parent_symlink_is_refused(self):
        real = self.root / 'real'
        real.mkdir()
        link = self.root / 'alias'
        link.symlink_to(real, target_is_directory=True)
        with self.assertRaises(ValueError):
            m.write_snapshot(link / 'status.json', {'test': True})
        self.assertEqual(list(real.iterdir()), [])

    def test_snapshot_parent_swap_cannot_redirect_write(self):
        directory = self.root / 'public'
        directory.mkdir()
        victim = self.root / 'unrelated'
        victim.mkdir()
        (victim / 'status.json').write_text('keep this')
        displaced = self.root / 'displaced'
        original_replace = os.replace
        def swap_then_replace(source, target, **kwargs):
            directory.rename(displaced)
            directory.symlink_to(victim, target_is_directory=True)
            original_replace(source, target, **kwargs)
        with patch.object(m.os, 'replace', side_effect=swap_then_replace):
            m.write_snapshot(directory / 'status.json', {'tokens': 50})
        self.assertEqual((victim / 'status.json').read_text(), 'keep this')
        self.assertEqual(json.loads((displaced / 'status.json').read_text()), {'tokens': 50})

    def test_supervisor_can_tail_explicit_private_log(self):
        log = self.root / 'native.jsonl'
        code = ('import json,time\n'
                'with open(' + repr(str(log)) + ", 'w') as f:\n"
                ' f.write(json.dumps(' + repr(receipt()) + ")+'\\n'); f.flush()\n"
                'time.sleep(30)')
        snap = m.supervise([sys.executable, '-c', code], cwd=self.root, env=self.env,
                           token_target=40, max_seconds=2, status_path=self.status,
                           receipt_log=log, poll_seconds=.01, grace_seconds=.05)
        self.assertEqual(snap['recorded_tokens'], 50)
        self.assertIn('token_target', snap['stop_reasons'])

    def test_callback_failure_terminates_child_and_preserves_status(self):
        def callback(snap):
            if snap['receipt_count']:
                raise RuntimeError('test callback failure')
        code = 'import json,time; print(json.dumps(' + repr(receipt()) + '),flush=True); time.sleep(30)'
        before = time.monotonic()
        with self.assertRaises(RuntimeError):
            self.run_child(code, callback=callback)
        self.assertLess(time.monotonic() - before, 2)
        self.assertIn('supervisor_failure', json.loads(self.status.read_text())['uncertainty_reasons'])

    def test_descendant_in_process_group_is_stopped(self):
        code = ('import subprocess,sys,time,json\n'
                "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'])\n"
                "open('child.pid','w').write(str(p.pid))\n"
                'print(json.dumps(' + repr(receipt()) + '),flush=True)\ntime.sleep(30)')
        snap = self.run_child(code, target=40)
        pid = int((self.root / 'child.pid').read_text())
        deadline = time.monotonic() + 1
        alive = True
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(.02)
        if alive:
            # A killed descendant can briefly be an unreaped zombie; it is not running.
            state = subprocess_state(pid)
            self.assertIn(state, ('', 'Z'))
        self.assertIn('token_target', snap['stop_reasons'])


class LogTailTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='monitor-log-unit-')
        self.root = Path(self.temp.name).resolve()
        self.path = self.root / 'selected.jsonl'

    def tearDown(self):
        self.temp.cleanup()

    def test_only_selected_path_and_partial_lines(self):
        (self.root / 'other.jsonl').write_text('PRIVATE OTHER CONTENT')
        reader = m.ReceiptLogTail(self.path)
        self.assertEqual(reader.poll(), [])
        text = json.dumps(receipt())
        self.path.write_text(text[:50])
        self.assertEqual(reader.poll(), [])
        with self.path.open('a') as f:
            f.write(text[50:] + '\n')
        self.assertEqual(reader.poll(), [receipt()])
        self.assertEqual(reader.poll(), [])
        self.assertEqual(list(reader.finish()), [])

    def test_truncation_and_replacement_stop(self):
        for mode in ('truncate', 'replace'):
            with self.subTest(mode=mode):
                self.path.write_text(json.dumps(receipt()) + '\n')
                reader = m.ReceiptLogTail(self.path)
                reader.poll()
                if mode == 'truncate':
                    self.path.write_text('')
                else:
                    new = self.root / 'new.jsonl'
                    new.write_text(json.dumps(receipt()) + '\n')
                    os.replace(new, self.path)
                with self.assertRaises(ValueError):
                    reader.poll()

    def test_symlink_and_missing_final_log_are_not_zero_usage_success(self):
        other = self.root / 'other.jsonl'
        other.write_text(json.dumps(receipt()) + '\n')
        self.path.symlink_to(other)
        snap = m.replay_log(self.path, token_target=1000, max_seconds=10)
        self.assertIn('invalid_receipt_log', snap['uncertainty_reasons'])
        self.path.unlink()
        snap = m.replay_log(self.path, token_target=1000, max_seconds=10)
        self.assertIn('missing_response_receipts', snap['uncertainty_reasons'])

    def test_replay_records_completed_receipts_without_launch(self):
        self.path.write_text(json.dumps(receipt()) + '\n' + json.dumps(notification()) + '\n')
        with patch.object(m.subprocess, 'Popen') as start:
            snap = m.replay_log(self.path, token_target=1000, max_seconds=10)
            start.assert_not_called()
        self.assertEqual(snap['recorded_tokens'], 50)
        self.assertEqual(snap['source_mode'], 'offline_replay')
        self.assertFalse(snap['historical_elapsed_time_verified'])

    def test_bad_suffix_preserves_completed_receipts_but_is_uncertain(self):
        for suffix in ('not json\n', '{'):
            with self.subTest(suffix=suffix):
                self.path.write_text(json.dumps(receipt()) + '\n' + suffix)
                snap = m.replay_log(self.path, token_target=1000, max_seconds=10)
                self.assertEqual(snap['recorded_tokens'], 50)
                self.assertIn('invalid_receipt_log', snap['uncertainty_reasons'])


def subprocess_state(pid):
    import subprocess
    result = subprocess.run(['/bin/ps', '-o', 'stat=', '-p', str(pid)],
                            capture_output=True, text=True, check=False)
    return result.stdout.strip()[:1]


if __name__ == '__main__':
    unittest.main()
