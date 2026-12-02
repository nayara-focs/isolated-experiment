#!/usr/bin/env python3
"""Preview or explicitly launch one prepared arbitrary task, with soft usage guards."""
import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

# Preview must not create helper bytecode caches beside the installed scripts.
sys.dont_write_bytecode = True


def helper(name):
    path = Path(__file__).resolve().with_name(name + '.py')
    spec = importlib.util.spec_from_file_location('task_' + name, path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(content):
    return hashlib.sha256(content).hexdigest()


def safe_bytes(path):
    """Read a bounded regular file, refusing symlinks on every path component."""
    import stat
    path = Path(path)
    require(path.is_absolute() and '..' not in path.parts, 'Expected a canonical absolute path.')
    require(not any(p.is_symlink() for p in [path, *path.parents]), 'File path was redirected.')
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, 'rb') as stream:
        require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), 'Expected a regular file.')
        content = stream.read(16 * 1024 * 1024 + 1)
    require(len(content) <= 16 * 1024 * 1024, 'File exceeds the bounded read size.')
    return content


def file_digest(path):
    """Stream approved inputs and code without imposing a new input-size limit."""
    import stat
    path = Path(path)
    require(path.is_absolute() and '..' not in path.parts, 'Expected a canonical absolute path.')
    require(not any(p.is_symlink() for p in [path, *path.parents]), 'File path was redirected.')
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    result = hashlib.sha256()
    with os.fdopen(descriptor, 'rb') as stream:
        require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), 'Expected a regular file.')
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(chunk)
    return result.hexdigest()


def preflight(settings_path, *, preparation=None):
    """Read-only binding of exact approved settings, copied inputs and local evidence."""
    preparation = preparation or helper('prepare')
    selected = preparation.load_plan(settings_path, require_new=False)
    lab, io, spec = selected.lab, selected.configuration, selected.spec
    experiment, workspace, state = selected.experiment, selected.workspace, selected.state
    audit = experiment / 'audit'
    require(safe_bytes(audit / 'approved_settings.json') == selected.content,
            'experiment.json differs from the prepared approved settings; prepare a new experiment.')
    setup, _ = io.read_record(audit / 'setup.json')
    require(setup.get('auth_mode') == 'chatgpt' and setup.get('web_enabled') is spec['web'],
            'Prepared subscription or web settings differ.')
    records = [entry['record'] for entry in selected.materials]
    require(setup.get('inputs') == records, 'Approved source inputs changed after preparation.')
    copied = []
    for record in records:
        destination = experiment / record['destination']
        require(destination.parent == workspace / 'inputs', 'Unexpected approved input destination.')
        require(file_digest(destination) == record['sha256'], 'A copied approved input changed.')
        copied.append(destination)
    expected = lab.configuration(experiment, workspace, state, spec['web'])
    require(lab.configuration_form(safe_bytes(state / 'config.toml').decode(), expected) is not None,
            'Isolation configuration changed; revalidation required.')
    cli = lab.recorded_cli(selected.root, spec['name'], selected=selected.cli_value)
    evidence, _ = io.read_record(audit / 'isolation.json')
    require(lab.load_helper('isolation').evidence_current(
        evidence, experiment, cli, launcher_path=Path(lab.__file__)),
        'Current fresh passed isolation evidence is required.')
    selections, _ = io.read_record(audit / 'launch_settings.json')
    limits = lab.load_monitor_settings(experiment)
    _, limit_bytes = io.read_record(audit / 'monitor_config.json')
    for key, value in {'schema_version': 1, 'status': 'configured_not_started',
            'auth_mode': 'chatgpt', 'api_fallback': False, 'token_limit_is_hard': False,
            'research_started': False, 'research_launch_allowed': False}.items():
        require(type(selections.get(key)) is type(value) and selections[key] == value,
                'Unexpected saved launch setting: ' + key)
    require(selections.get('isolation_fingerprint') == evidence['fingerprint'],
            'Saved selections are not bound to current isolation evidence.')
    require(selections.get('configuration_writer_sha256') == digest(safe_bytes(Path(io.__file__))),
            'Saved settings refer to a different configuration writer.')
    require(selections.get('monitor_config_sha256') == digest(limit_bytes), 'Monitoring configuration changed.')
    for key in ('model', 'reasoning', 'token_target', 'max_seconds'):
        require(selections.get(key) == spec[key], 'Saved settings differ from experiment.json: ' + key)
    require(all(limits[key] == spec[key] for key in ('token_target', 'max_seconds')), 'Saved limits differ.')
    for name in ('run_STARTED.json', 'run_report.json', 'run_stderr.log', 'final_response.md',
                 'smoke_STARTED.json', 'smoke_monitor.json', 'smoke_report.json', 'smoke_stderr.log',
                 'usage_status.json'):
        require(not (audit / name).exists() and not (audit / name).is_symlink(),
                'This setup was already attempted; use a freshly prepared experiment.')
    frozen = [selected.path, audit / 'approved_settings.json', audit / 'setup.json',
        audit / 'isolation.json', state / 'config.toml', audit / 'launch_settings.json',
        audit / 'monitor_config.json', Path(lab.__file__), Path(io.__file__), Path(preparation.__file__),
        Path(__file__), *copied]
    frozen.append(Path(__file__).with_name('execution_lock.py'))
    for name in ('monitor', 'isolation', 'compatibility', 'smoke'):
        frozen.append(Path(lab.load_helper(name).__file__))
    # The executable may exceed the bounded text-file read size. recorded_cli has
    # already checked its recorded hash; recheck it separately at runtime.
    return SimpleNamespace(lab=lab, io=io, root=selected.root, run=spec['name'], experiment=experiment,
        workspace=workspace, state=state, audit=audit, cli=cli, selections=selections, limits=limits,
        task=next(entry['content'] for entry in selected.materials if entry['record']['role'] == 'task').decode('utf-8'), expected=expected,
        web_enabled=spec['web'], hashes={str(p): file_digest(p) for p in frozen},
        input_names=[Path(r['destination']).name for r in records], settings_path=selected.path)


