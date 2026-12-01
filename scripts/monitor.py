"""Recorded usage accounting and an opt-in process supervisor; no CLI entrypoint.

The app-server notification fields were checked against the local Codex 0.172.0
generated ThreadTokenUsageUpdatedNotification schema. Native response receipt
fields follow the earlier local session_runner.py adapter. They still require a
live adapter check before enabling research. No import starts a process or call.
"""
import json
import math
import os
from pathlib import Path
import selectors
import secrets
import signal
import stat
import subprocess
import time

METRIC = 'input_tokens - cached_input_tokens + output_tokens'
KEYS = ('input_tokens', 'cached_input_tokens', 'output_tokens',
        'reasoning_output_tokens', 'total_tokens')
CAMEL = ('inputTokens', 'cachedInputTokens', 'outputTokens',
         'reasoningOutputTokens', 'totalTokens')


def validate_settings(token_target, max_seconds):
    if type(token_target) is not int or token_target <= 0:
        raise ValueError('Token target must be a positive integer.')
    if (type(max_seconds) not in (int, float) or not math.isfinite(max_seconds)
            or max_seconds <= 0):
        raise ValueError('Maximum seconds must be a positive finite number.')
    return {'schema_version': 1, 'token_target': token_target,
            'max_seconds': max_seconds, 'metric': METRIC,
            'limit_kind': 'soft_recorded_usage', 'billing_equivalent': False}


def usage(value, camel=False):
    if not isinstance(value, dict):
        raise ValueError('Usage must be an object.')
    result = {key: value.get(source) for key, source in zip(KEYS, CAMEL if camel else KEYS)}
    if any(type(n) is not int or n < 0 for n in result.values()):
        raise ValueError('Usage requires all five nonnegative integer counters.')
    if result['cached_input_tokens'] > result['input_tokens']:
        raise ValueError('Cached input exceeds input tokens.')
    if result['reasoning_output_tokens'] > result['output_tokens']:
        raise ValueError('Reasoning tokens exceed output tokens.')
    if result['total_tokens'] != result['input_tokens'] + result['output_tokens']:
        raise ValueError('Total tokens disagree with input plus output.')
    return result


def charge(value):
    return value['input_tokens'] - value['cached_input_tokens'] + value['output_tokens']


def zero():
    return dict.fromkeys(KEYS, 0)


def plus(left, right):
    return {key: left[key] + right[key] for key in KEYS}


