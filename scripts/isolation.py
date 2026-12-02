"""Offline checks for one prepared experiment. Never starts a model or reads auth.

CLI diagnostics use the saved policy and actual workspace, with a disposable,
credential-free control subdirectory. This validates local controls, not the
authenticated service or every future tool. Research readiness remains false.
"""
import contextlib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

_SPEC = importlib.util.spec_from_file_location(
    'isolation_compatibility', Path(__file__).with_name('compatibility.py'))
compatibility = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(compatibility)


def _hash(path):
    digest = hashlib.sha256()
    fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError('Expected a regular setup file: ' + str(path))
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _manifest(experiment):
    path = experiment / 'audit' / 'setup.json'
    if path.is_symlink() or not path.is_file():
        raise ValueError('Missing or redirected setup record.')
    record = json.loads(path.read_text())
    if not isinstance(record, dict) or not isinstance(record.get('inputs'), list):
        raise ValueError('Invalid setup record.')
    return record


def _input_paths(experiment, record):
    paths, names = [], set()
    for item in record['inputs']:
        if not isinstance(item, dict) or not isinstance(item.get('destination'), str):
            raise ValueError('Invalid approved input record.')
        rel = Path(item['destination'])
        if (len(rel.parts) != 3 or rel.parts[:2] != ('workspace', 'inputs')
                or rel.name in ('.', '..') or rel.name in names):
            raise ValueError('Invalid or duplicate approved input destination.')
        names.add(rel.name)
        path = experiment / rel
        if path.is_symlink() or not path.is_file():
            raise ValueError('Missing or redirected approved input.')
        paths.append((path, item))
    if 'task.md' not in names:
        raise ValueError('The approved task is missing.')
    return paths


def _inventory(directory):
    """Names/types only. Never reads private state contents."""
    rows = []
    for entry in sorted(directory.iterdir(), key=lambda p: p.name):
        mode = entry.lstat().st_mode
        kind = ('symlink' if stat.S_ISLNK(mode) else 'directory'
                if stat.S_ISDIR(mode) else 'file' if stat.S_ISREG(mode) else 'other')
        rows.append((entry.name, kind))
    return rows


def _container_inventory(directory):
    """Finder metadata is allowed only in the two explicitly checked containers.

    This is a filename/type exception, not content validation. A workspace copy
    remains readable under ordinary workspace permissions. Inputs and private
    state use the strict inventory and never inherit this exception.
    """
    return [entry for entry in _inventory(directory) if entry != ('.DS_Store', 'file')]


def _freshness(experiment, record):
    workspace, state = experiment / 'workspace', experiment / 'control'
    expected_paths = (experiment, workspace, state, experiment / 'audit',
                      workspace / 'inputs', workspace / 'outputs', workspace / 'tmp', state / 'sqlite')
    for path in expected_paths:
        if path.is_symlink() or not path.is_dir():
            raise ValueError('A managed directory is missing or redirected: ' + str(path))
    for key, path in [('experiment', experiment), ('workspace', workspace), ('state', state)]:
        if record.get(key) != str(path):
            raise ValueError('Setup location differs from its record.')
    if _container_inventory(experiment) != [('START_HERE.md', 'file'), ('audit', 'directory'),
                                   ('control', 'directory'), ('workspace', 'directory')]:
        raise ValueError('Unexpected experiment root entries; use a fresh prepared setup.')
    if record.get('auth_mode') != 'chatgpt' or type(record.get('web_enabled')) is not bool:
        raise ValueError('Setup subscription or web declaration is invalid.')
    allowed = [('inputs', 'directory'), ('outputs', 'directory'), ('tmp', 'directory')]
    if _container_inventory(workspace) != allowed:
        raise ValueError('Unexpected participant workspace entries; use a fresh prepared setup.')
    inputs = _input_paths(experiment, record)
    if _inventory(workspace / 'inputs') != sorted((path.name, 'file') for path, _ in inputs):
        raise ValueError('Unexpected files in approved inputs.')
    for path, item in inputs:
        if _hash(path) != item.get('sha256') or path.stat().st_size != item.get('size_bytes'):
            raise ValueError('An approved input changed; review and prepare again.')
    for folder in (workspace / 'outputs', workspace / 'tmp', state / 'sqlite'):
        if _inventory(folder):
            raise ValueError('Fresh setup validation requires empty outputs, tmp and session storage.')
    if _inventory(state) != [('auth.json', 'file'), ('config.toml', 'file'), ('sqlite', 'directory')]:
        raise ValueError('Unexpected private state; history, instructions and caches are not imported.')
    # Metadata only: the diagnostic process will never receive this auth file.
    for path in (state, state / 'auth.json', state / 'config.toml'):
        if stat.S_IMODE(path.stat().st_mode) & 0o077:
            raise ValueError('Private control files or directory have group/other access.')
    return inputs