def check_frozen(plan, *, check_cli=True):
    require(all(file_digest(path) == expected for path, expected in plan.hashes.items()),
            'Approved task, settings, validation, launcher or runtime changed during the run.')
    if check_cli and hasattr(plan, 'root'):
        plan.lab.recorded_cli(plan.root, plan.run, selected=plan.cli)


def runtime_prompt(plan, monitor):
    status = monitor.public_snapshot()
    return (plan.task + '\n\n<experiment_runtime>\n'
        'The task above is the approved task, unchanged. For local source material, use only the supplied inputs in workspace/inputs '
        '(relative to this working directory: inputs/). Approved filenames: ' + ', '.join(plan.input_names) + '.\n'
        'Write deliverable files under outputs/. Save an initial draft early, then improve it. '
        'Reserve enough of your remaining allowance to finish and save the deliverables. '
        'Do not overwrite the operator status file usage_status.json. Inspect that file periodically '
        'and before further research to see the latest recorded remaining tokens and time.\n'
        'Recorded-token metric: input tokens minus cached input tokens plus output tokens; '
        'reasoning is already included in output. This is a soft stop target, not a hard cap or billing meter. '
        'Initial remaining tokens: ' + str(status['remaining_tokens']) + '; elapsed time limit: '
        + str(plan.limits['max_seconds']) + ' seconds. Usage receipts arrive after responses, so '
        'the displayed remaining allowance can lag an in-flight response.\n'
        + ('Hosted web search is allowed. Direct shell network remains disabled.\n' if plan.web_enabled else
           'Web search and direct network access are disabled.\n') +
        'Do not ask follow-up questions, spawn agents, connect integrations, resume other sessions, '
        'or request expanded permissions. Work within the saved policy and the approved task. '
        'If a requirement cannot be met, save partial work and explain the limitation in your final reply. '
        'Finish with a brief final reply identifying the output filenames and remaining limitations.\n'
        '</experiment_runtime>\n')


def local_environments(plan):
    """Bind only the built-in local executor and this participant workspace."""
    workspace = str(plan.workspace)
    return [{'environmentId': 'local', 'cwd': workspace, 'runtimeWorkspaceRoots': [workspace]}]


