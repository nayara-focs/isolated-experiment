#!/usr/bin/env python3
"""One explicitly launched, two turn subscription check. No research launcher."""
import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import queue
import re
import signal
import stat
import subprocess
import threading
import time
from types import SimpleNamespace


SMOKE_TASK = '''# Subscription and token monitoring test

This is a technical setup check, not a research task.

When asked for CHECK_1, reply exactly SMOKE_1_OK.
When asked for CHECK_2, reply exactly SMOKE_2_OK.
Respond only to the current request, then stop.

Do not use tools, browse, delegate, or access files.'''
SAFE_ITEMS = {'userMessage', 'agentMessage', 'reasoning'}

# These are declarations, never permission to execute a tool. The authenticated
# smoke exposed a different inventory than credential-free prompt diagnostics.
# Keep exact whole profiles; unknown or mixed inventories fail closed.
_BASE_OUTER = frozenset({'functions.exec', 'functions.wait',
    'functions.request_user_input', 'functions.request_user_input_async', 'clock.sleep'})
_BASE_NESTED = frozenset({'apply_patch', 'exec_command', 'list_mcp_resource_templates',
    'list_mcp_resources', 'read_mcp_resource', 'view_image', 'write_stdin', 'clock__curr_time'})
DECLARATION_PROFILES = {
    'offline_reviewed_0.172.0': (_BASE_OUTER | {'functions.send_message_to_user_async'}, _BASE_NESTED),
    'live_smoke_reviewed_0.172.0': (_BASE_OUTER, _BASE_NESTED | {'create_goal', 'get_goal', 'update_goal'}),
}


def validate_tool_declaration(value):
    """Accept reviewed startup metadata while still forbidding all tool calls."""
    require(value.get('type') == 'additional_tools' and value.get('role') == 'developer',
            'Unexpected tool declaration role or type.')
    namespaces = value.get('tools')
    require(isinstance(namespaces, list) and namespaces, 'Malformed tool declaration list.')
    names, nested, seen_namespaces = [], [], set()
    for namespace in namespaces:
        require(isinstance(namespace, dict) and namespace.get('type') == 'namespace'
                and isinstance(namespace.get('name'), str)
                and isinstance(namespace.get('description'), str)
                and isinstance(namespace.get('tools'), list) and namespace['tools'],
                'Malformed tool namespace declaration.')
        name = namespace['name']
        require(name in ('functions', 'clock') and name not in seen_namespaces,
                'Unexpected or duplicate tool namespace.')
        seen_namespaces.add(name)
        for tool in namespace['tools']:
            require(isinstance(tool, dict) and isinstance(tool.get('name'), str)
                    and isinstance(tool.get('description'), str), 'Malformed tool declaration.')
            full_name = name + '.' + tool['name']
            require(full_name not in names, 'Duplicate tool declaration.')
            names.append(full_name)
            if full_name == 'functions.exec':
                require(tool.get('type') == 'custom' and isinstance(tool.get('format'), dict),
                        'Unexpected exec declaration shape.')
                nested.extend(re.findall(r'declare const tools: \{ ([a-zA-Z0-9_]+)\(', tool['description']))
            else:
                require(tool.get('type') == 'function' and isinstance(tool.get('parameters'), dict)
                        and type(tool.get('strict')) is bool, 'Unexpected function declaration shape.')
    require(len(nested) == len(set(nested)), 'Duplicate nested tool declaration.')
    for profile, (outer_allowed, nested_allowed) in DECLARATION_PROFILES.items():
        if set(names) == outer_allowed and set(nested) == nested_allowed:
            return {'profile': profile, 'outer_tools': sorted(names), 'nested_tools': sorted(nested),
                'declaration_sha256': hashlib.sha256(json.dumps(
                    namespaces, sort_keys=True, separators=(',', ':')).encode()).hexdigest(),
                'declarations_only': True,
                'limitation': 'Reviewed inventory names and metadata shape; not proof all hosted tools are absent.'}
    raise ValueError('Startup tool declaration inventory differs from the reviewed smoke profiles.')