def _identity(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('Missing usage identity.')
    return value


class UsageMonitor:
    """Receipts are charges; cumulative observations are checks, never new charges.

    A fresh monitor is for one fresh session. Resuming/replaying without the
    complete ledger is unsupported. Uncertainty requests a stop rather than
    inventing a corrected count. Reported usage is not subscription billing.
    """
    def __init__(self, token_target, max_seconds, thread_id=None, *, clock=time.monotonic):
        self.settings = validate_settings(token_target, max_seconds)
        self.thread_id = _identity(thread_id) if thread_id is not None else None
        self.session_id = None
        self.clock = clock
        self.started = clock()
        self.ended = None
        self.receipts = {}
        self.turn_totals = {}
        self.totals = zero()
        self.observations = {}
        self.stop_reasons = []
        self.uncertainties = []
        self.finished = False
        self.exit_code = None

    def _stop(self, reason, uncertain=False):
        if reason not in self.stop_reasons:
            self.stop_reasons.append(reason)
        if uncertain and reason not in self.uncertainties:
            self.uncertainties.append(reason)

    def _thread(self, value):
        value = _identity(value)
        if self.thread_id is None:
            self.thread_id = value
        elif self.thread_id != value:
            raise ValueError('Unexpected thread identity.')

    def _receipt(self, value):
        self._thread(value.get('thread_id'))
        session = _identity(value.get('session_id'))
        if self.session_id is None:
            self.session_id = session
        elif self.session_id != session:
            raise ValueError('Unexpected session identity.')
        response, turn = _identity(value.get('response_id')), _identity(value.get('turn_id'))
        current = usage(value.get('usage'))
        turn_total = usage(value.get('turn_token_usage'))
        thread_total = usage(value.get('thread_token_usage'))
        receipt = {'response_id': response, 'turn_id': turn, 'usage': current,
                   'turn_token_usage': turn_total, 'thread_token_usage': thread_total}
        if response in self.receipts:
            if self.receipts[response] != receipt:
                raise ValueError('Conflicting duplicate response receipt.')
            return False
        # Preserve a valid charge even when the summary reveals a missing receipt.
        self.receipts[response] = receipt
        self.totals = plus(self.totals, current)
        self.turn_totals[turn] = plus(self.turn_totals.get(turn, zero()), current)
        self._observe(thread_total, 'receipt_thread_total')
        if self.turn_totals[turn] != turn_total or self.totals != thread_total:
            self._stop('receipt_cumulative_mismatch', uncertain=True)
        return True

    def _observe(self, value, source):
        previous = self.observations.get(source)
        # A decreasing field is not permission to reset the session allowance.
        if previous is not None and any(value[k] < previous[k] for k in KEYS):
            self._stop('usage_counter_reset', uncertain=True)
            return False
        if previous is not None:
            try:
                usage({key: value[key] - previous[key] for key in KEYS})
            except ValueError:
                self._stop('usage_cumulative_correction', uncertain=True)
                return False
        self.observations[source] = value
        return value != previous

    def consume(self, event):
        if self.finished:
            raise ValueError('Cannot append usage after finalization.')
        changed = False
        try:
            if not isinstance(event, dict):
                raise ValueError('Event must be an object.')
            if event.get('type') == 'token_usage_record':
                changed = self._receipt(event['payload'])
            elif event.get('method') == 'thread/tokenUsage/updated':
                params = event['params']
                self._thread(params.get('threadId'))
                _identity(params.get('turnId'))
                counters = params['tokenUsage']
                # Validate last as well, but never charge it in addition to total.
                usage(counters['last'], camel=True)
                changed = self._observe(usage(counters['total'], camel=True), 'app_server')
            elif (event.get('type') == 'event_msg'
                  and isinstance(event.get('payload'), dict)
                  and event['payload'].get('type') == 'token_count'):
                info = event['payload'].get('info')
                if info is not None:
                    usage(info['last_token_usage'])
                    changed = self._observe(usage(info['total_token_usage']), 'native_token_count')
        except (KeyError, TypeError, AttributeError, ValueError):
            # No raw event/exception text enters logs or public status.
            self._stop('invalid_usage_event', uncertain=True)
            changed = True
        self.tick()
        return changed

    def observed_count(self):
        return max([charge(self.totals)] + [charge(v) for v in self.observations.values()])

    def tick(self):
        if self.finished:
            return bool(self.stop_reasons)
        if self.observed_count() >= self.settings['token_target']:
            self._stop('token_target')
        if self.clock() - self.started >= self.settings['max_seconds']:
            self._stop('time_limit')
        return bool(self.stop_reasons)

    def finish(self, exit_code=0, interrupted=False):
        if self.finished:
            return self.snapshot()
        self.tick()
        self.exit_code = exit_code
        if interrupted:
            self._stop('interrupted_unreported_usage_possible', uncertain=True)
        if exit_code != 0:
            self._stop('process_failed', uncertain=True)
        if not self.receipts:
            self._stop('missing_response_receipts', uncertain=True)
        if any(value != self.totals for value in self.observations.values()):
            self._stop('unreconciled_cumulative_usage', uncertain=True)
        self.ended = self.clock()
        self.finished = True
        return self.snapshot()

    def snapshot(self):
        now = self.ended if self.ended is not None else self.clock()
        used = self.observed_count()
        return {**self.settings, 'thread_id': self.thread_id, 'session_id': self.session_id,
                'recorded_tokens': charge(self.totals), 'guarded_tokens': used,
                'remaining_tokens': max(0, self.settings['token_target'] - used),
                'overshoot_tokens': max(0, used - self.settings['token_target']),
                'totals': dict(self.totals), 'receipt_count': len(self.receipts),
                'response_receipts': list(self.receipts.values()),
                'observations': {k: dict(v) for k, v in self.observations.items()},
                'unreconciled_guard_tokens': max(0, used - charge(self.totals)),
                'elapsed_seconds': max(0, now - self.started),
                'stop_requested': bool(self.stop_reasons), 'stop_reasons': list(self.stop_reasons),
                'uncertainty_reasons': list(self.uncertainties),
                'accounting_status': ('uncertain' if self.uncertainties else
                                      'recorded_reconciled' if self.finished else
                                      'recording' if self.receipts else 'awaiting_usage'),
                'finished': self.finished, 'exit_code': self.exit_code,
                'usage_complete_for_billing': False,
                'coverage': 'Recorded completed responses only; unreported or in-flight usage is not measured.'}

    def public_snapshot(self):
        snap = self.snapshot()
        return {key: snap[key] for key in ('metric', 'token_target', 'max_seconds',
                'limit_kind', 'recorded_tokens', 'guarded_tokens', 'remaining_tokens',
                'overshoot_tokens', 'elapsed_seconds', 'accounting_status',
                'stop_requested', 'coverage')}


def _open_parent(path):
    """Walk with directory descriptors so participant symlink swaps cannot redirect writes."""
    path = Path(os.path.abspath(os.fspath(path)))
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for component in path.parent.parts[1:]:
            next_fd = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return path, fd
    except BaseException:
        os.close(fd)
        raise


def write_snapshot(path, value):
    """Atomically publish sanitized status through a pinned real directory."""
    try:
        path, directory = _open_parent(path)
    except OSError as exc:
        raise ValueError('Snapshot parent must be an existing real directory.') from exc
    name = '.' + path.name + '.' + secrets.token_hex(12)
    try:
        try:
            existing = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
            if not stat.S_ISREG(existing.st_mode):
                raise ValueError('Snapshot destination must be a regular file.')
        except FileNotFoundError:
            pass
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
        with os.fdopen(fd, 'w') as handle:
            json.dump(value, handle, indent=2, allow_nan=False)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path.name, src_dir_fd=directory, dst_dir_fd=directory)
    finally:
        try:
            os.unlink(name, dir_fd=directory)
        except FileNotFoundError:
            pass
        os.close(directory)