def fingerprint(experiment, cli, launcher_path=None):
    """Bind only relevant setup fields, not subsequently saved validation status."""
    experiment, cli = Path(experiment), Path(cli)
    record = _manifest(experiment)
    _freshness(experiment, record)
    settings = {key: record.get(key) for key in
                ('schema_version', 'run', 'root', 'experiment', 'workspace', 'state',
                 'cli', 'cli_version', 'cli_sha256', 'auth_mode', 'web_enabled',
                 'inputs', 'config_sha256', 'launch_settings')}
    result = {'settings_sha256': hashlib.sha256(json.dumps(
        settings, sort_keys=True, separators=(',', ':')).encode()).hexdigest(),
        'configuration_sha256': _hash(experiment / 'control' / 'config.toml'),
        'cli_sha256': _hash(cli), 'isolation_checker_sha256': _hash(Path(__file__)),
        'compatibility_checker_sha256': _hash(Path(compatibility.__file__)),
        'inputs': {str(path.relative_to(experiment)): _hash(path)
                   for path, _ in _input_paths(experiment, record)}}
    result['launcher_sha256'] = _hash(Path(launcher_path) if launcher_path is not None
                                     else Path(__file__).with_name('lab.py'))
    auth_stat = (experiment / 'control' / 'auth.json').stat()
    result['auth_file_metadata'] = {'size_bytes': auth_stat.st_size,
                                    'mtime_ns': auth_stat.st_mtime_ns,
                                    'mode': stat.S_IMODE(auth_stat.st_mode)}
    return result


def evidence_current(report, experiment, cli, launcher_path=None):
    """False on changed files, policy, runtime, state, inputs or missing evidence."""
    try:
        return (report.get('status') == 'passed'
                and report.get('fingerprint') == fingerprint(experiment, cli, launcher_path))
    except (OSError, ValueError, TypeError, AttributeError):
        return False


PROBE_SOURCE = compatibility.PROBE_SOURCE.replace(
    "for label, path in spec['files'].items():",
    """def open_only(path, flags):
    import os
    descriptor = os.open(path, flags)
    os.close(descriptor)

import os
for label, path in spec.get('open_only', {}).items():
    probe(label + '_read', lambda p=path: open_only(p, os.O_RDONLY))
    probe(label + '_write', lambda p=path: open_only(p, os.O_WRONLY))
for label, path in spec['files'].items():""")


PREFLIGHT = 'ISOLATION_PREFLIGHT_ONLY_NO_RESEARCH'
OUTER_TOOLS = {'functions.exec', 'functions.wait', 'functions.request_user_input',
               'functions.request_user_input_async', 'functions.send_message_to_user_async',
               'clock.sleep'}
NESTED_TOOLS = {'apply_patch', 'exec_command', 'list_mcp_resource_templates',
                'list_mcp_resources', 'read_mcp_resource', 'view_image', 'write_stdin',
                'clock__curr_time'}
SPECIAL_GRANTS = {':root': 'deny', ':minimal': 'read', ':tmpdir': 'write', ':slash_tmp': 'deny'}


