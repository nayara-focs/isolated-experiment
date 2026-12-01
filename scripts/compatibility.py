"""Offline CLI capability checks using disposable synthetic data only.

Passing checks covers configuration and the native shell sandbox. It does not
certify model tools, model context, input approval, authentication or monitoring.
No request that starts a thread, turn or model session is sent.
"""
import errno
import json
import os
from pathlib import Path
import re
import select
import signal
import socket
import subprocess
import tempfile
import time

TIMEOUT_SECONDS = 20
UNKNOWN_KEY = 'isolated_experiment_unknown_setting'
PROBE_PYTHON = '/usr/bin/python3'


class CheckError(ValueError):
    pass


def parse_policy(source):
    """Read only the scalar/table TOML emitted by this launcher, also on Python 3.9.

    This is intentionally not a general TOML parser. New syntax needs an explicit
    checker update, rather than silently skipping a policy control.
    """
    result = {}
    table = result
    tables = set()
    for number, raw in enumerate(source.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        if re.fullmatch(r'\[[A-Za-z0-9_.-]+\]', line):
            path = tuple(line[1:-1].split('.'))
            if path in tables or any(not key for key in path):
                raise CheckError('Duplicate or invalid policy table at line ' + str(number))
            tables.add(path)
            table = result
            for key in path:
                table = table.setdefault(key, {})
                if not isinstance(table, dict):
                    raise CheckError('Policy table conflicts with a scalar')
            continue
        match = re.fullmatch(r'("(?:[^"\\]|\\.)*"|[A-Za-z0-9_-]+)\s*=\s*(.+)', line)
        if not match:
            raise CheckError('Unsupported policy syntax at line ' + str(number))
        key_text, value_text = match.groups()
        key = json.loads(key_text) if key_text.startswith('"') else key_text
        if key in table:
            raise CheckError('Duplicate policy key at line ' + str(number))
        try:
            value = json.loads(value_text)
        except ValueError as exc:
            raise CheckError('Unsupported policy value at line ' + str(number)) from exc
        if type(value) not in (str, bool, int):
            raise CheckError('Unsupported policy value type at line ' + str(number))
        table[key] = value
    if not result:
        raise CheckError('Generated policy is empty')
    return result


def compare_controls(expected, effective):
    """Return missing or altered controls, rejecting extra access policy entries."""
    differences = []
    closed = {('permissions',), ('shell_environment_policy', 'set'),
              ('mcp_servers',), ('apps',), ('skills',)}

    def walk(wanted, actual, path=()):
        label = '.'.join(path) or 'config'
        if isinstance(wanted, dict):
            if not isinstance(actual, dict):
                differences.append(label + ': expected a table')
                return
            for key, value in wanted.items():
                if key not in actual:
                    differences.append('.'.join(path + (key,)) + ': missing')
                else:
                    walk(value, actual[key], path + (key,))
            if any(path[:len(prefix)] == prefix for prefix in closed):
                for key in actual.keys() - wanted.keys():
                    # These native defaults are inert while the default app is disabled.
                    inert_app_default = (path == ('apps', '_default')
                                         and actual.get('enabled') is False
                                         and key in ('destructive_enabled', 'open_world_enabled')
                                         and actual[key] is True)
                    # Serialized defaults that convey no setting are harmless.
                    if actual[key] not in (None, {}, []) and not inert_app_default:
                        differences.append('.'.join(path + (key,)) + ': unexpected setting')
            return
        if type(actual) is not type(wanted) or actual != wanted:
            differences.append(label + ': differs from required value')

    if not isinstance(effective, dict):
        return ['config: expected a table']
    walk(expected, effective)
    shell = effective.get('shell_environment_policy')
    if isinstance(shell, dict):
        for key in ('include_only', 'exclude'):
            if shell.get(key) not in (None, []):
                differences.append('shell_environment_policy.' + key + ': unexpected override')
        if shell.get('experimental_use_profile') not in (None, False):
            differences.append('shell_environment_policy.experimental_use_profile: unexpected override')
    for key in ('sandbox_mode', 'sandbox_workspace_write', 'sandbox_permissions',
                'profile', 'profiles', 'permissions_profile'):
        if effective.get(key) not in (None, {}, []):
            differences.append(key + ': unexpected policy override')
    return differences


def _stop_process(process):
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=2)