def verify_local_environment(plan, status, info):
    require(status.get('status') == 'ready', 'The built-in local execution environment is not ready.')
    require(info.get('cwd') == plan.workspace.as_uri(),
            'Local execution environment does not report this exact participant workspace.')
    shell = info.get('shell')
    require(isinstance(shell, dict) and isinstance(shell.get('name'), str)
            and isinstance(shell.get('path'), str), 'Local environment shell metadata is missing.')


def verify_thread_environment(plan, response):
    require(response.get('runtimeWorkspaceRoots') == [str(plan.workspace)],
            'Resolved runtime workspace roots differ from this participant workspace.')
    require(response.get('thread', {}).get('environments') == local_environments(plan),
            'Resolved thread execution environment differs from the explicit local binding.')


def transport_class(smoke):
    class AppServer(smoke.AppServer):
        """Reuse the reviewed RPC framing and bounded process-group shutdown."""
        def __init__(self, plan):
            command = plan.lab.base_command(plan.cli, plan.workspace, plan.state)
            for key, value in (('model', plan.selections['model']),
                    ('model_reasoning_effort', plan.selections['reasoning']), ('service_tier', 'default')):
                command.extend(['-c', key + '=' + json.dumps(value)])
            command.extend(['app-server', '--strict-config', '--stdio'])
            self.stderr = os.fdopen(os.open(plan.audit / 'run_stderr.log',
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), 'wb')
            try:
                self.process = subprocess.Popen(command, cwd=plan.workspace,
                    env=plan.lab.environment(plan.workspace, plan.state), stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=self.stderr, text=True, bufsize=1, start_new_session=True)
            except BaseException:
                self.stderr.close()
                raise
            self.queue, self.ident = queue.Queue(maxsize=4096), 0
            self.reader = threading.Thread(target=self._read, daemon=True)
            self.reader.start()
    return AppServer


SAFE_ITEMS = {'userMessage', 'agentMessage', 'reasoning', 'commandExecution', 'fileChange', 'imageView', 'sleep'}
SAFE_NATIVE_CALLS = {'functions.exec', 'functions.wait', 'clock.sleep'}


def validate_tool_declaration(value, *, smoke, web_enabled):
    """Reviewed real inventories, including the prior authorized research web profile."""
    require(value.get('type') == 'additional_tools' and value.get('role') == 'developer',
            'Unexpected tool declaration role or type.')
    namespaces = value.get('tools')
    require(isinstance(namespaces, list) and namespaces, 'Malformed tool declaration list.')
    names, nested, seen_namespaces = [], [], set()
    for namespace in namespaces:
        require(isinstance(namespace, dict) and namespace.get('type') == 'namespace'
            and isinstance(namespace.get('name'), str) and isinstance(namespace.get('description'), str)
            and isinstance(namespace.get('tools'), list) and namespace['tools'], 'Malformed tool namespace.')
        name = namespace['name']
        require(name in ('functions', 'clock') and name not in seen_namespaces, 'Unreviewed tool namespace.')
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
    profiles = dict(smoke.DECLARATION_PROFILES)
    if web_enabled:
        outer, base_nested = profiles['offline_reviewed_0.172.0']
        profiles['research_web_reviewed_0.171.0'] = (outer, base_nested | {'web__run'})
        # Exact inventory observed in both failed 2026-11-30 web participants.
        # This is an additional reviewed profile, not arbitrary combinations of
        # previously seen tools. Declarations do not expand callable surfaces.
        profiles['live_research_web_reviewed_0.172.0'] = (
            frozenset({'functions.exec', 'functions.wait', 'functions.request_user_input',
                'functions.request_user_input_async', 'functions.send_message_to_user_async', 'clock.sleep'}),
            frozenset({'apply_patch', 'exec_command', 'list_mcp_resource_templates', 'list_mcp_resources',
                'read_mcp_resource', 'view_image', 'write_stdin', 'clock__curr_time', 'create_goal',
                'get_goal', 'update_goal', 'web__run'}))
        # The authorized Luna judge exposed this complete smaller outer
        # inventory on 2026-11-30. It retains the same reviewed nested tools.
        profiles['live_luna_web_reviewed_0.172.0'] = (
            frozenset({'functions.exec', 'functions.wait', 'functions.request_user_input',
                'functions.request_user_input_async', 'clock.sleep'}),
            frozenset({'apply_patch', 'exec_command', 'list_mcp_resource_templates', 'list_mcp_resources',
                'read_mcp_resource', 'view_image', 'write_stdin', 'clock__curr_time', 'create_goal',
                'get_goal', 'update_goal', 'web__run'}))
    for profile, (allowed_outer, allowed_nested) in profiles.items():
        if set(names) == allowed_outer and set(nested) == allowed_nested:
            return {'profile': profile, 'outer_tools': sorted(names), 'nested_tools': sorted(nested),
                'declaration_sha256': digest(json.dumps(namespaces, sort_keys=True, separators=(',', ':')).encode()),
                'declarations_only': True,
                'limitation': 'Reviewed inventory names and metadata shape; not proof all hosted tools are absent.'}
    raise ValueError('Startup tool inventory differs from reviewed general-run profiles.')