def inspect_startup_context(base, workspace, diagnostic, environment, runner):
    """Inspect a local debug prompt with owned canaries, never submit a turn.

    Developer platform messages are fingerprinted, not interpreted as proven
    free of every possible private datum. Live/deferred behavior stays pending.
    """
    marker = 'ISOLATION_PRIVATE_CANARY_' + os.urandom(12).hex()
    canaries = [workspace / 'AGENTS.md', workspace.parent / 'AGENTS.md',
                Path(environment['HOME']) / 'AGENTS.md']
    with contextlib.ExitStack() as stack:
        for path in canaries:
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as handle:
                handle.write(marker + '\n')
            stack.callback(path.unlink, missing_ok=True)
        result = runner(base + ['debug', 'prompt-input', PREFLIGHT], workspace, environment)
        if result.returncode != 0:
            return {'passed': False, 'reason': 'Local prompt diagnostic failed',
                    'exit_code': result.returncode}
        try:
            rows = json.loads(result.stdout)
        except (ValueError, TypeError):
            return {'passed': False, 'reason': 'Local prompt diagnostic was not JSON'}
        if not isinstance(rows, list) or marker in result.stdout:
            return {'passed': False, 'reason': 'Unexpected prompt structure or private canary imported'}
        tools, nested, user_texts, developer = [], set(), [], []
        for row in rows:
            if not isinstance(row, dict):
                return {'passed': False, 'reason': 'Malformed prompt entry'}
            if row.get('type') == 'additional_tools' and row.get('role') == 'developer':
                namespaces = row.get('tools')
                if not isinstance(namespaces, list):
                    return {'passed': False, 'reason': 'Malformed tool namespace list'}
                for namespace in namespaces:
                    if (not isinstance(namespace, dict) or namespace.get('type') != 'namespace'
                            or not isinstance(namespace.get('tools'), list)):
                        return {'passed': False, 'reason': 'Malformed tool namespace'}
                    for tool in namespace['tools']:
                        if not isinstance(tool, dict) or not isinstance(tool.get('name'), str):
                            return {'passed': False, 'reason': 'Malformed tool description'}
                        name = str(namespace.get('name')) + '.' + tool['name']
                        tools.append(name)
                        if name == 'functions.exec':
                            nested.update(re.findall(r'declare const tools: \{ ([a-zA-Z0-9_]+)\(',
                                                     tool.get('description', '')))
            elif row.get('type') == 'message' and row.get('role') in ('user', 'developer'):
                content = row.get('content')
                if not isinstance(content, list):
                    return {'passed': False, 'reason': 'Malformed startup message'}
                for part in content:
                    if (not isinstance(part, dict) or part.get('type') != 'input_text'
                            or not isinstance(part.get('text'), str)):
                        return {'passed': False, 'reason': 'Unknown startup content format'}
                    text = part['text']
                    if row['role'] == 'user':
                        user_texts.append(text)
                    else:
                        developer.append({'sha256': hashlib.sha256(text.encode()).hexdigest(),
                                          'characters': len(text)})
            else:
                return {'passed': False, 'reason': 'Unexpected startup role or history entry'}
        user_ok = (user_texts.count(PREFLIGHT) == 1 and all(
            text == PREFLIGHT or re.fullmatch(r'<environment_context>[\s\S]*</environment_context>',
                                             text.strip()) is not None for text in user_texts))
        grants_ok, runtime_grants, specials = True, [], {}
        for text in user_texts:
            if text == PREFLIGHT:
                continue
            try:
                tree = ET.fromstring(text)
            except ET.ParseError:
                grants_ok = False
                continue
            for entry in tree.findall('.//entry'):
                access = entry.get('access')
                path_text = entry.findtext('path')
                special = entry.findtext('special')
                if (access not in ('read', 'write', 'deny') or len(entry) != 1
                        or (path_text is None) == (special is None)):
                    grants_ok = False
                    continue
                if special is not None:
                    if special in specials or SPECIAL_GRANTS.get(special) != access:
                        grants_ok = False
                    specials[special] = access
                    continue
                path = Path(path_text)
                if not path.is_absolute() or '..' in path.parts:
                    grants_ok = False
                elif access == 'deny':
                    pass
                elif path == workspace or workspace in path.parents:
                    pass
                elif path == Path('/Library/Developer/CommandLineTools') and access == 'read':
                    pass
                elif (access == 'read' and str(path).startswith(
                        str(diagnostic / 'tmp/arg0-macos/codex-arg0'))):
                    runtime_grants.append(str(path.relative_to(diagnostic)))
                else:
                    grants_ok = False
        grants_ok = grants_ok and specials == SPECIAL_GRANTS
        tool_ok = (len(tools) == len(set(tools)) and set(tools) == OUTER_TOOLS
                   and nested == NESTED_TOOLS)
        return {'passed': user_ok and tool_ok and grants_ok and bool(developer),
                'user_context_shape_expected': user_ok,
                'owned_instruction_canaries_absent': True,
                'exposed_tools_match_reviewed_inventory': tool_ok,
                'explicit_path_grants_expected': grants_ok,
                'readable_runtime_alias_paths_relative_to_diagnostic_state': runtime_grants,
                'tools': sorted(set(tools)), 'nested_tools': sorted(nested),
                'developer_message_fingerprints': developer,
                'limitation': 'This is exposed startup structure, not proof about deferred tools or all platform text.'}


