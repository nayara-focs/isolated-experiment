#!/usr/bin/env python3
"""Save explicit model and usage settings for a validated setup; never launch it."""
import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import tempfile


REASONING = ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra')


def load_lab():
    path = Path(__file__).resolve().with_name('lab.py')
    spec = importlib.util.spec_from_file_location('configure_run_lab', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_record(path):
    descriptor = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, 'rb') as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError('Expected a regular setup record.')
        content = handle.read(2 * 1024 * 1024 + 1)
    if len(content) > 2 * 1024 * 1024:
        raise ValueError('Setup record exceeds the size limit.')
    value = json.loads(content)
    if not isinstance(value, dict):
        raise ValueError('Setup record must be a JSON object.')
    return value, content


def publish_record(path, record):
    """Publish complete private settings without replacing an existing record."""
    descriptor, temporary = tempfile.mkstemp(prefix='.launch-settings-', dir=str(path.parent))
    try:
        with os.fdopen(descriptor, 'w') as handle:
            json.dump(record, handle, indent=2, allow_nan=False)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        # Same-filesystem hard link atomically refuses any existing destination.
        os.link(temporary, path, follow_symlinks=False)
    finally:
        os.unlink(temporary)


def configure(root, run, model, reasoning, token_target, max_seconds):
    if not isinstance(model, str) or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,127}', model) is None:
        raise ValueError('Supply an exact model identifier without whitespace or command flags.')
    if reasoning not in REASONING:
        raise ValueError('Supply an explicit supported reasoning setting.')
    lab = load_lab()
    lab.load_helper('monitor').validate_settings(token_target, max_seconds)
    root = lab.resolve_root(root)
    workspace, state = lab.paths(root, run)
    experiment = root / run
    setup, _ = read_record(experiment / 'audit/setup.json')
    if setup.get('auth_mode') != 'chatgpt' or type(setup.get('web_enabled')) is not bool:
        raise ValueError('Expected a prepared subscription setup with an explicit web choice.')
    expected = lab.configuration(experiment, workspace, state, setup['web_enabled'])
    if lab.configuration_form((state / 'config.toml').read_text(), expected) is None:
        raise ValueError('Isolation configuration changed; review and revalidate first.')
    cli = lab.recorded_cli(root, run)
    evidence, _ = read_record(experiment / 'audit/isolation.json')
    if not lab.load_helper('isolation').evidence_current(
            evidence, experiment, cli, launcher_path=Path(lab.__file__)):
        raise ValueError('A current passed isolation validation is required; run validate first.')
    destination = experiment / 'audit/launch_settings.json'
    monitor_path = experiment / 'audit/monitor_config.json'
    if destination.exists() or destination.is_symlink():
        raise ValueError('Launch settings already exist; no model or allowance was changed.')
    if monitor_path.is_symlink():
        raise ValueError('Monitor settings must not be a symbolic link.')
    owned_monitor = None
    try:
        if monitor_path.exists():
            settings = lab.load_monitor_settings(experiment)
            if (settings['token_target'] != token_target or settings['max_seconds'] != max_seconds):
                raise ValueError('Existing monitor limits differ; no allowance was changed.')
        else:
            lab.monitor_configuration(experiment, token_target, max_seconds)
            _, owned_monitor = read_record(monitor_path)
        settings, monitor_bytes = read_record(monitor_path)
        if (settings.get('token_target') != token_target or settings.get('max_seconds') != max_seconds
                or settings.get('metric') != 'input_tokens - cached_input_tokens + output_tokens'
                or settings.get('token_limit_is_hard') is not False
                or settings.get('research_started') is not False):
            raise ValueError('Monitor settings no longer match the requested fresh allowance.')
        record = {'schema_version': 1, 'status': 'configured_not_started',
                  'created_utc': datetime.now(timezone.utc).isoformat(),
                  'model': model, 'reasoning': reasoning,
                  'model_verification': 'pending_live_check', 'auth_mode': 'chatgpt',
                  'api_fallback': False, 'token_target': token_target,
                  'max_seconds': max_seconds, 'token_limit_is_hard': False,
                  'research_started': False, 'research_launch_allowed': False,
                  'monitor_config_sha256': hashlib.sha256(monitor_bytes).hexdigest(),
                  'isolation_fingerprint': evidence['fingerprint'],
                  'configuration_writer_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  'note': 'Saved selections only. A live controller must verify the exact model and '
                          'settings, attach trusted usage reporting, and honour the recorded limits.'}
        publish_record(destination, record)
        return record
    except BaseException:
        # Preserve pre-existing or concurrently changed settings. Only our own
        # complete, unchanged new budget record is eligible for rollback.
        if owned_monitor is not None and not (destination.exists() or destination.is_symlink()):
            try:
                _, current = read_record(monitor_path)
                if current == owned_monitor:
                    monitor_path.unlink()
            except (OSError, ValueError):
                pass
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, help='Parent of the existing named setup.')
    parser.add_argument('--model', required=True, help='Exact requested model identifier.')
    parser.add_argument('--reasoning', required=True, choices=REASONING)
    parser.add_argument('--token-target', type=int, required=True)
    parser.add_argument('--max-seconds', type=float, required=True)
    parser.add_argument('run')
    args = parser.parse_args(argv)
    try:
        result = configure(args.root, args.run, args.model, args.reasoning,
                           args.token_target, args.max_seconds)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
