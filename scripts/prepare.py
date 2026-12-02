#!/usr/bin/env python3
"""Prepare, validate and configure from one explicit settings file. Never launch."""
import argparse
import contextlib
from datetime import datetime, timezone
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sys
import tempfile
from types import SimpleNamespace

# Preview must not create helper import caches in the installed skill.
sys.dont_write_bytecode = True


FIELDS = {'schema_version', 'name', 'destination', 'task', 'inputs', 'web',
          'model', 'reasoning', 'token_target', 'max_seconds'}
OPTIONAL = {'codex_bin'}


def helper(name):
    path = Path(__file__).resolve().with_name(name + '.py')
    spec = importlib.util.spec_from_file_location('prepare_' + name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def require(condition, message):
    if not condition:
        raise ValueError(message)


def _object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, 'Duplicate settings field: ' + key)
        result[key] = value
    return result


def _constant(value):
    raise ValueError('Nonfinite JSON numbers are not allowed.')


def file_bytes(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, 'rb') as handle:
        require(stat.S_ISREG(os.fstat(handle.fileno()).st_mode), 'Settings must be a regular file.')
        content = handle.read(2 * 1024 * 1024 + 1)
    require(len(content) <= 2 * 1024 * 1024, 'Settings file exceeds the size limit.')
    return content


def relative_path(value, parent, field):
    require(isinstance(value, str) and bool(value.strip()), field + ' must be a nonempty path.')
    path = Path(value).expanduser()
    return path if path.is_absolute() else parent / path


def load_plan(settings_path, *, lab=None, configuration=None, require_new=True):
    """Read selected settings and approved inputs only; no writes or processes."""
    lab, configuration = lab or helper('lab'), configuration or helper('configure_run')
    requested = Path(settings_path).expanduser()
    require(not requested.is_symlink(), 'Settings file must not be a symbolic link.')
    path = requested.resolve(strict=True)
    require(path.suffix.lower() == '.json', 'Use a JSON settings file.')
    normal = lab.NORMAL.resolve()
    require(path != normal and normal not in path.parents and path.name != 'auth.json',
            'Personal authentication state cannot be used as experiment settings.')
    content = file_bytes(path)
    try:
        spec = json.loads(content.decode('utf-8'), object_pairs_hook=_object, parse_constant=_constant)
    except UnicodeDecodeError as exc:
        raise ValueError('Settings must use UTF-8.') from exc
    require(isinstance(spec, dict), 'Settings must be a JSON object.')
    missing, unknown = FIELDS - spec.keys(), spec.keys() - FIELDS - OPTIONAL
    require(not missing, 'Missing settings fields: ' + ', '.join(sorted(missing)))
    require(not unknown, 'Unknown settings fields: ' + ', '.join(sorted(unknown)))
    require(type(spec['schema_version']) is int and spec['schema_version'] == 1,
            'Unsupported settings schema_version; expected 1.')
    require(isinstance(spec['name'], str), 'name must be a string.')
    require(type(spec['web']) is bool, 'web must be true or false.')
    require(isinstance(spec['model'], str) and re.fullmatch(
        r'[A-Za-z0-9][A-Za-z0-9._:-]{0,127}', spec['model']) is not None,
        'Supply an exact model identifier.')
    require(isinstance(spec['reasoning'], str) and spec['reasoning'] in configuration.REASONING,
            'Supply an explicit supported reasoning setting.')
    lab.load_helper('monitor').validate_settings(spec['token_target'], spec['max_seconds'])
    root = lab.resolve_root(relative_path(spec['destination'], path.parent, 'destination'))
    workspace, state = lab.paths(root, spec['name'])
    experiment = root / spec['name']
    if require_new:
        require(not experiment.exists(), 'Experiment already exists; use a new name. Nothing was overwritten.')
    require(isinstance(spec['inputs'], list), 'inputs must be an explicit list, possibly empty.')
    task = relative_path(spec['task'], path.parent, 'task')
    inputs = [relative_path(value, path.parent, 'inputs entry') for value in spec['inputs']]
    for selected in [task, *inputs]:
        require(selected.resolve(strict=True) != path and not selected.samefile(path),
                'The preparation settings file is private control data and cannot be a task or supporting input.')
    materials = lab.read_approved_inputs(task, inputs)
    cli_value = None
    if 'codex_bin' in spec:
        selected = relative_path(spec['codex_bin'], path.parent, 'codex_bin')
        cli_value = lab.discover_cli(selected)
    return SimpleNamespace(lab=lab, configuration=configuration, path=path, spec=spec,
        content=content, root=root, workspace=workspace, state=state, experiment=experiment,
        task=task, inputs=inputs, materials=materials, cli_value=cli_value)


