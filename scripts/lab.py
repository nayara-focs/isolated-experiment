#!/usr/bin/python3
"""Local experiment launcher. Never modifies the normal Codex installation/config."""
import argparse
import ctypes
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import pwd
import re
import shutil
import shlex
import stat
import subprocess
import sys
import tempfile
import unicodedata
from datetime import datetime, timezone

NORMAL = Path.home() / '.codex'
VERSION_PATTERN = r'[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?'
APPROVED_TUI_SUFFIX = '\n[tui]\nscreen_reader_detection_done = true\n'
# The Command Line Tools tree is already a read-only permission. Prefer its
# real Python executable over /usr/bin/python3, whose xcrun shim tries to cache
# in the denied host temporary directory even when TMPDIR is scoped correctly.
EXPERIMENT_PATH = '/Library/Developer/CommandLineTools/usr/bin:/usr/bin:/bin:/usr/sbin:/sbin'


def account_name():
    return pwd.getpwuid(os.getuid()).pw_name


def supported_platform():
    return platform.system() == 'Darwin' and platform.machine() in ('arm64', 'aarch64')


def discover_cli(value=None):
    """Select an executable explicitly or through PATH, without running it."""
    selected = value if value is not None else shutil.which('codex')
    if not selected or not str(selected).strip():
        raise ValueError('Codex was not found. Supply --codex-bin with its executable path.')
    try:
        cli = Path(selected).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError('The selected Codex executable could not be found or resolved.') from exc
    if not cli.is_file() or not os.access(cli, os.X_OK):
        raise ValueError('The selected Codex path must be an executable file.')
    return cli


def installation_preview(value=None):
    """Only metadata: no executable, credential or configuration content is read."""
    result = {'codex_binary': None, 'version_policy': 'check_required_capabilities',
              'verification': 'not_checked', 'platform': platform.system(),
              'architecture': platform.machine(), 'platform_supported': supported_platform(),
              'current_user': account_name(), 'python_executable': sys.executable}
    try:
        result['codex_binary'] = str(discover_cli(value))
    except (OSError, ValueError) as exc:
        result['error'] = str(exc)
    return result