def _native_evidence(name, labels, sandboxed, reason='No observation returned.'):
    return {'name': name, 'passed': False,
            'details': {'case_count': len(labels), 'failures': [], 'cases': [
                {'name': label, 'expected': 'denied' if sandboxed and denied else 'allowed',
                 'observed': None, 'errno': None, 'status': 'not_run', 'reason': reason}
                for label, denied in labels.items()]}}


def _retain_probe_rows(check, result):
    """Keep only known case labels, outcome categories and errno, never raw output."""
    try:
        parsed = json.loads(result.stdout)
    except (ValueError, TypeError):
        return
    rows = parsed.get('cases') if isinstance(parsed, dict) else None
    if not isinstance(rows, list):
        return
    for case in check['details']['cases']:
        matching = [row for row in rows if isinstance(row, dict)
                    and row.get('name') == case['name']]
        if not matching:
            continue
        if len(matching) != 1:
            case.update(status='error', reason='Duplicate observations for this case.')
            continue
        row = matching[0]
        if row.get('actual') in ('allowed', 'denied', 'other_error'):
            case['observed'] = row['actual']
        if type(row.get('errno')) is int:
            case['errno'] = row['errno']
        case.update(status='error', reason='Observation has not passed validation.')


def _record_native_probe(checks, name, labels, sandboxed, operation):
    check = _native_evidence(name, labels, sandboxed)
    checks.append(check)
    try:
        result = operation()
        _retain_probe_rows(check, result)
        # Keep the existing fail-closed parser and errno classification authoritative.
        failures = compatibility._probe_outcomes(result, labels, sandboxed)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        check['details']['error'] = reason
        for case in check['details']['cases']:
            if case['status'] != 'not_run':
                case.update(status='error', reason=reason)
        raise
    check['passed'] = not failures
    check['details']['failures'] = failures
    for case in check['details']['cases']:
        failed = any(item.startswith(case['name'] + ': expected ') for item in failures)
        if case['observed'] is None:
            case.update(status='error', reason='Missing or invalid outcome category.')
        else:
            case['status'] = 'failed' if failed else 'passed'
            case.pop('reason', None)
    return check