def module(name):
    path = Path(__file__).resolve().with_name(name + '.py')
    spec = importlib.util.spec_from_file_location('smoke_' + name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def preflight(root, run, *, lab=None, settings_io=None):
    """Read only. Do not provision credentials or start a model/process session."""
    lab, io = lab or module('lab'), settings_io or module('configure_run')
    root = lab.resolve_root(root)
    workspace, state = lab.paths(root, run)
    experiment, audit = root / run, root / run / 'audit'
    setup, _ = io.read_record(audit / 'setup.json')
    require(setup.get('auth_mode') == 'chatgpt' and setup.get('web_enabled') is False,
            'The smoke requires a subscription setup with web disabled.')
    expected = lab.configuration(experiment, workspace, state, False)
    require(lab.configuration_form((state / 'config.toml').read_text(), expected) is not None,
            'Isolation configuration changed; revalidation required.')
    cli = lab.recorded_cli(root, run)
    evidence, _ = io.read_record(audit / 'isolation.json')
    require(lab.load_helper('isolation').evidence_current(
        evidence, experiment, cli, launcher_path=Path(lab.__file__)),
        'Current fresh passed isolation evidence is required.')
    selections, _ = io.read_record(audit / 'launch_settings.json')
    limits = lab.load_monitor_settings(experiment)
    _, limit_bytes = io.read_record(audit / 'monitor_config.json')
    for key, value in {'schema_version': 1, 'status': 'configured_not_started',
                       'auth_mode': 'chatgpt', 'api_fallback': False,
                       'token_limit_is_hard': False, 'research_started': False,
                       'research_launch_allowed': False}.items():
        require(type(selections.get(key)) is type(value) and selections[key] == value,
                'Unexpected launch setting: ' + key)
    require(selections.get('isolation_fingerprint') == evidence['fingerprint'],
            'Saved selections are not bound to this isolation validation.')
    require(selections.get('monitor_config_sha256') == hashlib.sha256(limit_bytes).hexdigest(),
            'Saved monitoring configuration changed.')
    require(all(selections.get(key) == limits[key] for key in ('token_target', 'max_seconds')),
            'Saved limits disagree.')
    require(selections.get('reasoning') in io.REASONING and isinstance(selections.get('model'), str),
            'Explicit model and reasoning settings are required.')
    task_path = workspace / 'inputs/task.md'
    require(not task_path.is_symlink() and task_path.is_file(), 'Missing approved smoke task.')
    task = task_path.read_text()
    require(task.rstrip('\n') == SMOKE_TASK, 'This adapter only accepts the synthetic smoke brief.')
    for name in ('smoke_STARTED.json', 'smoke_monitor.json', 'usage_status.json', 'smoke_report.json'):
        require(not (audit / name).exists() and not (audit / name).is_symlink(),
                'This smoke was already attempted; automatic retry is disabled.')
    frozen = [task_path, state / 'config.toml', audit / 'isolation.json', audit / 'launch_settings.json',
              audit / 'monitor_config.json', Path(lab.__file__), Path(io.__file__), cli,
              Path(__file__)]
    frozen.append(Path(__file__).with_name('execution_lock.py'))
    for helper in ('monitor', 'isolation', 'compatibility'):
        frozen.append(Path(lab.load_helper(helper).__file__))
    return SimpleNamespace(lab=lab, io=io, root=root, run=run, experiment=experiment,
        workspace=workspace, state=state, audit=audit, cli=cli, selections=selections,
        limits=limits, task=task, expected=expected,
        hashes={str(path): sha(path) for path in frozen})


def check_frozen(plan):
    require(all(sha(path) == digest for path, digest in plan.hashes.items()),
            'Task, settings, launcher or runtime changed during the smoke.')


def receipt_path(value, state):
    """Use only the new thread's explicit path; never enumerate session history."""
    require(isinstance(value, str) and value, 'New thread did not supply a receipt path.')
    path = Path(value)
    require(path.is_absolute() and '..' not in path.parts, 'Invalid native receipt path.')
    boundary = state / 'sessions'
    require(path.is_relative_to(boundary), 'Native receipt path is outside private sessions.')
    for part in [path, *path.parents]:
        require(not part.is_symlink(), 'Native receipt path contains a symbolic link.')
        if part == state:
            break
    require(path.suffix == '.jsonl', 'Unexpected native receipt file type.')
    return path


def verify_model(catalog, model, effort):
    matches = [item for item in catalog if item.get('model') == model]
    require(len(matches) == 1, 'Exact requested model is absent or ambiguous; no fallback.')
    supported = {item.get('reasoningEffort') for item in matches[0].get('supportedReasoningEfforts', [])}
    require(effort in supported, 'The requested reasoning effort is not listed for this model.')
    return {'model': model, 'reasoning': effort, 'catalog_verified': True}


def turn_prompt(plan, check, monitor):
    require(check in (1, 2), 'Only two smoke checks are supported.')
    status = monitor.snapshot()
    return (plan.task + '\n\nCurrent request: CHECK_' + str(check) + '\n'
            'Recorded remaining allowance: ' + str(status['remaining_tokens']) + ' tokens. '
            'Elapsed allowance remaining: ' + str(max(0, round(
                plan.limits['max_seconds'] - status['elapsed_seconds'], 2))) + ' seconds. '
            'Answer this check only, then stop. Do not use tools.\n')


class AppServer:
    """Small stdio JSON RPC transport, with bounded waits and no raw account log."""
    def __init__(self, plan):
        selections = plan.selections
        command = plan.lab.base_command(plan.cli, plan.workspace, plan.state)
        for key, value in (('model', selections['model']),
                           ('model_reasoning_effort', selections['reasoning']),
                           ('service_tier', 'default')):
            command.extend(['-c', key + '=' + json.dumps(value)])
        command.extend(['app-server', '--strict-config', '--stdio'])
        self.stderr = os.fdopen(os.open(plan.audit / 'smoke_stderr.log',
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), 'wb')
        try:
            self.process = subprocess.Popen(command, cwd=plan.workspace,
                env=plan.lab.environment(plan.workspace, plan.state), stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=self.stderr, text=True, bufsize=1,
                start_new_session=True)
        except BaseException:
            self.stderr.close()
            raise
        self.queue, self.ident = queue.Queue(maxsize=4096), 0
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        try:
            for line in self.process.stdout:
                if len(line) > 1024 * 1024:
                    raise ValueError('Oversize RPC event.')
                self.queue.put(json.loads(line), timeout=1)
        except BaseException:
            try:
                self.queue.put({'transport_error': True}, timeout=1)
            except queue.Full:
                pass
        finally:
            try:
                self.queue.put({'transport_closed': True}, timeout=1)
            except queue.Full:
                pass

    def send(self, value):
        self.process.stdin.write(json.dumps(value) + '\n')
        self.process.stdin.flush()

    def receive(self, timeout=.05):
        try:
            return self.queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def call(self, method, params, callback, guard):
        self.ident += 1
        ident = self.ident
        self.send({'id': ident, 'method': method, 'params': params})
        while True:
            guard()
            event = self.receive()
            if event is None:
                continue
            if event.get('id') == ident and 'method' not in event:
                require('error' not in event and isinstance(event.get('result'), dict),
                        'App server rejected ' + method + '; no retry.')
                return event['result']
            callback(event)

    def close(self):
        try:
            self.process.stdin.close()
            self.process.wait(timeout=.5)
        except (BrokenPipeError, OSError, subprocess.TimeoutExpired):
            if self.process.poll() is None:
                try:
                    os.killpg(self.process.pid, signal.SIGTERM)
                    self.process.wait(timeout=.5)
                except subprocess.TimeoutExpired:
                    os.killpg(self.process.pid, signal.SIGKILL)
                    self.process.wait(timeout=.5)
                except ProcessLookupError:
                    pass
        finally:
            self.stderr.close()
        return self.process.poll()


class Smoke:
    def __init__(self, plan, *, transport_factory=AppServer, clock=time.monotonic, emit=print):
        self.plan, self.factory, self.clock, self.emit = plan, transport_factory, clock, emit
        self.module = plan.lab.load_helper('monitor')
        self.monitor = self.module.UsageMonitor(plan.limits['token_target'],
                                               plan.limits['max_seconds'], clock=clock)
        self.transport = self.tail = self.thread = self.current = None
        self.contexts, self.notifications, self.items, self.completed = {}, {}, {}, {}
        self.turns, self.replies = [], []
        self.requests = 0
        self.started = False
        self.native_meta = False
        self.native_declaration = None
        self.last_snapshot = None

    def save_monitor(self):
        snapshot = self.monitor.snapshot()
        # Save no more often than twice per second unless usage/state changes.
        key = (snapshot['recorded_tokens'], snapshot['guarded_tokens'],
               tuple(snapshot['stop_reasons']), int(snapshot['elapsed_seconds'] * 2))
        if key != self.last_snapshot:
            self.module.write_snapshot(self.plan.audit / 'smoke_monitor.json', snapshot)
            self.module.write_snapshot(self.plan.audit / 'usage_status.json', snapshot)
            self.last_snapshot = key

    def native(self, rows=None):
        for row in (rows if rows is not None else self.tail.poll() if self.tail else []):
            require(isinstance(row, dict), 'Invalid native log event.')
            kind, value = row.get('type'), row.get('payload', {})
            if kind == 'session_meta':
                require(value.get('id') == self.thread and value.get('cwd') == str(self.plan.workspace),
                        'Native session identity differs.')
                self.native_meta = True
            elif kind == 'turn_context':
                require(value.get('model') == self.plan.selections['model']
                    and value.get('effort') == self.plan.selections['reasoning']
                    and value.get('multi_agent_version') == 'disabled'
                    and value.get('cwd') == str(self.plan.workspace)
                    and value.get('approval_policy') == 'never'
                    and value.get('active_permission_profile', {}).get('id') == 'experiment',
                    'Native runtime model, reasoning or permissions differ.')
                require(isinstance(value.get('turn_id'), str), 'Missing native turn identity.')
                self.contexts[value['turn_id']] = True
            elif kind == 'response_item':
                if value.get('type') == 'additional_tools':
                    declaration = validate_tool_declaration(value)
                    require(self.native_declaration is None or self.native_declaration == declaration,
                            'Startup tool declarations changed during the smoke.')
                    self.native_declaration = declaration
                else:
                    require(value.get('type') in ('message', 'reasoning'),
                            'Unexpected native tool or response item; smoke stopped.')
            if kind in ('token_usage_record', 'event_msg'):
                self.monitor.consume(row)
        if self.tail:
            require(not self.tail.failed, 'Native receipt log could not be parsed.')

    def guard(self):
        self.native()
        self.monitor.tick()
        self.save_monitor()
        require(not self.monitor.snapshot()['stop_requested'], 'Recorded usage or elapsed guard stopped the smoke.')

    def event(self, event):
        require(isinstance(event, dict) and not event.get('transport_error')
                and not event.get('transport_closed'), 'App server connection closed unexpectedly.')
        method, params = event.get('method'), event.get('params', {})
        require(not (method and 'id' in event), 'Interactive or tool request is forbidden in this smoke.')
        if self.thread and 'threadId' in params:
            require(params['threadId'] == self.thread, 'Event belongs to another thread.')
        if method == 'thread/tokenUsage/updated':
            self.monitor.consume(event)
            self.notifications[params['turnId']] = self.module.usage(params['tokenUsage']['total'], camel=True)
        elif method in ('item/started', 'item/completed'):
            item = params.get('item', {})
            require(item.get('type') in SAFE_ITEMS, 'Tool or unexpected item detected; smoke stopped.')
            if method == 'item/completed':
                self.items.setdefault(params['turnId'], {})[item['id']] = item
        elif method == 'turn/completed':
            value = params['turn']
            require(value.get('status') == 'completed', 'Turn did not complete successfully.')
            for item in value.get('items', []):
                require(item.get('type') in SAFE_ITEMS, 'Unexpected completed turn item.')
                self.items.setdefault(value['id'], {})[item['id']] = item
            self.completed[value['id']] = value
        elif method == 'error':
            raise ValueError('App server reported an error; no retry.')

    def call(self, method, params):
        return self.transport.call(method, params, self.event, self.guard)

    def start(self):
        self.transport = self.factory(self.plan)
        self.call('initialize', {'clientInfo': {'name': 'isolated_subscription_smoke', 'version': '1'},
                                 'capabilities': {'experimentalApi': True}})
        self.transport.send({'method': 'initialized'})
        effective = self.call('config/read', {'includeLayers': False})['config']
        compatibility = self.plan.lab.load_helper('compatibility')
        required = compatibility.parse_policy(self.plan.expected)
        required.update(model=self.plan.selections['model'],
                        model_reasoning_effort=self.plan.selections['reasoning'], service_tier='default')
        require(not compatibility.compare_controls(required, effective), 'Effective configuration differs.')
        account = self.call('account/read', {'refreshToken': False})
        require(isinstance(account.get('account'), dict)
                and account['account'].get('type') == 'chatgpt', 'Active account is not a ChatGPT subscription.')
        # Account details and tokens are deliberately not saved.
        catalog, cursor, cursors = [], None, set()
        for _ in range(10):
            response = self.call('model/list', {'includeHidden': True, 'limit': 100, 'cursor': cursor})
            catalog.extend(response['data'])
            cursor = response.get('nextCursor')
            if cursor is None:
                break
            require(cursor not in cursors, 'Model catalog pagination repeated.')
            cursors.add(cursor)
        else:
            raise ValueError('Model catalog exceeded the bounded lookup.')
        verify_model(catalog, self.plan.selections['model'], self.plan.selections['reasoning'])
        check_frozen(self.plan)
        response = self.call('thread/start', {'cwd': str(self.plan.workspace),
            'model': self.plan.selections['model'], 'modelProvider': 'openai',
            'serviceTier': 'default', 'approvalPolicy': 'never', 'permissions': 'experiment',
            'allowProviderModelFallback': False, 'ephemeral': False,
            'dynamicTools': [], 'environments': [], 'selectedCapabilityRoots': []})
        require(response.get('model') == self.plan.selections['model']
            and response.get('reasoningEffort') == self.plan.selections['reasoning']
            and response.get('modelProvider') == 'openai'
            and response.get('serviceTier') == 'default'
            and response.get('approvalPolicy') == 'never'
            and response.get('activePermissionProfile', {}).get('id') == 'experiment'
            and response.get('cwd') == str(self.plan.workspace)
            and response.get('instructionSources') == [], 'Resolved thread settings differ.')
        thread = response['thread']
        require(not thread.get('turns') and not thread.get('forkedFromId')
            and not thread.get('attachedToThreadId') and thread.get('ephemeral') is False,
            'A fresh, independent persisted thread is required.')
        self.thread = thread['id']
        self.monitor.thread_id = self.thread
        self.tail = self.module.ReceiptLogTail(receipt_path(thread.get('path'), self.plan.state))
        self.emit('Subscription and exact model settings verified. Starting CHECK_1.')

    def reconciled(self, turn):
        snap = self.monitor.snapshot()
        receipts = [r for r in snap['response_receipts'] if r['turn_id'] == turn]
        known = set(self.turns)
        require(set(self.contexts).issubset(known), 'Unexpected native turn context.')
        require(all(r['turn_id'] in known for r in snap['response_receipts']), 'Unexpected native receipt turn.')
        return (bool(receipts) and self.native_meta and self.native_declaration is not None
                and self.contexts.get(turn) is True
                and self.notifications.get(turn) == snap['totals']
                and all(value == snap['totals'] for value in snap['observations'].values())
                and not snap['stop_requested'])

    def turn(self, number):
        check_frozen(self.plan)
        self.guard()
        prompt = turn_prompt(self.plan, number, self.monitor)
        self.requests += 1  # Count a request even if its response is lost.
        response = self.call('turn/start', {'threadId': self.thread,
            'input': [{'type': 'text', 'text': prompt}],
            'model': self.plan.selections['model'], 'effort': self.plan.selections['reasoning'],
            'serviceTier': 'default', 'permissions': 'experiment', 'approvalPolicy': 'never',
            'environments': []})
        self.current = response['turn']['id']
        require(self.current not in self.turns and len(self.turns) < 2, 'Unexpected repeated turn.')
        self.turns.append(self.current)
        completed_at = None
        while True:
            self.guard()
            event = self.transport.receive()
            if event is not None:
                self.event(event)
            if self.current in self.completed:
                if completed_at is None:
                    completed_at = self.clock()
                if self.reconciled(self.current):
                    break
                require(self.clock() - completed_at < 5, 'Completed turn lacks reconciled receipts; no next turn.')
        items = list(self.items.get(self.current, {}).values())
        finals = [item['text'] for item in items if item['type'] == 'agentMessage'
                  and item.get('phase') == 'final_answer']
        if not finals:
            finals = [item['text'] for item in items if item['type'] == 'agentMessage'][-1:]
        answer = '\n\n'.join(finals)
        require(answer == 'SMOKE_' + str(number) + '_OK', 'Unexpected smoke reply; no next turn.')
        self.replies.append({'check': number, 'reply': answer, 'turn_id': self.current,
                             'recorded_tokens': self.monitor.snapshot()['recorded_tokens'],
                             'receipts_reconciled': True})
        self.current = None
        self.emit(answer + '; ' + str(self.monitor.snapshot()['recorded_tokens']) +
                  ' cumulative recorded tokens, ' + str(self.monitor.snapshot()['remaining_tokens']) + ' remaining.')

    def execute(self):
        with module('execution_lock').guard(self.plan.audit.parent):
            return self._execute_locked()

    def _execute_locked(self):
        """Caller owns the execution guard through final report publication."""
        status, reason, interrupted, exit_code = 'failed', None, False, None
        self.plan.io.publish_record(self.plan.audit / 'smoke_STARTED.json', {
            'schema_version': 1, 'started_utc': datetime.now(timezone.utc).isoformat(),
            'smoke_only': True, 'research_launch_allowed': False,
            'adapter_sha256': sha(__file__), 'immutable_hashes': self.plan.hashes})
        self.started = True
        try:
            check_frozen(self.plan)
            self.start()
            self.turn(1)
            # A second request is only reachable after receipt reconciliation above.
            self.turn(2)
            check_frozen(self.plan)
            status = 'passed'
        except BaseException as exc:
            interrupted = self.requests > len(self.replies)
            reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        finally:
            if self.transport is not None:
                try:
                    exit_code = self.transport.close()
                except BaseException:
                    status, reason, interrupted = 'failed', 'Could not confirm process shutdown.', True
            if self.tail is not None:
                try:
                    self.native(self.tail.finish())
                    if status == 'passed':
                        require(len(self.turns) == 2 and self.reconciled(self.turns[-1]),
                                'Final receipt identities or counters no longer reconcile.')
                except BaseException:
                    status, reason, interrupted = 'failed', 'Final native receipt drain failed.', True
            snapshot = self.monitor.finish(exit_code=exit_code if exit_code is not None else 1,
                                           interrupted=interrupted)
            if snapshot['stop_requested']:
                status = 'failed'
            report = {'schema_version': 1, 'status': status, 'reason': reason,
                'smoke_only': True, 'research_launch_allowed': False,
                'model': self.plan.selections['model'], 'reasoning': self.plan.selections['reasoning'],
                'auth_mode': 'chatgpt', 'api_fallback': False, 'web_enabled': False,
                'model_requests_attempted': self.requests, 'replies': self.replies,
                'native_tool_declaration': self.native_declaration,
                'monitor': snapshot, 'native_exit_code': exit_code,
                'tool_limit': 'Task forbids tools; observable tool use aborts. Built in tool removal is not certified.',
                'scope': 'Two synthetic replies only; this does not validate arbitrary hosted context or research.'}
            self.module.write_snapshot(self.plan.audit / 'smoke_monitor.json', snapshot)
            self.module.write_snapshot(self.plan.audit / 'usage_status.json', snapshot)
            self.module.write_snapshot(self.plan.audit / 'smoke_report.json', report)
        self.emit('Smoke ' + status + '. Report: ' + str(self.plan.audit / 'smoke_report.json'))
        return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True)
    parser.add_argument('--run-live', action='store_true', help='Explicitly start the saved two reply subscription check.')
    parser.add_argument('run')
    args = parser.parse_args(argv)
    try:
        if not args.run_live:
            plan = preflight(args.root, args.run)
            print(json.dumps({'status': 'preview_only', 'model': plan.selections['model'],
                'reasoning': plan.selections['reasoning'], 'limits': plan.limits,
                'checks': ['CHECK_1', 'CHECK_2'], 'model_requests': 0,
                'research_launch_allowed': False}, indent=2))
            return 0
        lab = module('lab')
        root = lab.resolve_root(args.root)
        lab.paths(root, args.run)
        experiment = root / args.run
        with module('execution_lock').guard(experiment):
            plan = preflight(root, args.run)
            require(plan.experiment == experiment, 'Experiment destination changed before launch.')
            return 0 if Smoke(plan)._execute_locked()['status'] == 'passed' else 1
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