class TaskRun:
    def __init__(self, plan, *, transport_factory=None, clock=time.monotonic, emit=print, smoke=None):
        self.plan, self.clock, self.emit = plan, clock, emit
        self.smoke = smoke or helper('smoke')
        self.factory = transport_factory or transport_class(self.smoke)
        self.module = plan.lab.load_helper('monitor')
        self.monitor = self.module.UsageMonitor(plan.limits['token_target'], plan.limits['max_seconds'], clock=clock)
        self.transport = self.tail = self.thread = self.current = None
        self.contexts, self.notifications, self.items, self.completed = {}, {}, {}, {}
        self.turns, self.requests = [], 0
        self.native_meta = False
        self.native_declaration = None
        self.native_calls, self.native_outputs = {}, set()
        self.last_snapshot = self.last_progress = None
        self.last_checked_receipts = 0
        self.final_response = None

    def save_monitor(self):
        snap = self.monitor.snapshot()
        key = (snap['recorded_tokens'], snap['guarded_tokens'], tuple(snap['stop_reasons']),
               snap['accounting_status'], int(snap['elapsed_seconds'] * 2))
        if key != self.last_snapshot:
            self.module.write_snapshot(self.plan.audit / 'usage_status.json', snap)
            self.module.write_snapshot(self.plan.workspace / 'usage_status.json', self.monitor.public_snapshot())
            self.last_snapshot = key
        progress = (snap['recorded_tokens'], snap['guarded_tokens'], tuple(snap['stop_reasons']))
        if progress != self.last_progress:
            self.emit(str(snap['recorded_tokens']) + ' recorded tokens; ' + str(snap['remaining_tokens']) +
                      ' remaining (soft target); ' + str(round(snap['elapsed_seconds'], 1)) + ' seconds elapsed.')
            self.last_progress = progress

    def native_item(self, value):
        kind = value.get('type')
        if kind == 'additional_tools':
            declaration = validate_tool_declaration(value, smoke=self.smoke, web_enabled=self.plan.web_enabled)
            require(self.native_declaration is None or self.native_declaration == declaration,
                    'Startup tool declarations changed during the task.')
            self.native_declaration = declaration
        elif kind in ('custom_tool_call', 'function_call'):
            require(self.native_declaration is not None, 'Tool call arrived before reviewed declarations.')
            name = value.get('name')
            qualified = {'exec': 'functions.exec', 'wait': 'functions.wait', 'sleep': 'clock.sleep'}.get(name, name)
            require(qualified in SAFE_NATIVE_CALLS, 'Unreviewed native tool call.')
            if 'namespace' in value:
                require(value['namespace'] == qualified.split('.')[0], 'Native tool namespace differs.')
            call_id = value.get('call_id')
            require(isinstance(call_id, str) and call_id, 'Tool call lacks identity.')
            require(call_id not in self.native_calls or self.native_calls[call_id] == value,
                    'Tool call identity changed.')
            self.native_calls[call_id] = value
        elif kind in ('function_call_output', 'custom_tool_call_output'):
            require(value.get('call_id') in self.native_calls, 'Tool output has no reviewed prior call.')
            self.native_outputs.add(value['call_id'])
        elif kind == 'web_search_call':
            require(self.plan.web_enabled, 'Hosted web was not approved for this experiment.')
        else:
            require(kind in ('message', 'reasoning'), 'Unexpected native response or tool type.')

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
                self.native_item(value)
            if kind in ('token_usage_record', 'event_msg'):
                self.monitor.consume(row)
        if self.tail:
            require(not self.tail.failed, 'Native receipt log could not be parsed.')

    def guard(self):
        self.native()
        receipt_count = self.monitor.snapshot()['receipt_count']
        if receipt_count != self.last_checked_receipts:
            check_frozen(self.plan, check_cli=False)
            self.last_checked_receipts = receipt_count
        self.monitor.tick()
        self.save_monitor()
        require(not self.monitor.snapshot()['stop_requested'], 'Recorded usage or elapsed guard stopped the task.')

    def validate_item(self, item):
        allowed = SAFE_ITEMS | ({'webSearch'} if self.plan.web_enabled else set())
        require(isinstance(item, dict) and item.get('type') in allowed, 'Unreviewed or disallowed runtime item.')
        require(isinstance(item.get('id'), str), 'Runtime item lacks identity.')

    def event(self, event):
        require(isinstance(event, dict) and not event.get('transport_error') and not event.get('transport_closed'),
                'App server connection closed unexpectedly.')
        method, params = event.get('method'), event.get('params', {})
        require(not (method and 'id' in event), 'Interactive RPC, tool-service or approval request is forbidden.')
        if self.thread and 'threadId' in params:
            require(params['threadId'] == self.thread, 'Event belongs to another thread.')
        if method == 'thread/tokenUsage/updated':
            self.monitor.consume(event)
            self.notifications[params['turnId']] = self.module.usage(params['tokenUsage']['total'], camel=True)
        elif method in ('item/started', 'item/completed'):
            check_frozen(self.plan, check_cli=False)
            item = params.get('item', {})
            self.validate_item(item)
            if method == 'item/completed':
                self.items.setdefault(params['turnId'], {})[item['id']] = item
                self.capture_final()
        elif method == 'turn/completed':
            value = params['turn']
            require(value.get('status') == 'completed', 'Task turn did not complete successfully.')
            for item in value.get('items', []):
                self.validate_item(item)
                self.items.setdefault(value['id'], {})[item['id']] = item
            self.completed[value['id']] = value
            self.capture_final()
        elif method == 'error':
            raise ValueError('App server reported an error; no retry.')

    def capture_final(self):
        finals = [item.get('text') for turn in self.items.values() for item in turn.values()
                  if item['type'] == 'agentMessage' and item.get('phase') == 'final_answer']
        if finals and all(isinstance(text, str) and text.strip() for text in finals):
            self.final_response = '\n\n'.join(finals)

    def call(self, method, params):
        return self.transport.call(method, params, self.event, self.guard)

    def start(self):
        self.transport = self.factory(self.plan)
        self.call('initialize', {'clientInfo': {'name': 'isolated_task_run', 'version': '1'},
                                'capabilities': {'experimentalApi': True}})
        self.transport.send({'method': 'initialized'})
        effective = self.call('config/read', {'includeLayers': False})['config']
        compatibility = self.plan.lab.load_helper('compatibility')
        required = compatibility.parse_policy(self.plan.expected)
        required.update(model=self.plan.selections['model'], model_reasoning_effort=self.plan.selections['reasoning'],
                        service_tier='default')
        require(not compatibility.compare_controls(required, effective), 'Effective configuration differs.')
        environment_status = self.call('environment/status', {'environmentId': 'local'})
        environment_info = self.call('environment/info', {'environmentId': 'local'})
        verify_local_environment(self.plan, environment_status, environment_info)
        account = self.call('account/read', {'refreshToken': False})
        require(isinstance(account.get('account'), dict) and account['account'].get('type') == 'chatgpt',
                'Active account is not a ChatGPT subscription.')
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
            raise ValueError('Model catalog exceeded bounded lookup.')
        self.smoke.verify_model(catalog, self.plan.selections['model'], self.plan.selections['reasoning'])
        check_frozen(self.plan)
        response = self.call('thread/start', {'cwd': str(self.plan.workspace), 'model': self.plan.selections['model'],
            'modelProvider': 'openai', 'serviceTier': 'default', 'approvalPolicy': 'never', 'permissions': 'experiment',
            'allowProviderModelFallback': False, 'ephemeral': False, 'dynamicTools': [],
            'environments': local_environments(self.plan), 'runtimeWorkspaceRoots': [str(self.plan.workspace)],
            'selectedCapabilityRoots': []})
        require(response.get('model') == self.plan.selections['model']
            and response.get('reasoningEffort') == self.plan.selections['reasoning']
            and response.get('modelProvider') == 'openai' and response.get('serviceTier') == 'default'
            and response.get('approvalPolicy') == 'never'
            and response.get('activePermissionProfile', {}).get('id') == 'experiment'
            and response.get('cwd') == str(self.plan.workspace) and response.get('instructionSources') == [],
            'Resolved thread settings differ.')
        verify_thread_environment(self.plan, response)
        thread = response['thread']
        require(isinstance(thread.get('id'), str) and not thread.get('turns') and not thread.get('forkedFromId')
            and not thread.get('attachedToThreadId') and thread.get('ephemeral') is False,
            'A fresh independent thread is required.')
        self.thread = thread['id']
        self.monitor.thread_id = self.thread
        self.tail = self.module.ReceiptLogTail(self.smoke.receipt_path(thread.get('path'), self.plan.state))
        self.emit('Subscription and exact settings verified. Starting the approved task once.')

    def reconciled(self, turn):
        snap = self.monitor.snapshot()
        known = set(self.turns)
        require(set(self.contexts).issubset(known), 'Unexpected native turn context.')
        require(all(r['turn_id'] in known for r in snap['response_receipts']), 'Unexpected native receipt turn.')
        require(set(self.notifications).issubset(known) and set(self.completed).issubset(known)
                and set(self.items).issubset(known), 'Unexpected runtime turn.')
        return (bool(snap['response_receipts']) and self.native_meta and self.native_declaration is not None
            and self.contexts.get(turn) is True and self.notifications.get(turn) == snap['totals']
            and all(value == snap['totals'] for value in snap['observations'].values())
            and set(self.native_calls) == self.native_outputs and not snap['stop_requested'])

    def turn(self):
        check_frozen(self.plan)
        self.guard()
        self.requests += 1
        response = self.call('turn/start', {'threadId': self.thread,
            'input': [{'type': 'text', 'text': runtime_prompt(self.plan, self.monitor)}],
            'model': self.plan.selections['model'], 'effort': self.plan.selections['reasoning'],
            'serviceTier': 'default', 'permissions': 'experiment', 'approvalPolicy': 'never',
            'environments': local_environments(self.plan), 'runtimeWorkspaceRoots': [str(self.plan.workspace)]})
        self.current = response['turn']['id']
        require(isinstance(self.current, str) and not self.turns, 'Exactly one fresh task turn is allowed.')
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
                require(self.clock() - completed_at < 5, 'Completed task lacks reconciled receipts.')
        finals = [item['text'] for item in self.items.get(self.current, {}).values()
                  if item['type'] == 'agentMessage' and item.get('phase') == 'final_answer']
        require(finals and all(isinstance(text, str) and text.strip() for text in finals),
                'No explicit nonempty final assistant response was recorded.')
        self.final_response = '\n\n'.join(finals)

    def execute(self):
        with helper('execution_lock').guard(self.plan.audit.parent):
            return self._execute_locked()

    def _execute_locked(self):
        """Caller owns the execution guard through final report publication."""
        status, reason, interrupted, exit_code = 'failed', None, False, None
        self.plan.io.publish_record(self.plan.audit / 'run_STARTED.json', {
            'schema_version': 1, 'started_utc': datetime.now(timezone.utc).isoformat(),
            'one_task_turn': True, 'adapter_sha256': digest(safe_bytes(Path(__file__))),
            'immutable_hashes': self.plan.hashes})
        try:
            check_frozen(self.plan)
            self.save_monitor()
            self.start()
            self.turn()
            check_frozen(self.plan)
            status = 'completed'
        except BaseException as exc:
            interrupted = self.requests > 0
            reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        finally:
            if status != 'completed' and self.transport is not None and self.thread and self.current:
                try:
                    self.transport.send({'id': 'operator_stop', 'method': 'turn/interrupt',
                        'params': {'threadId': self.thread, 'turnId': self.current}})
                except BaseException:
                    pass
            if self.transport is not None:
                try:
                    exit_code = self.transport.close()
                except BaseException:
                    status, reason, interrupted = 'failed', 'Could not confirm process shutdown.', True
            if self.tail is not None:
                try:
                    self.native(self.tail.finish())
                    if status == 'completed':
                        require(len(self.turns) == 1 and self.reconciled(self.turns[0]),
                                'Final receipt identities or counters do not reconcile.')
                except BaseException:
                    status, reason, interrupted = 'failed', 'Final native receipt drain failed.', True
            snapshot = self.monitor.finish(exit_code=exit_code if exit_code is not None else 1,
                                           interrupted=interrupted)
            if snapshot['stop_requested'] or snapshot['accounting_status'] != 'recorded_reconciled':
                status = 'stopped' if {'token_target', 'time_limit'} & set(snapshot['stop_reasons']) else 'failed'
            final_saved = False
            if self.final_response is not None:
                try:
                    self.plan.lab.write_bytes_private(self.plan.audit / 'final_response.md', self.final_response.encode())
                    final_saved = True
                except (OSError, ValueError):
                    status, reason = 'failed', 'Could not save the final response without replacing an existing file.'
            report = {'schema_version': 1, 'status': status, 'reason': reason,
                'auth_mode': 'chatgpt', 'api_fallback': False, 'web_enabled': self.plan.web_enabled,
                'model': self.plan.selections['model'], 'reasoning': self.plan.selections['reasoning'],
                'task_turns_attempted': self.requests, 'controller_automatic_retry': False,
                'completed_response_receipts': snapshot['receipt_count'],
                'outputs_directory': str(self.plan.workspace / 'outputs'),
                'final_response_saved': final_saved,
                'monitor': snapshot, 'native_exit_code': exit_code,
                'native_tool_declaration': self.native_declaration,
                'limitations': ['Soft recorded usage target; in-flight responses may overshoot or lack final receipts.',
                    'Usage is not a subscription billing meter.',
                    'The controller does not retry; internal CLI or provider retry behavior is not certified.',
                    'Native permissions enforce the saved local tool policy; monitoring observes runtime events.',
                    'Completed means the task turn ended and recorded usage reconciled; deliverable quality still needs review.',
                    'Reviewed tool names and metadata are not proof of all hosted context or nested tool behavior.',
                    'Hosted web remains unverified until separately observed in an authorized live run.']}
            self.module.write_snapshot(self.plan.audit / 'usage_status.json', snapshot)
            self.module.write_snapshot(self.plan.audit / 'run_report.json', report)
            try:
                self.module.write_snapshot(self.plan.workspace / 'usage_status.json', self.monitor.public_snapshot())
            except (OSError, ValueError):
                report['status'] = status = 'failed'
                report['public_status_error'] = 'Public status destination was unsafe or unavailable; it was preserved.'
                self.module.write_snapshot(self.plan.audit / 'run_report.json', report)
        self.emit('Task ' + status + '. Report: ' + str(self.plan.audit / 'run_report.json'))
        return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('settings', help='The unchanged experiment.json used for preparation.')
    parser.add_argument('--run-live', action='store_true', help='Explicitly start the approved task once.')
    args = parser.parse_args(argv)
    try:
        if not args.run_live:
            plan = preflight(args.settings)
            print(json.dumps({'status': 'preview_only', 'experiment': str(plan.experiment),
                'model': plan.selections['model'], 'reasoning': plan.selections['reasoning'],
                'limits': plan.limits, 'web': plan.web_enabled, 'approved_inputs': plan.input_names,
                'task_sha256': digest(plan.task.encode()), 'model_requests': 0,
                'next_step': 'Use --run-live only when you choose to start this approved task.'}, indent=2))
            return 0
        selected = helper('prepare').load_plan(args.settings, require_new=False)
        with helper('execution_lock').guard(selected.experiment):
            plan = preflight(args.settings)
            require(plan.experiment == selected.experiment, 'Experiment destination changed before launch.')
            return 0 if TaskRun(plan)._execute_locked()['status'] == 'completed' else 1
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