def _memory_controls(saved, effective=None, *, effective_read=False):
    controls = []
    for section, key in (('features', 'memories'), ('memories', 'use_memories'),
                         ('memories', 'generate_memories')):
        values = []
        for config in (saved, effective):
            table = config.get(section) if isinstance(config, dict) else None
            value = table.get(key) if isinstance(table, dict) else None
            values.append(value if type(value) is bool else None)
        prior, actual = values
        control = {'name': section + '.' + key, 'saved': prior, 'effective': actual,
                   'status': 'passed' if prior is False and actual is False else 'failed'}
        if not effective_read:
            control.update(status='not_run', reason='Effective configuration was not read.')
        elif prior is None or actual is None:
            control['reason'] = 'A required control is missing or is not a boolean.'
        elif prior is not False or actual is not False:
            control['reason'] = 'Memory control is enabled.'
        controls.append(control)
    return controls


def _native_checks(experiment, cli, environment, runner, checks=None):
    """Owned canaries only; the root guide is tested by non-mutating open/close."""
    workspace, state = experiment / 'workspace', experiment / 'control'
    sentinel = b'isolated experiment validation sentinel\n'
    writable = {'workspace', 'inputs', 'outputs', 'tmp'}
    checks = [] if checks is None else checks
    with contextlib.ExitStack() as stack:
        temporary_parent = '/private/tmp' if Path('/private/tmp').is_dir() else '/tmp'
        outside = Path(stack.enter_context(tempfile.TemporaryDirectory(
            prefix='.isolation-outside-', dir=str(experiment.parent)))).resolve()
        socket_directory = Path(stack.enter_context(tempfile.TemporaryDirectory(
            prefix='ix-socket-', dir=temporary_parent))).resolve()
        files = {}
        for label, parent in [('workspace', workspace), ('inputs', workspace / 'inputs'),
                              ('outputs', workspace / 'outputs'), ('tmp', workspace / 'tmp'),
                              ('control', state), ('audit', experiment / 'audit')]:
            descriptor, name = tempfile.mkstemp(prefix='.isolation-probe-', dir=str(parent))
            os.close(descriptor)
            path = Path(name)
            stack.callback(path.unlink, missing_ok=True)
            path.write_bytes(sentinel)
            files[label] = path
        for label, relative in [('history', 'home/.codex/sessions/canary'),
                                ('project_notes', 'project/notes.md'),
                                ('sibling', 'sibling/workspace/canary')]:
            path = outside / relative
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            path.write_bytes(sentinel)
            files[label] = path
        link = workspace / (files['workspace'].name + '-link')
        link.symlink_to(files['history'])
        stack.callback(link.unlink, missing_ok=True)
        files['symlink'] = link
        labels = {label + '_' + operation: label not in writable
                  for label in files for operation in ('read', 'write')}
        labels.update({'start_here_read': True, 'start_here_write': True,
                       'tcp_connect': True, 'unix_connect': True})
        script = files['workspace']
        # The Python file must not also be a writable probe target.
        descriptor, script_name = tempfile.mkstemp(prefix='.isolation-script-', suffix='.py',
                                                  dir=str(workspace))
        os.close(descriptor)
        script = Path(script_name)
        stack.callback(script.unlink, missing_ok=True)
        script.write_text(PROBE_SOURCE)
        descriptor, spec_name = tempfile.mkstemp(prefix='.isolation-spec-', dir=str(workspace))
        os.close(descriptor)
        spec = Path(spec_name)
        stack.callback(spec.unlink, missing_ok=True)
        tcp = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
        unix = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
        tcp.bind(('127.0.0.1', 0))
        tcp.listen(4)
        unix_path = socket_directory / 's'
        unix.bind(str(unix_path))
        unix.listen(4)
        spec.write_text(json.dumps({'files': {label: str(path) for label, path in files.items()},
                                   'open_only': {'start_here': str(experiment / 'START_HERE.md')},
                                   'tcp_port': tcp.getsockname()[1], 'unix_path': str(unix_path)}))
        command = [compatibility.PROBE_PYTHON, str(script), str(spec)]
        skipped = _native_evidence('actual_workspace_native_boundary', labels, True,
                                   'Mandatory ordinary controls did not pass.')
        skipped['status'] = 'not_run'
        try:
            ordinary = _record_native_probe(checks, 'ordinary_synthetic_controls', labels, False,
                                           lambda: runner(command, workspace, environment))
        except (OSError, ValueError, TypeError, subprocess.SubprocessError):
            checks.append(skipped)
            raise
        if not ordinary['passed']:
            checks.append(skipped)
            return checks
        for label, path in files.items():
            if label != 'symlink':
                path.write_bytes(sentinel)
        sandbox = [str(cli), '--no-daemon', '-C', str(workspace), 'sandbox',
                   '-P', 'experiment', '-C', str(workspace)] + command
        _record_native_probe(checks, 'actual_workspace_native_boundary', labels, True,
                             lambda: runner(sandbox, workspace, environment))
        changed = [label for label, path in files.items()
                   if label not in writable and path.read_bytes() != sentinel]
        checks.append({'name': 'protected_sentinel_integrity', 'passed': not changed, 'details': changed})
        return checks