class ReceiptLogTail:
    """Read one explicitly selected private log, never discover or scan sessions.

    Caller must establish that the path is in the experiment's private control
    directory. Replacement, truncation and invalid or unfinished JSON fail closed.
    A not-yet-created file is pending, not evidence of zero usage.
    """
    def __init__(self, path):
        self.path = Path(os.path.abspath(os.fspath(path)))
        self.identity = None
        self.offset = 0
        self.pending = b''
        self.failed = False

    def poll(self):
        if self.failed:
            raise ValueError('Receipt log previously failed validation.')
        try:
            path, directory = _open_parent(self.path)
        except FileNotFoundError:
            if self.identity is None:
                return []
            raise ValueError('Receipt log disappeared.')
        except OSError as exc:
            raise ValueError('Receipt log parent changed or is a symlink.') from exc
        try:
            try:
                fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=directory)
            except FileNotFoundError:
                if self.identity is None:
                    return []
                raise ValueError('Receipt log disappeared.')
            except OSError as exc:
                raise ValueError('Receipt log is unavailable or a symlink.') from exc
            with os.fdopen(fd, 'rb') as handle:
                info = os.fstat(handle.fileno())
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError('Receipt log must be a regular file.')
                identity = (info.st_dev, info.st_ino)
                if self.identity is not None and identity != self.identity:
                    raise ValueError('Receipt log was replaced.')
                if info.st_size < self.offset:
                    raise ValueError('Receipt log was truncated.')
                self.identity = identity
                handle.seek(self.offset)
                result = []
                remaining = 1024 * 1024
                while remaining > 0:
                    block = handle.read(min(65536, remaining))
                    if not block:
                        break
                    remaining -= len(block)
                    self.offset += len(block)
                    self.pending += block
                    while b'\n' in self.pending:
                        line, self.pending = self.pending.split(b'\n', 1)
                        if len(line) > 1024 * 1024:
                            self.failed = True
                            return result
                        if line.strip():
                            try:
                                result.append(json.loads(line))
                            except (ValueError, UnicodeError):
                                self.failed = True
                                return result
                    if len(self.pending) > 1024 * 1024:
                        self.failed = True
                        return result
                return result
        finally:
            os.close(directory)

    def finish(self):
        # A bounded drain prevents an untrusted writer from keeping shutdown open.
        for _ in range(32):
            before = self.offset
            for event in self.poll():
                yield event
            if self.offset == before:
                if self.pending.strip():
                    raise ValueError('Receipt log ends with an incomplete event.')
                return
        raise ValueError('Receipt log exceeded the final drain bound.')


def replay_log(path, *, token_target, max_seconds, on_update=None):
    """Offline accounting check; its elapsed time measures replay, not the original run."""
    monitor = UsageMonitor(token_target, max_seconds)
    reader = ReceiptLogTail(path)
    try:
        for event in reader.finish():
            monitor.consume(event)
            if on_update is not None:
                on_update(monitor.snapshot())
    except (ValueError, UnicodeError, OSError):
        monitor._stop('invalid_receipt_log', uncertain=True)
    snapshot = monitor.finish()
    snapshot.update({'source_mode': 'offline_replay', 'historical_elapsed_time_verified': False})
    return snapshot