def preview(plan):
    return {'status': 'preview_only', 'experiment': str(plan.experiment),
            'task_source': str(plan.task), 'inputs': [entry['record'] for entry in plan.materials],
            'model': plan.spec['model'], 'reasoning': plan.spec['reasoning'],
            'token_target': plan.spec['token_target'], 'max_seconds': plan.spec['max_seconds'],
            'web': plan.spec['web'], 'auth_mode': 'chatgpt', 'api_fallback': False,
            'model_requests': 0, 'research_launch_allowed': False}


def guide_text(result):
    lines = ['# Experiment setup', '', 'Status: `' + result['status'] + '`.', '',
        'Local isolation validation: passed with current evidence.',
        'The selected model and usage settings have been saved. No model session has started.', '',
        'Model: `' + result['model'] + '`. Reasoning: `' + result['reasoning'] + '`.',
        'Soft recorded token target: ' + str(result['token_target']) + '.',
        'Maximum elapsed seconds: ' + str(result['max_seconds']) + '.',
        'Recorded usage is input tokens minus cached input tokens plus output tokens.',
        'This is a soft target, not a hard cap or subscription billing meter.', '',
        '* workspace/inputs/task.md: the approved task.',
        '* workspace/inputs/: the explicitly selected supporting files.',
        '* workspace/outputs/: reserved for later output files.',
        '* audit/validation.md and audit/isolation.json: local validation evidence.',
        '* audit/approved_settings.json: the settings supplied for this preparation.',
        '* audit/launch_settings.json and audit/monitor_config.json: saved model and limits.',
        '* audit/preparation.json: the current preparation outcome.',
        '* control/: private runtime configuration and session state.', '',
        'Local validation does not certify all hosted context, tool or web behavior.', '']
    if result.get('launch_managed_by_coordinator'):
        lines += ['The experiment coordinator controls this participant and its stage handoffs.',
                  'Do not launch this participant separately. Inspect the parent experiment report for progress.', '']
    elif result['smoke_launch_command']:
        lines += ['The next step is the separate synthetic smoke test. Run it when you choose:', '',
                  '```bash', shlex.join(result['smoke_launch_command']), '```', '',
                  'This command is limited to the approved two reply technical check.',
                  'The general task launcher is separate from this two reply check.', '']
    else:
        lines += ['The next step is the separately launched task:', '',
                  '```bash', shlex.join(result['task_launch_command']), '```', '',
                  'The launcher will recheck the saved inputs and settings before any model request.',
                  'Completion records execution and usage, not scientific correctness.', '']
    return '\n'.join(lines)