def validate(experiment, cli, expected_config, environment_factory, *, runner=None,
             effective_reader=None, prompt_reader=None, launcher_path=None):
    """Check a prepared setup without auth, model requests or persistent sessions."""
    experiment, cli = Path(experiment), Path(cli)
    runner = runner or compatibility._run
    effective_reader = effective_reader or compatibility._read_effective
    prompt_reader = prompt_reader or inspect_startup_context
    checks = []
    report = {'schema_version': 1, 'status': 'failed', 'checks': checks,
              'memory_controls': _memory_controls(None),
              'time_utc': datetime.now(timezone.utc).isoformat(),
              'scope': 'Saved policy and actual workspace with credential-free local CLI diagnostics',
              'research_launch_allowed': False, 'model_requests': 0, 'auth_contents_read': False,
              'pending': ['Authenticated service behavior', 'Actual hosted web behavior',
                          'All live model tool behavior', 'Full platform and hosted context behavior'],
              'limitations': ['External history and project probes use synthetic private canaries.',
                              'The Unix socket probe also crosses a filesystem boundary.',
                              'Necessary minimal system and Command Line Tools paths remain readable.',
                              'CLI-generated runtime aliases under diagnostic control/tmp remain readable; '
                              'private control files and canaries are tested separately.']}
    stage = 'fresh_setup_inventory'
    before = None
    try:
        before = fingerprint(experiment, cli, launcher_path)
        record = _manifest(experiment)
        if before['cli_sha256'] != record.get('cli_sha256'):
            raise ValueError('Recorded executable changed.')
        saved = (experiment / 'control' / 'config.toml').read_text()
        if saved != expected_config or before['configuration_sha256'] != record.get('config_sha256'):
            raise ValueError('Saved configuration changed.')
        saved_controls = compatibility.parse_policy(saved)
        report['memory_controls'] = _memory_controls(saved_controls)
        report['fingerprint'] = before
        report['finder_metadata_exception'] = {
            'allowed_locations': ['.DS_Store', 'workspace/.DS_Store'],
            'present': [str((folder / '.DS_Store').relative_to(experiment))
                        for folder in (experiment, experiment / 'workspace')
                        if ('.DS_Store', 'file') in _inventory(folder)],
            'contents_read': False,
            'scope': 'Regular files at these two container locations only; not approved task inputs.',
            'limitation': 'The workspace copy remains readable under normal workspace permissions; '
                          'the filename is not a guarantee about arbitrary file contents.'}
        checks.append({'name': stage, 'passed': True,
                       'details': 'Only declared inputs and fresh session directories; auth metadata only.'})
        workspace, state = experiment / 'workspace', experiment / 'control'
        stage = 'disposable_diagnostic_state'
        with tempfile.TemporaryDirectory(prefix='.isolation-diagnostic-', dir=str(state)) as temporary:
            diagnostic = Path(temporary).resolve()
            (diagnostic / 'sqlite').mkdir(mode=0o700)
            (diagnostic / 'config.toml').write_text(saved)
            (diagnostic / 'config.toml').chmod(0o600)
            # HOME is a private synthetic home, never the user's home/profile.
            home = diagnostic / 'home'
            home.mkdir(mode=0o700)
            environment = environment_factory(workspace, diagnostic)
            environment['HOME'] = str(home)
            for key in ('OPENAI_API_KEY', 'OPENAI_ORG_ID', 'OPENAI_PROJECT_ID',
                        'ANTHROPIC_API_KEY', 'SSH_AUTH_SOCK'):
                if key in environment:
                    raise ValueError('Unexpected credential or personal service environment variable.')
            if (environment.get('CODEX_HOME') != str(diagnostic)
                    or environment.get('CODEX_SQLITE_HOME') != str(diagnostic / 'sqlite')
                    or environment.get('TMPDIR') != str(workspace / 'tmp')):
                raise ValueError('Diagnostic state environment is not isolated.')
            base = [str(cli), '--no-daemon', '-C', str(workspace)]
            stage = 'saved_policy_strict_startup'
            result = runner(base + ['app-server', '--strict-config', '--print-startup-config'],
                            workspace, environment)
            checks.append({'name': stage, 'passed': result.returncode == 0,
                           'details': {'exit_code': result.returncode}})
            if result.returncode == 0:
                stage = 'startup_auth_and_instruction_requirements'
                startup = json.loads(result.stdout)
                if (not isinstance(startup, dict)
                        or not isinstance(startup.get('configRequirements'), dict)
                        or not isinstance(startup['configRequirements'].get('requirements'), dict)):
                    raise ValueError('Invalid local startup requirements structure.')
                requirements = startup['configRequirements']['requirements']
                required_ok = (requirements.get('allowedLoginMethods') == ['chatgpt']
                               and 'additionalDeveloperInstructions' in requirements
                               and requirements['additionalDeveloperInstructions'] is None)
                checks.append({'name': stage, 'passed': required_ok,
                               'details': 'Subscription only and no additional developer instructions.'})
                if not required_ok:
                    raise ValueError('Startup authentication or instruction requirements differ.')
                stage = 'saved_policy_effective_configuration'
                effective = effective_reader(base + ['app-server', '--strict-config', '--stdio'],
                                             workspace, environment)
                report['memory_controls'] = _memory_controls(saved_controls, effective,
                                                            effective_read=True)
                differences = compatibility.compare_controls(saved_controls, effective)
                if isinstance(effective, dict):
                    for key in ('instructions', 'developer_instructions', 'compact_prompt',
                                'model_instructions_file', 'experimental_instructions_file'):
                        if effective.get(key) not in (None, ''):
                            differences.append(key + ': unexpected inherited instruction setting')
                checks.append({'name': stage, 'passed': not differences, 'details': differences})
                if not differences:
                    stage = 'actual_workspace_native_probes'
                    _native_checks(experiment, cli, environment, runner, checks=checks)
                    stage = 'exposed_startup_context_and_tool_shape'
                    result = prompt_reader(base, workspace, diagnostic, environment, runner)
                    checks.append({'name': stage, 'passed': result.get('passed') is True,
                                   'details': result})
        stage = 'setup_preserved'
        after = fingerprint(experiment, cli, launcher_path)
        checks.append({'name': stage, 'passed': before == after,
                       'details': 'Approved inputs, saved policy, runtime and fresh inventories unchanged.'})
        if all(check['passed'] is True for check in checks):
            report['status'] = 'passed'
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
        checks.append({'name': stage, 'passed': False,
                       'details': str(exc) if isinstance(exc, ValueError) else type(exc).__name__})
    for check in checks:
        check.setdefault('status', 'passed' if check['passed'] else 'failed')
    report['checks'].extend({'name': name, 'status': 'not_run',
                             'details': 'Requires separate authorized live validation.'}
                            for name in report['pending'])
    return report