def executable_hash(cli):
    digest = hashlib.sha256()
    with cli.open('rb') as handle:
        magic = handle.read(4)
        if magic not in (b'\xcf\xfa\xed\xfe', b'\xfe\xed\xfa\xcf', b'\xca\xfe\xba\xbe',
                         b'\xbe\xba\xfe\xca', b'\xca\xfe\xba\xbf', b'\xbf\xba\xfe\xca'):
            raise ValueError('Select the underlying native macOS Codex binary with --codex-bin; '
                             'shell and JavaScript wrappers cannot be pinned by this launcher.')
        digest.update(magic)
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def verify_installation(cli):
    """Check compatibility before setup. This is not an isolation certification."""
    if not supported_platform():
        raise ValueError('Only Apple Silicon macOS is supported by this draft.')
    before = executable_hash(cli)
    try:
        with tempfile.TemporaryDirectory(prefix='codex-version-check-') as directory:
            root = Path(directory).resolve()
            state = root / 'state'
            state.mkdir(mode=0o700)
            result = subprocess.run([str(cli), '--version'], capture_output=True, text=True,
                                    timeout=10, check=False, cwd=root,
                                    env={'HOME': str(root), 'CODEX_HOME': str(state),
                                         'CODEX_SQLITE_HOME': str(state / 'sqlite'),
                                         'TMPDIR': str(root),
                                         'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'LANG': 'en_US.UTF-8'})
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError('Could not inspect the selected Codex version.') from exc
    match = re.fullmatch(r'codex-cli (' + VERSION_PATTERN + r')', result.stdout.strip())
    if result.returncode != 0 or not match:
        raise ValueError('Codex did not return a recognizable version from --version. '
                         'Select its native executable with --codex-bin.')
    if executable_hash(cli) != before:
        raise ValueError('Codex changed during inspection; retry with a stable executable.')
    return {'cli': str(cli), 'cli_version': match.group(1), 'cli_sha256': before}


def inspect_compatibility(cli, web_enabled=False):
    """Inspect this installation in temporary state; never enable research launch."""
    identity = verify_installation(cli)
    helper_path = Path(__file__).resolve().with_name('compatibility.py')
    helper_hash = hashlib.sha256(helper_path.read_bytes()).hexdigest()
    spec = importlib.util.spec_from_file_location('isolated_experiment_compatibility', helper_path)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    policy_factory = lambda root, workspace, state: configuration(root, workspace, state, web_enabled)
    report = helper.check(cli, policy_factory)
    template_root = Path('/isolated-experiment-policy-template')
    policy = policy_factory(template_root, template_root / 'workspace', template_root / 'control')
    report.update({'installation': identity,
                   'policy_template_sha256': hashlib.sha256(policy.encode()).hexdigest(),
                   'checker_sha256': helper_hash,
                   'launcher_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                   'platform': platform.system(), 'architecture': platform.machine(),
                   'web_enabled': web_enabled,
                   'research_launch_allowed': False})
    if executable_hash(cli) != identity['cli_sha256']:
        report['status'] = 'failed'
        report.setdefault('checks', []).append({'name': 'executable_unchanged', 'passed': False,
                                               'details': 'Executable changed during compatibility checks.'})
    return report



def recorded_cli(root, run, selected=None):
    """Reuse a recorded executable; never silently follow a changed PATH shortcut."""
    if not supported_platform():
        raise ValueError('Only Apple Silicon macOS is supported by this draft.')
    manifest_path = root / run / 'audit' / 'setup.json'
    try:
        manifest = json.loads(manifest_path.read_text())
    except (OSError, ValueError) as exc:
        raise ValueError('Executable identity record is missing or invalid; revalidation is required.') from exc
    if (not isinstance(manifest, dict)
            or not isinstance(manifest.get('cli_version'), str)
            or not re.fullmatch(VERSION_PATTERN, manifest['cli_version'])
            or not isinstance(manifest.get('cli'), str)
            or not isinstance(manifest.get('cli_sha256'), str)
            or not re.fullmatch(r'[0-9a-f]{64}', manifest['cli_sha256'])):
        raise ValueError('Recorded executable identity is incomplete or unsupported; revalidation is required.')
    saved = Path(manifest['cli'])
    if not saved.is_absolute():
        raise ValueError('The recorded executable path must be absolute.')
    cli = discover_cli(saved)
    experiment = root / run
    if str(cli) != manifest['cli'] or experiment == cli or experiment in cli.parents:
        raise ValueError('The recorded executable path changed or is inside the experiment folder.')
    if selected is not None and discover_cli(selected) != cli:
        raise ValueError('The selected executable differs from this run; revalidation is required.')
    if executable_hash(cli) != manifest['cli_sha256']:
        raise ValueError('The recorded executable changed; revalidation is required.')
    return cli


def write_private(path, content):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(content)
    path.chmod(0o600)


def configuration_form(actual, expected):
    """Accept only the fixed policy and one observed, harmless Codex UI write."""
    if actual == expected:
        return 'canonical'
    if actual == expected + APPROVED_TUI_SUFFIX:
        return 'canonical_with_screen_reader_detection'
    return None


def record_launcher_event(root, run, action, event, **details):
    """Only diagnostic metadata, never credentials, prompts or terminal contents."""
    paths(root, run)
    path = root / run / 'audit' / 'launcher.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    row = {'time_utc': datetime.now(timezone.utc).isoformat(),
           'run': run, 'action': action, 'event': event}
    row.update(details)
    fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, 'a') as handle:
        handle.write(json.dumps(row) + '\n')


def resolve_root(value):
    """Resolve an explicit storage root without creating or modifying anything."""
    if not str(value).strip():
        raise ValueError('--root must name a dedicated experiment storage folder.')
    requested = Path(value).expanduser()
    if requested.is_symlink():
        raise ValueError('The experiment root must not be a symbolic link.')
    root = requested.resolve()
    if root == Path(root.anchor):
        raise ValueError('Choose a dedicated destination parent rather than the filesystem root.')
    if root.exists() and not root.is_dir():
        raise ValueError('The experiment root is an existing file, not a directory.')
    # The destination is a parent folder. It may contain the source tree as a
    # sibling; the selected experiment itself must never overlap protected data.
    source_root = Path(__file__).resolve().parent.parent
    for protected in (NORMAL.resolve(), source_root):
        if root == protected or protected in root.parents:
            raise ValueError('Choose a dedicated folder outside the normal Codex '
                             'profile and the skill source tree.')
    return root