def supervise(command, *, cwd, env, token_target, max_seconds, status_path,
              public_status_path=None, thread_id=None, on_update=None,
              grace_seconds=0.25, poll_seconds=0.05, receipt_log=None):
    """Supervise a JSONL event producer. This is an adapter, not a launch command.

    Caller must supply an already authorized command, clean environment and cwd.
    Raw stdout/stderr are not persisted. Tests use synthetic Python children only.
    A future Codex adapter must select its private receipt_log explicitly, or
    supply receipt events on stdout. Exec summaries alone cannot certify usage.
    Interruption signals the local process group. Detached processes and remote
    in-flight computation are not guaranteed to stop with that signal.
    """
    if (not isinstance(command, (list, tuple)) or not command
            or any(not isinstance(x, str) or not x for x in command)):
        raise ValueError('An explicit argv command is required.')
    if (type(grace_seconds) not in (int, float) or not math.isfinite(grace_seconds)
            or grace_seconds < 0 or type(poll_seconds) not in (int, float)
            or not math.isfinite(poll_seconds) or poll_seconds <= 0):
        raise ValueError('Invalid supervisor timing.')
    monitor = UsageMonitor(token_target, max_seconds, thread_id)
    process = None
    selector = selectors.DefaultSelector()
    buffer = b''
    stopping_at = None
    tail = ReceiptLogTail(receipt_log) if receipt_log is not None else None

    def publish():
        snapshot = monitor.snapshot()
        write_snapshot(status_path, snapshot)
        if public_status_path is not None:
            write_snapshot(public_status_path, monitor.public_snapshot())
        if on_update is not None:
            on_update(snapshot)

    def signal_group(sig):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass

    try:
        publish()  # Fail before process creation if status cannot be saved.
        process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   start_new_session=True)
        os.set_blocking(process.stdout.fileno(), False)
        selector.register(process.stdout, selectors.EVENT_READ)
        while selector.get_map() or process.poll() is None:
            if tail is not None:
                try:
                    events = tail.poll()
                    for event in events:
                        monitor.consume(event)
                    if events:
                        publish()
                except (ValueError, UnicodeError, OSError):
                    monitor._stop('invalid_receipt_log', uncertain=True)
            if monitor.tick() and stopping_at is None:
                stopping_at = time.monotonic()
                signal_group(signal.SIGTERM)
                publish()
            if stopping_at is not None and time.monotonic() - stopping_at >= grace_seconds:
                signal_group(signal.SIGKILL)
            for key, _ in selector.select(poll_seconds):
                block = os.read(key.fd, 65536)
                if not block:
                    selector.unregister(key.fileobj)
                    continue
                buffer += block
                if len(buffer) > 1024 * 1024:
                    monitor._stop('oversized_event', uncertain=True)
                    buffer = b''
                    continue
                while b'\n' in buffer:
                    line, buffer = buffer.split(b'\n', 1)
                    if not line.strip():
                        continue
                    try:
                        monitor.consume(json.loads(line))
                    except (ValueError, UnicodeError):
                        monitor._stop('invalid_event_stream', uncertain=True)
                    publish()
            if not selector.get_map() and process.poll() is not None:
                break
        if buffer.strip():
            monitor._stop('truncated_event_stream', uncertain=True)
        if tail is not None:
            try:
                for event in tail.finish():
                    monitor.consume(event)
            except (ValueError, UnicodeError, OSError):
                monitor._stop('invalid_receipt_log', uncertain=True)
        monitor.finish(exit_code=process.wait(), interrupted=stopping_at is not None)
        publish()
        return monitor.snapshot()
    except BaseException:
        monitor._stop('supervisor_failure', uncertain=True)
        if process is not None:
            signal_group(signal.SIGTERM)
            try:
                process.wait(timeout=grace_seconds)
            except subprocess.TimeoutExpired:
                signal_group(signal.SIGKILL)
                process.wait(timeout=5)
        monitor.finish(exit_code=process.returncode if process is not None else None, interrupted=True)
        try:
            publish()
        except Exception:
            pass
        raise
    finally:
        selector.close()
        if process is not None and process.stdout is not None:
            process.stdout.close()