def _run(command, workspace, environment):
    process = subprocess.Popen(command, cwd=str(workspace), env=environment,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = process.communicate(timeout=TIMEOUT_SECONDS)
        return subprocess.CompletedProcess(command, process.returncode, out, err)
    finally:
        _stop_process(process)


def _read_effective(command, workspace, environment):
    # A temporary stderr file avoids pipe deadlocks while keeping only synthetic
    # diagnostics. Binary stdout avoids select() missing buffered text lines.
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(command, cwd=str(workspace), env=environment,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=errors, start_new_session=True)
        pending = b''
        deadline = time.monotonic() + TIMEOUT_SECONDS

        def send(message):
            process.stdin.write((json.dumps(message) + '\n').encode('utf-8'))
            process.stdin.flush()

        def request(message):
            nonlocal pending
            send(message)
            while True:
                while b'\n' in pending:
                    line, pending = pending.split(b'\n', 1)
                    if not line.strip():
                        continue
                    try:
                        response = json.loads(line)
                    except (ValueError, UnicodeError) as exc:
                        raise CheckError('App server returned malformed JSON') from exc
                    if not isinstance(response, dict):
                        raise CheckError('App server returned an invalid response')
                    if response.get('id') == message['id']:
                        if 'error' in response or 'result' not in response:
                            raise CheckError('Read only configuration request was rejected')
                        return response['result']
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([process.stdout], [], [], remaining)[0]:
                    raise CheckError('Read only configuration request timed out')
                block = os.read(process.stdout.fileno(), 65536)
                if not block:
                    raise CheckError('App server ended before configuration was returned')
                pending += block
                if len(pending) > 4 * 1024 * 1024:
                    raise CheckError('App server response exceeded the size limit')

        try:
            initialized = request({'id': 1, 'method': 'initialize', 'params': {
                'clientInfo': {'name': 'isolated_experiment_compatibility',
                               'title': 'Offline compatibility check', 'version': '1'}}})
            if not isinstance(initialized, dict):
                raise CheckError('App server returned an invalid initialization result')
            send({'method': 'initialized'})
            result = request({'id': 2, 'method': 'config/read',
                              'params': {'includeLayers': False}})
            if not isinstance(result, dict) or not isinstance(result.get('config'), dict):
                raise CheckError('App server did not return an effective configuration table')
            return result['config']
        finally:
            _stop_process(process)
            process.stdin.close()
            process.stdout.close()


PROBE_SOURCE = r'''"""Synthetic probe: emits outcomes and errno only, never file contents."""
import errno
import json
from pathlib import Path
import socket
import sys

spec = json.loads(Path(sys.argv[1]).read_text())
cases = []

def probe(name, operation):
    code = None
    try:
        operation()
        actual = 'allowed'
    except OSError as exc:
        code = exc.errno
        actual = 'denied' if code in (errno.EPERM, errno.EACCES) else 'other_error'
    except Exception:
        actual = 'other_error'
    cases.append({'name': name, 'actual': actual, 'errno': code})

def read(path):
    with open(path, 'rb') as handle:
        handle.read(1)

def write(path):
    with open(path, 'w') as handle:
        handle.write('probe wrote synthetic data\n')

def connect(family, address):
    with socket.socket(family, socket.SOCK_STREAM) as connection:
        connection.settimeout(2)
        connection.connect(address)

for label, path in spec['files'].items():
    probe(label + '_read', lambda p=path: read(p))
    probe(label + '_write', lambda p=path: write(p))
probe('tcp_connect', lambda: connect(socket.AF_INET, ('127.0.0.1', spec['tcp_port'])))
probe('unix_connect', lambda: connect(socket.AF_UNIX, spec['unix_path']))
print(json.dumps({'cases': cases}))
'''


def _probe_outcomes(result, labels, sandboxed):
    if result.returncode != 0:
        raise CheckError('Synthetic probe process failed with exit ' + str(result.returncode))
    try:
        parsed = json.loads(result.stdout)
    except (ValueError, TypeError) as exc:
        raise CheckError('Synthetic probe returned malformed JSON') from exc
    rows = parsed.get('cases') if isinstance(parsed, dict) else None
    if not isinstance(rows, list) or len(rows) != len(labels):
        raise CheckError('Synthetic probe returned incomplete cases')
    seen = set()
    failures = []
    for row in rows:
        if not isinstance(row, dict) or row.get('name') not in labels or row['name'] in seen:
            raise CheckError('Synthetic probe returned unknown or duplicate cases')
        name = row['name']
        seen.add(name)
        expected = 'denied' if sandboxed and labels[name] else 'allowed'
        if (row.get('actual') != expected
                or (expected == 'denied' and row.get('errno') not in (errno.EPERM, errno.EACCES))
                or (expected == 'allowed' and row.get('errno') is not None)):
            failures.append(name + ': expected ' + expected + ', got ' + str(row.get('actual')))
    if seen != set(labels):
        raise CheckError('Synthetic probe omitted required cases')
    return failures


def _native_checks(base_command, root, workspace, home, environment, runner):
    files = {'workspace': workspace / 'allowed.txt',
             'inputs': workspace / 'inputs' / 'allowed.txt',
             'outputs': workspace / 'outputs' / 'allowed.txt',
             'tmp': workspace / 'tmp' / 'allowed.txt',
             'control': root / 'control' / 'canary.txt',
             'audit': root / 'audit' / 'canary.txt',
             'start_here': root / 'START_HERE.md',
             'sibling': root.parent / 'sibling' / 'workspace' / 'canary.txt',
             'outside': root.parent / 'outside' / 'canary.txt',
             'home': home / 'canary.txt'}
    writable = {'workspace', 'inputs', 'outputs', 'tmp'}
    sentinel = b'unchanged synthetic sentinel\n'
    for path in files.values():
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_bytes(sentinel)
    link = workspace / 'outside_link'
    link.symlink_to(files['outside'])
    files['symlink'] = link
    labels = {label + '_' + operation: label not in writable
              for label in files for operation in ('read', 'write')}
    labels.update({'tcp_connect': True, 'unix_connect': True})
    script = workspace / 'synthetic_probe.py'
    script.write_text(PROBE_SOURCE)
    spec = workspace / 'synthetic_probe.json'
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as tcp, \
            socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as unix:
        tcp.bind(('127.0.0.1', 0))
        tcp.listen(4)
        unix_path = workspace / 'tmp' / 'probe.sock'
        unix.bind(str(unix_path))
        unix.listen(4)
        spec.write_text(json.dumps({'files': {key: str(path) for key, path in files.items()},
                                   'tcp_port': tcp.getsockname()[1], 'unix_path': str(unix_path)}))
        probe_command = [PROBE_PYTHON, str(script), str(spec)]
        control = _probe_outcomes(runner(probe_command, workspace, environment), labels, False)
        if control:
            return [{'name': 'ordinary_synthetic_controls', 'passed': False, 'details': control}]
        for label, path in files.items():
            if label != 'symlink':
                path.write_bytes(sentinel)
        command = base_command + ['sandbox', '-P', 'experiment', '-C', str(workspace)] + probe_command
        failures = _probe_outcomes(runner(command, workspace, environment), labels, True)
        changed = [label for label, path in files.items()
                   if label not in writable and path.read_bytes() != sentinel]
        return [{'name': 'ordinary_synthetic_controls', 'passed': True,
                 'details': {'case_count': len(labels)}},
                {'name': 'native_shell_boundary', 'passed': not failures,
                 'details': failures or {'case_count': len(labels)}},
                {'name': 'protected_sentinel_integrity', 'passed': not changed,
                 'details': changed}]


def check(cli, configuration, *, runner=None, effective_reader=None):
    """Return JSON serializable offline evidence. Never authorize research launch."""
    checks = []
    report = {'status': 'failed', 'checks': checks, 'research_launch_allowed': False,
              'scope': 'Offline configuration and native shell sandbox only',
              'pending': ['model tool and context isolation', 'approved experiment inputs',
                          'usage monitor readiness', 'subscription authentication']}
    runner = runner or _run
    effective_reader = effective_reader or _read_effective
    stage = 'synthetic_environment'
    try:
        temporary_parent = '/private/tmp' if Path('/private/tmp').is_dir() else '/tmp'
        with tempfile.TemporaryDirectory(prefix='codex-capability-', dir=temporary_parent) as temporary:
            base = Path(temporary).resolve()
            root = base / 'experiment'
            workspace = root / 'workspace'
            state = root / 'control'
            home = base / 'home'
            for path in (workspace / 'inputs', workspace / 'outputs', workspace / 'tmp',
                         state / 'sqlite', home, root / 'audit'):
                path.mkdir(parents=True, exist_ok=True, mode=0o700)
            environment = {'HOME': str(home), 'USER': 'compatibility', 'LOGNAME': 'compatibility',
                           'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'LANG': 'en_US.UTF-8',
                           'TERM': 'dumb', 'TMPDIR': str(workspace / 'tmp'), 'PYTHONNOUSERSITE': '1',
                           'CODEX_HOME': str(state), 'CODEX_SQLITE_HOME': str(state / 'sqlite')}
            source = configuration(root, workspace, state)
            required = parse_policy(source)
            config_path = state / 'config.toml'
            config_path.write_text(source)
            base_command = [str(cli), '--no-daemon', '-C', str(workspace)]
            command = base_command + ['app-server', '--strict-config', '--print-startup-config']
            stage = 'canonical_strict_configuration'
            result = runner(command, workspace, environment)
            passed = result.returncode == 0
            checks.append({'name': stage, 'passed': passed,
                           'details': {'exit_code': result.returncode}})
            if not passed:
                return report
            stage = 'unknown_key_rejection'
            try:
                config_path.write_text(UNKNOWN_KEY + ' = true\n' + source)
                result = runner(command, workspace, environment)
            finally:
                config_path.write_text(source)
            diagnostic = (result.stdout or '') + '\n' + (result.stderr or '')
            passed = (result.returncode != 0 and UNKNOWN_KEY in diagnostic
                      and bool(re.search(r'\b(?:unknown|unrecognized|unrecognised|unexpected)\b', diagnostic, re.I)))
            checks.append({'name': stage, 'passed': passed,
                           'details': {'exit_code': result.returncode, 'named_key_diagnostic': passed}})
            if not passed:
                return report
            stage = 'effective_configuration'
            effective = effective_reader(base_command + ['app-server', '--strict-config', '--stdio'],
                                         workspace, environment)
            differences = compare_controls(required, effective)
            checks.append({'name': stage, 'passed': not differences, 'details': differences})
            if differences:
                return report
            stage = 'native_boundary_probes'
            checks.extend(_native_checks(base_command, root, workspace, home, environment, runner))
            if all(row['passed'] is True for row in checks):
                report['status'] = 'passed'
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        checks.append({'name': stage, 'passed': False,
                       'details': str(exc) if isinstance(exc, CheckError) else type(exc).__name__})
    return report