def paths(root, run):
    if not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,47}', run):
        raise ValueError('Run name must contain lowercase letters, digits, underscores or hyphens.')
    experiment = root / run
    for protected in (NORMAL.resolve(), Path(__file__).resolve().parent.parent):
        if experiment == protected or experiment in protected.parents or protected in experiment.parents:
            raise ValueError('The experiment folder must be separate from the normal profile and skill source.')
    workspace = experiment / 'workspace'
    state = experiment / 'control'
    directories = [root, experiment, experiment / 'audit', workspace,
                   workspace / 'inputs', workspace / 'outputs', workspace / 'tmp', state, state / 'sqlite']
    files = [state / 'config.toml', state / 'auth.json',
             workspace / 'inputs' / 'task.md', experiment / 'START_HERE.md',
             experiment / 'audit' / 'setup.json', experiment / 'audit' / 'validation.md',
             experiment / 'audit' / 'launcher.jsonl']
    for path in directories + files:
        if path.is_symlink():
            raise ValueError('Managed experiment paths must not be symbolic links: ' + str(path))
    for path in directories:
        if path.exists() and not path.is_dir():
            raise ValueError('Expected an experiment directory: ' + str(path))
    for path in files:
        if path.exists() and not path.is_file():
            raise ValueError('Expected an experiment record file: ' + str(path))
    return workspace, state


def toml_path(path):
    """Quote a path as a TOML basic string, including spaces and quotation marks."""
    # JSON allows literal DEL; TOML requires it escaped. Keep non-BMP Unicode
    # literal because JSON surrogate pairs are not valid TOML Unicode escapes.
    return json.dumps(str(path), ensure_ascii=False).replace('\x7f', r'\u007f')


def configuration(root, workspace, state, web_enabled=False):
    # Neither legacy sandbox_mode nor --sandbox may override this permission profile.
    return '''forced_login_method = "chatgpt"
cli_auth_credentials_store = "file"
approval_policy = "never"
allow_login_shell = false
default_permissions = "experiment"
project_doc_max_bytes = 0
web_search = ''' + ('"live"' if web_enabled else '"disabled"') + '''

[features]
apps = false
plugins = false
memories = false
multi_agent = false
request_permissions_tool = false
hooks = false
shell_snapshot = false
computer_use = false
browser_use = false
browser_use_external = false
browser_use_full_cdp_access = false
in_app_browser = false
in_app_chat = false
in_app_local_automation = false
image_generation = false
remote_plugin = false
plugin_sharing = false
skill_search = false
skip_host_skill_discovery = true
omit_skill_descriptions = true
multi_agent_v2 = false
daemon_auto_start = false

[agents]
enabled = false

[memories]
use_memories = false
generate_memories = false

[skills]
include_instructions = false
[skills.bundled]
enabled = false

[apps._default]
enabled = false

[mcp_servers]

[shell_environment_policy]
inherit = "none"
ignore_default_excludes = false
[shell_environment_policy.set]
PATH = ''' + json.dumps(EXPERIMENT_PATH) + '''
TMPDIR = ''' + toml_path(workspace / 'tmp') + '''
TMPPREFIX = ''' + toml_path(workspace / 'tmp/zsh') + '''
PYTHONNOUSERSITE = "1"

[permissions.experiment]
extends = ":workspace"
[permissions.experiment.filesystem]
":root" = "deny"
":minimal" = "read"
":tmpdir" = "write"
":slash_tmp" = "deny"
"/Library/Developer/CommandLineTools" = "read"
''' + toml_path(state) + ''' = "deny"
''' + toml_path(root / 'audit') + ''' = "deny"
''' + toml_path(root / 'START_HERE.md') + ''' = "deny"
[permissions.experiment.network]
enabled = false
'''