def replace_guide(path, content, original):
    """Refresh only the newly created unchanged guide, privately and atomically."""
    require(not path.parent.is_symlink() and path.parent.is_dir(), 'Guide directory is redirected.')
    require(file_bytes(path) == original, 'The new guide changed during preparation; preserving it.')
    descriptor, temporary = tempfile.mkstemp(prefix='.START_HERE-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w') as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        require(file_bytes(path) == original, 'The new guide changed during preparation; preserving it.')
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def prepare(plan, *, emit=print, smoke=None, managed_by_coordinator=False):
    """Compose existing reviewed helpers. Preserve any published setup on failure."""
    lab, config, spec = plan.lab, plan.configuration, plan.spec
    require(file_bytes(plan.path) == plan.content, 'Settings changed after inspection; prepare again.')
    require(not plan.experiment.exists(), 'Experiment already exists; no overwrite or retry.')
    published, stage = False, 'creation'
    try:
        emit('1/3 Creating the separate setup and copying the selected task and inputs.')
        with contextlib.redirect_stdout(io.StringIO()):
            lab.create(plan.root, spec['name'], cli_value=plan.cli_value,
                       task=plan.task, inputs=plan.inputs, web_enabled=spec['web'])
        published = True
        original_guide = file_bytes(plan.experiment / 'START_HERE.md')
        manifest, _ = config.read_record(plan.experiment / 'audit/setup.json')
        require(manifest.get('inputs') == [entry['record'] for entry in plan.materials],
                'An approved input changed during preparation; this setup is preserved for inspection.')
        require(file_bytes(plan.path) == plan.content, 'Settings changed during creation.')
        lab.write_bytes_private(plan.experiment / 'audit/approved_settings.json', plan.content)
        stage = 'validation'
        emit('2/3 Checking isolation locally. No model call is started.')
        cli = lab.recorded_cli(plan.root, spec['name'])
        expected = lab.configuration(plan.experiment, plan.workspace, plan.state, spec['web'])
        actual = (plan.state / 'config.toml').read_text()
        require(lab.configuration_form(actual, expected) is not None,
                'Saved isolation policy differs from the requested setup.')
        report = lab.validate_setup(plan.root, spec['name'], cli, actual)
        emit(helper('isolation_report').render(report, plan.experiment, settings_path=plan.path))
        require(report.get('status') == 'passed' and lab.load_helper('isolation').evidence_current(
            report, plan.experiment, cli, launcher_path=Path(lab.__file__)),
            'Isolation validation did not pass with current evidence. Inspect audit/isolation.json.')
        stage = 'configuration'
        emit('3/3 Saving the exact model, reasoning and usage limits.')
        config.configure(plan.root, spec['name'], spec['model'], spec['reasoning'],
                         spec['token_target'], spec['max_seconds'])
        stage = 'finalization'
        smoke = smoke or helper('smoke')
        task = (plan.workspace / 'inputs/task.md').read_text()
        synthetic = task.rstrip('\n') == smoke.SMOKE_TASK and spec['web'] is False
        launch = ([sys.executable, str(Path(__file__).resolve().with_name('smoke.py')),
                   '--root', str(plan.root), '--run-live', spec['name']] if synthetic else None)
        runner = Path(__file__).resolve().with_name('run.py')
        require(synthetic or runner.is_file(), 'General task launcher is missing.')
        task_launch = None if synthetic else [sys.executable, str(runner), '--run-live', str(plan.path)]
        result = {'schema_version': 1, 'status': 'configured_not_started',
            'execution_kind': 'smoke' if synthetic else 'task',
            'time_utc': datetime.now(timezone.utc).isoformat(), 'experiment': str(plan.experiment),
            'settings_source': str(plan.path),
            'settings_sha256': hashlib.sha256(plan.content).hexdigest(),
            'prepare_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'model': spec['model'], 'reasoning': spec['reasoning'],
            'token_target': spec['token_target'], 'max_seconds': spec['max_seconds'],
            'token_limit_is_hard': False, 'auth_mode': 'chatgpt', 'api_fallback': False,
            'offline_validation': 'passed_current', 'model_requests': 0,
            'research_launch_allowed': False, 'smoke_launch_command': launch,
            'task_launch_command': task_launch, 'launch_command': launch or task_launch,
            'live_launch_requires_explicit_flag': True,
            'next_step': ('Run the separate synthetic smoke command when you choose.' if synthetic else
                'Run the separate task command when you choose; live runtime checks occur at launch.')}
        if managed_by_coordinator:
            result.update(launch_managed_by_coordinator=True, smoke_launch_command=None,
                task_launch_command=None, launch_command=None,
                next_step='The experiment coordinator will start this participant at its approved stage.')
        lab.save_audit_json(plan.experiment / 'audit/preparation.json', result)
        replace_guide(plan.experiment / 'START_HERE.md', guide_text(result), original_guide)
        emit('Prepared: ' + str(plan.experiment))
        emit('Status: ' + result['status'] + '. No model request was made.')
        if managed_by_coordinator:
            emit('The experiment coordinator will start this participant at its approved stage.')
        elif launch:
            emit('Launch the synthetic smoke yourself: ' + shlex.join(launch))
        else:
            emit('Launch the task yourself: ' + shlex.join(task_launch))
        return result
    except (Exception, KeyboardInterrupt, SystemExit) as exc:
        emit('Preparation stopped during ' + stage + '.')
        if published:
            failure = {'schema_version': 1, 'status': 'preparation_failed', 'stage': stage,
                'time_utc': datetime.now(timezone.utc).isoformat(), 'model_requests': 0,
                'research_launch_allowed': False, 'existing_setup_preserved': True,
                'reason': str(exc) if isinstance(exc, (ValueError, OSError)) else type(exc).__name__}
            try:
                lab.save_audit_json(plan.experiment / 'audit/preparation.json', failure)
            except (OSError, ValueError):
                pass
            emit('Published setup preserved for inspection: ' + str(plan.experiment))
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('settings', help='Reusable JSON settings file; paths are relative to this file.')
    parser.add_argument('--preview', action='store_true', help='Inspect only; do not create files or run diagnostics.')
    args = parser.parse_args(argv)
    try:
        plan = load_plan(args.settings)
        if args.preview:
            print(json.dumps(preview(plan), indent=2))
        else:
            prepare(plan)
        return 0
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