def environment(workspace, state):
    # Documented Codex state selectors are scoped to the child, never exported to
    # the user's terminal or written to the normal profile. No API keys inherited.
    user = account_name()
    return {'HOME': str(NORMAL.parent), 'USER': user, 'LOGNAME': user,
            'PATH': EXPERIMENT_PATH, 'LANG': 'en_US.UTF-8',
            'TERM': os.environ.get('TERM', 'xterm-256color'),
            'TMPDIR': str(workspace / 'tmp'), 'TMPPREFIX': str(workspace / 'tmp/zsh'), 'PYTHONNOUSERSITE': '1',
            'CODEX_HOME': str(state), 'CODEX_SQLITE_HOME': str(state / 'sqlite')}


def read_approved_inputs(task, inputs=None):
    """Snapshot only explicitly selected regular files; do not scan directories."""
    if task is None:
        raise ValueError('Supply the approved Markdown task with --task FILE.')
    selected = [('task', task)] + [('supporting', value) for value in (inputs or [])]
    result, names = [], set()
    protected = NORMAL.resolve()
    for role, value in selected:
        requested = Path(value).expanduser()
        if requested.is_symlink():
            raise ValueError('Approved input files must not be symbolic links: ' + str(requested))
        source = requested.resolve(strict=True)
        if source == protected or protected in source.parents:
            raise ValueError('Personal Codex state cannot be copied as experiment input.')
        source_name = unicodedata.normalize('NFC', source.name).casefold()
        if (source_name in {'auth.json', '.env', '.netrc', 'credentials', 'credentials.json',
                            'id_rsa', 'id_ed25519'} or source_name.startswith('.env.')):
            raise ValueError('Authentication and environment credential files are not experiment inputs.')
        if role == 'task' and source.suffix.casefold() not in ('.md', '.markdown'):
            raise ValueError('The approved task must be a Markdown file (.md or .markdown).')
        name = 'task.md' if role == 'task' else source.name
        normalized = unicodedata.normalize('NFC', name).casefold()
        if normalized in names:
            raise ValueError('Input names collide, including reserved task.md: ' + name)
        names.add(normalized)
        if not stat.S_ISREG(source.stat().st_mode):
            raise ValueError('Select individual regular input files, not directories or devices.')
        fd = os.open(str(source), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise ValueError('Approved inputs must be regular files.')
            content = handle.read()
        if role == 'task':
            try:
                text = content.decode('utf-8')
            except UnicodeDecodeError as exc:
                raise ValueError('The approved Markdown task must use UTF-8 text.') from exc
            if not text.strip():
                raise ValueError('The approved task must not be empty.')
        result.append({'record': {'role': role, 'source': str(source),
                                  'destination': 'workspace/inputs/' + name,
                                  'sha256': hashlib.sha256(content).hexdigest(),
                                  'size_bytes': len(content)}, 'content': content})
    return result


def write_bytes_private(path, content):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as handle:
        handle.write(content)


def publish_setup(staging, destination):
    """Publish atomically without replacing even an empty destination on macOS."""
    # macOS SDK sys/stdio.h defines RENAME_EXCL = 0x00000004.
    if platform.system() != 'Darwin':
        raise ValueError('Exclusive setup publication currently requires macOS.')
    library = ctypes.CDLL(None, use_errno=True)
    rename = library.renamex_np
    rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(os.fsencode(staging), os.fsencode(destination), 0x00000004) != 0:
        error = ctypes.get_errno()
        raise OSError(error, 'Could not publish setup without replacing existing data: '
                      + os.strerror(error), str(destination))


def normal_config_digest():
    path = NORMAL / 'config.toml'
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def validation_text(compatibility):
    lines = ['# Setup validation', '', 'Status: prepared, not ready for research.', '',
             'Compatibility checks used temporary synthetic files, not this research session.', '',
             '| Check | Status |', '| :--- | :--- |']
    for check in compatibility.get('checks', []):
        lines.append('| ' + check['name'] + ' | ' + ('passed' if check['passed'] else 'failed') + ' |')
    lines += ['| Approved input copies and hashes | passed |',
              '| Saved configuration and input records | passed |',
              '| Normal configuration unchanged during preparation | passed |',
              '| Credential format indicates subscription only | passed |',
              '| Actual subscription authentication | not run |',
              '| Full setup tool and context isolation | not run |',
              '| Actual hosted web behavior | not run |',
              '| Model settings and usage monitoring | not run |', '',
              'Detailed compatibility evidence is in setup.json. An offline compatibility pass',
              'does not certify every model tool or the full setup. Research launch remains disabled.', '']
    return '\n'.join(lines)


def create(root, run, cli_value=None, task=None, inputs=None, web_enabled=None):
    workspace, state = paths(root, run)
    experiment = root / run
    if experiment.exists():
        raise SystemExit('Experiment folder already exists; nothing was overwritten.')
    if type(web_enabled) is not bool:
        raise ValueError('Choose public web access explicitly with --web yes or --web no.')
    materials = read_approved_inputs(task, inputs)
    cli = discover_cli(cli_value)
    if experiment == cli or experiment in cli.parents:
        raise ValueError('Keep the Codex installation outside the experiment folder.')
    compatibility = inspect_compatibility(cli, web_enabled=web_enabled)
    if compatibility.get('status') != 'passed':
        failed = [c['name'] for c in compatibility.get('checks', []) if not c.get('passed')]
        raise ValueError('Required compatibility checks did not pass: ' + ', '.join(failed)
                         + '. Use the check action for individual results. No setup was created.')
    installation = compatibility['installation']
    try:
        auth = json.loads((NORMAL / 'auth.json').read_text())
    except FileNotFoundError as exc:
        raise ValueError('Subscription login file was not found. Sign in to Codex using ChatGPT first; '
                         'this setup does not fall back to API billing.') from exc
    if (not isinstance(auth, dict) or auth.get('auth_mode') != 'chatgpt'
            or not isinstance(auth.get('tokens'), dict) or not auth['tokens']
            or auth.get('OPENAI_API_KEY')):
        raise ValueError('Expected subscription authentication only; refusing API fallback.')
    normal_before = normal_config_digest()
    config = configuration(experiment, workspace, state, web_enabled)
    launch_command = [sys.executable, str(Path(__file__).resolve()), '--root', str(root), 'launch', run]
    manifest = {'schema_version': 1, 'run': run, 'root': str(root), 'experiment': str(experiment),
                'workspace': str(workspace), 'state': str(state), **installation,
                'created_utc': datetime.now(timezone.utc).isoformat(),
                'auth_mode': 'chatgpt', 'web_enabled': web_enabled,
                'preparation_status': 'prepared_not_validated', 'research_launch_allowed': False,
                'inputs': [entry['record'] for entry in materials],
                'input_approval_basis': 'Explicit task and supporting files supplied to create',
                'compatibility': compatibility, 'config_sha256': hashlib.sha256(config.encode()).hexdigest(),
                'normal_config_sha256': normal_before, 'normal_settings_modified': False,
                'history_imported': False, 'launch_settings': None, 'launch_command': launch_command}
    start_here = '\n'.join([
        '# Experiment setup: ' + run, '', 'Status: prepared, not ready for research.', '',
        'No research agent has started.', '',
        '* workspace/inputs/task.md: the approved task, copied exactly.',
        '* workspace/inputs/: only the explicitly listed supporting files.',
        '* workspace/outputs/: empty, reserved for later results.',
        '* control/: private configuration, subscription login and session state.',
        '* audit/setup.json: settings, input hashes and compatibility evidence.',
        '* audit/validation.md: checks completed and checks still pending.', '',
        'Public web access: ' + ('enabled' if web_enabled else 'disabled') + '.',
        'Personal connectors and terminal networking remain disabled.', '',
        'Before research can start, complete the actual setup isolation and context checks,',
        'verify subscription authentication, and configure the model and usage monitor.',
        'The current launcher refuses research. Offline validation and monitor settings can be',
        'inspected now; live authentication, model and event reporting need separate validation.', '',
        'Use the validate and validation-status actions for local isolation checks.',
        'Use monitor-config with explicit --token-target and --max-seconds to save limits,',
        'then monitor-status to inspect configured or recorded usage without launching.', '',
        'The reserved launch command below is currently blocked:', '',
        '```bash', shlex.join(launch_command), '```', '',
        'Changing inputs, configuration or the executable requires affected validation again.',
        'This root guide and the control/audit directories are outside participant access.', ''])
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    staging = Path(tempfile.mkdtemp(prefix='.' + run + '-setup-', dir=str(root)))
    try:
        for relative in ('workspace', 'workspace/inputs', 'workspace/outputs', 'workspace/tmp',
                         'control', 'control/sqlite', 'audit'):
            (staging / relative).mkdir(parents=True, exist_ok=True, mode=0o700)
        for entry in materials:
            destination = staging / entry['record']['destination']
            write_bytes_private(destination, entry['content'])
            if hashlib.sha256(destination.read_bytes()).hexdigest() != entry['record']['sha256']:
                raise ValueError('Copied input integrity check failed.')
        write_private(staging / 'control' / 'config.toml', config)
        write_private(staging / 'control' / 'auth.json', json.dumps(auth))
        if normal_config_digest() != normal_before:
            raise ValueError('Normal configuration changed during preparation; review before retrying.')
        write_private(staging / 'audit' / 'setup.json', json.dumps(manifest, indent=2) + '\n')
        write_private(staging / 'audit' / 'validation.md', validation_text(compatibility))
        write_private(staging / 'START_HERE.md', start_here)
        paths(root, run)
        publish_setup(staging, experiment)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    print(json.dumps({'created': run, 'root': str(root), 'experiment': str(experiment),
                      'workspace': str(workspace), 'auth_mode': 'chatgpt',
                      'status': 'prepared_not_validated', 'research_launch_allowed': False}))


def base_command(cli, workspace, state):
    # macOS cannot apply the Codex subprocess sandbox inside another Seatbelt
    # process. The verified native profile therefore enforces tool access.
    return [str(cli), '--no-daemon', '-C', str(workspace)]


def load_helper(name):
    path = Path(__file__).resolve().with_name(name + '.py')
    spec = importlib.util.spec_from_file_location('isolated_experiment_' + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def save_audit_json(path, value):
    """Replace an operator record privately and atomically; refuse symlink targets."""
    if path.is_symlink() or not path.parent.is_dir() or path.parent.is_symlink():
        raise ValueError('Invalid audit destination; no record was changed.')
    fd, filename = tempfile.mkstemp(prefix='.' + path.name + '-', dir=str(path.parent))
    temporary = Path(filename)
    try:
        with os.fdopen(fd, 'w') as handle:
            json.dump(value, handle, indent=2)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(temporary), str(path))
    finally:
        if temporary.exists():
            temporary.unlink()


def monitor_configuration(experiment, token_target, max_seconds):
    """Save explicit limits only. This never starts a participant or model call."""
    monitor = load_helper('monitor')
    # Let the same implementation validate limits for saved settings and execution.
    monitor.UsageMonitor(token_target, max_seconds)
    record = {'schema_version': 1, 'token_target': token_target,
              'max_seconds': max_seconds,
              'metric': 'input_tokens - cached_input_tokens + output_tokens',
              'token_limit_is_hard': False, 'research_started': False,
              'created_utc': datetime.now(timezone.utc).isoformat(),
              'monitor_sha256': hashlib.sha256(
                  Path(__file__).with_name('monitor.py').read_bytes()).hexdigest(),
              'limitations': ['Usage is reported after work and can overshoot the target.',
                              'Interrupted or missing usage is marked uncertain.',
                              'This metric is not a subscription billing meter.']}
    path = experiment / 'audit' / 'monitor_config.json'
    if path.exists() or path.is_symlink():
        raise ValueError('Monitor settings already exist; explicit revision is required. '
                         'Existing allowances were not changed.')
    write_bytes_private(path, (json.dumps(record, indent=2) + '\n').encode())
    return record


def load_monitor_settings(experiment):
    path = experiment / 'audit' / 'monitor_config.json'
    if path.is_symlink():
        raise ValueError('Monitor settings must not be a symbolic link.')
    record = json.loads(path.read_text())
    if not isinstance(record, dict) or record.get('schema_version') != 1:
        raise ValueError('Unsupported monitor settings.')
    expected = hashlib.sha256(Path(__file__).with_name('monitor.py').read_bytes()).hexdigest()
    if record.get('monitor_sha256') != expected:
        raise ValueError('The monitor changed; review and revalidate its recorded settings.')
    load_helper('monitor').UsageMonitor(record.get('token_target'), record.get('max_seconds'))
    return record


def monitor_status(experiment):
    settings = load_monitor_settings(experiment)
    path = experiment / 'audit' / 'usage_status.json'
    if path.is_symlink():
        raise ValueError('Usage status must not be a symbolic link.')
    if not path.exists():
        return {'state': 'configured_not_started', 'recorded_tokens': 0,
                'remaining_tokens': settings['token_target'],
                'max_seconds': settings['max_seconds'], 'research_started': False,
                'token_limit_is_hard': False}
    return {'state': 'recorded_snapshot', 'settings': settings,
            'usage': json.loads(path.read_text()),
            'notice': 'A saved snapshot is not proof that a process is currently running.'}


def validate_setup(root, run, cli, expected_config):
    """Use harmless local probes, without research turns or live credentials."""
    experiment = root / run
    report = load_helper('isolation').validate(
        experiment, cli, expected_config, environment, launcher_path=Path(__file__))
    report['launcher_sha256'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    report['research_launch_allowed'] = False
    save_audit_json(experiment / 'audit' / 'isolation.json', report)
    lines = ['# Setup validation', '',
             'Offline validation: ' + report['status'] + '. Research launch remains disabled.', '',
             'No model call was made. Local diagnostics used disposable state without credentials.', '',
             '| Check | Status |', '| :--- | :--- |']
    for check in report.get('checks', []):
        lines.append('| ' + check['name'] + ' | ' + check.get('status',
                     'passed' if check.get('passed') else 'failed') + ' |')
    lines += ['', 'Detailed results and evidence hashes are in isolation.json.',
              'Changing the inputs, configuration, executable or checking code invalidates that evidence.',
              'Subscription service behavior, hosted browsing and live tool behavior are not certified',
              'by these local tests. Token monitoring is tested separately with synthetic events.', '']
    path = experiment / 'audit' / 'validation.md'
    if path.is_symlink():
        raise ValueError('Validation report must not be a symbolic link.')
    write_private(path, '\n'.join(lines))
    return report


def isolation_status(experiment, cli):
    path = experiment / 'audit' / 'isolation.json'
    if path.is_symlink():
        raise ValueError('Isolation evidence must not be a symbolic link.')
    if not path.exists():
        return {'offline_validation': 'not_run', 'research_launch_allowed': False}
    report = json.loads(path.read_text())
    current = load_helper('isolation').evidence_current(report, experiment, cli,
                                                       launcher_path=Path(__file__))
    return {'offline_validation': 'passed_current' if current else 'failed_or_stale',
            'research_launch_allowed': False, 'pending': report.get('pending', [])}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, metavar='FOLDER',
                        help='Parent folder for the named experiment; supply before action and run. '
                             'Relative paths are resolved from the current directory.')
    parser.add_argument('--codex-bin', metavar='FILE',
                        help='Codex executable. New setups otherwise use PATH; existing runs '
                             'use their recorded executable. Supply before action and run.')
    parser.add_argument('--task', metavar='FILE', help='Approved Markdown task; required for create.')
    parser.add_argument('--input', dest='inputs', action='append', default=[], metavar='FILE',
                        help='Approved supporting file; repeat for each file. No directories are copied.')
    parser.add_argument('--web', choices=['yes', 'no'], help='Explicit public web choice; required for create.')
    parser.add_argument('--token-target', type=int, help='Recorded usage target for monitor-config; not a hard cap.')
    parser.add_argument('--max-seconds', type=float, help='Elapsed time limit for monitor-config.')
    parser.add_argument('action', choices=['preview', 'check', 'create', 'launch', 'exec', 'sandbox',
                                         'prompt', 'features', 'startup', 'login-status',
                                         'validate', 'validation-status', 'monitor-config', 'monitor-status'])
    parser.add_argument('run')
    parser.add_argument('arguments', nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.action != 'monitor-config' and (args.token_target is not None or args.max_seconds is not None):
        parser.error('Usage limits belong to monitor-config; they do not launch research.')
    if args.action not in ('preview', 'check', 'create') and (args.task or args.inputs or args.web is not None):
        parser.error('Task, inputs and web access are fixed at creation; these options do not change an existing setup.')
    if args.action != 'sandbox' and args.arguments:
        parser.error(args.action + ' takes only a run name; put options before the action.')
    try:
        root = resolve_root(args.root)
        workspace, state = paths(root, args.run)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if args.action in ('preview', 'check', 'create'):
        if args.arguments:
            parser.error(args.action + ' takes only a run name; put --root before the action.')
        if args.action == 'preview':
            print(json.dumps({'preview_only': True, 'root': str(root),
                              'experiment': str(root / args.run),
                              'workspace': str(workspace), 'private_state': str(state),
                              'audit_directory': str(root / args.run / 'audit'),
                              'task_source': args.task, 'supporting_sources': args.inputs,
                              'web_enabled': None if args.web is None else args.web == 'yes',
                              'installation': installation_preview(args.codex_bin),
                              'configuration': None if args.web is None else configuration(
                                  root / args.run, workspace, state, args.web == 'yes')}, indent=2))
            return
        try:
            if args.action == 'check':
                result = inspect_compatibility(discover_cli(args.codex_bin), web_enabled=args.web == 'yes')
                print(json.dumps(result, indent=2))
                if result.get('status') != 'passed':
                    raise SystemExit(1)
                return
            return create(root, args.run, args.codex_bin, task=args.task, inputs=args.inputs,
                          web_enabled=None if args.web is None else args.web == 'yes')
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    if args.action in ('launch', 'exec'):
        parser.error('Research launch is disabled in this draft. Offline isolation checks and '
                     'simulated monitoring do not replace a separately authorised live validation '
                     'of authentication, selected model and runtime usage reporting.')
    if not (state / 'config.toml').exists():
        parser.error('Create a separate run first.')
    if workspace.is_symlink() or state.is_symlink():
        parser.error('Run directories must not be symbolic links.')
    try:
        manifest = json.loads((root / args.run / 'audit' / 'setup.json').read_text())
        if not isinstance(manifest, dict) or type(manifest.get('web_enabled')) is not bool:
            raise ValueError('The setup record has no valid web choice; revalidation is required.')
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    actual_config = (state / 'config.toml').read_text()
    form = configuration_form(actual_config, configuration(root / args.run, workspace, state,
                                                          manifest['web_enabled']))
    config_hash = hashlib.sha256(actual_config.encode()).hexdigest()
    if form is None:
        record_launcher_event(root, args.run, args.action, 'configuration_rejected',
                              config_sha256=config_hash)
        parser.error('Experimental configuration changed; review and revalidate before use.')
    try:
        cli = recorded_cli(root, args.run, args.codex_bin)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if args.action in ('validate', 'validation-status', 'monitor-config', 'monitor-status'):
        try:
            if args.action == 'validate':
                result = validate_setup(root, args.run, cli, actual_config)
            elif args.action == 'validation-status':
                result = isolation_status(root / args.run, cli)
            elif args.action == 'monitor-config':
                result = monitor_configuration(root / args.run, args.token_target, args.max_seconds)
            else:
                result = monitor_status(root / args.run)
            print(json.dumps(result, indent=2))
            if args.action == 'validate' and result.get('status') != 'passed':
                raise SystemExit(1)
            return
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    cmd = base_command(cli, workspace, state)
    if args.action == 'sandbox':
        cmd += ['sandbox', '-P', 'experiment', '-C', str(workspace)] + args.arguments
    elif args.action == 'prompt':
        cmd += ['debug', 'prompt-input', 'ISOLATION_PREFLIGHT_ONLY']
    elif args.action == 'features':
        cmd += ['features', 'list']
    elif args.action == 'startup':
        cmd += ['app-server', '--strict-config', '--print-startup-config']
    elif args.action == 'login-status':
        cmd += ['login', 'status']
    record_launcher_event(root, args.run, args.action, 'configuration_validated',
                          configuration_form=form, config_sha256=config_hash)
    os.chdir(workspace)
    try:
        os.execve(cmd[0], cmd, environment(workspace, state))
    except OSError as exc:
        record_launcher_event(root, args.run, args.action, 'launch_failed', errno=exc.errno)
        raise


if __name__ == '__main__':
    main()
