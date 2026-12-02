#!/usr/bin/env python3
"""Repeat local isolation checks for a fresh prepared single task. No model calls."""
import argparse
import importlib.util
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True

def helper(name):
    spec = importlib.util.spec_from_file_location(
        'check_' + name, Path(__file__).with_name(name + '.py'))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


_runner = helper('run')
require, safe_bytes, file_digest = _runner.require, _runner.safe_bytes, _runner.file_digest


def check(settings_path, *, emit=print):
    runner = helper('run')
    preparation = helper('prepare')
    selected = preparation.load_plan(settings_path, require_new=False)
    # A coordinator owns its participants from the start of preparation.
    # Never rewrite evidence which it may already have frozen in a live plan.
    meta_path = selected.experiment / 'audit/preparation.json'
    meta_bytes = safe_bytes(meta_path)
    metadata = json.loads(meta_bytes)
    require(isinstance(metadata, dict) and metadata.get('status') == 'configured_not_started',
            'Prepare the single task successfully before running this optional check.')
    require(metadata.get('launch_managed_by_coordinator', False) is False,
            'The coordinator owns this participant. Inspect its saved audit/validation.md instead.')
    details = selected.experiment.parent.parent
    coordinator = details / 'audit/STARTED.json'
    require(not (selected.experiment.parent.name == 'participants' and details.name == 'run_details'
                 and (coordinator.exists() or coordinator.is_symlink())),
            'A coordinator owns this setup; do not repeat checks during an experiment.')
    require(metadata.get('settings_source') == str(selected.path)
            and metadata.get('settings_sha256') == runner.digest(selected.content)
            and metadata.get('prepare_sha256') == file_digest(Path(preparation.__file__)),
            'Preparation or source settings changed. Prepare a fresh setup; no evidence was replaced.')
    # Initial preflight refuses stale/failed evidence, changed settings and any
    # previous live attempt. The shared guard also excludes concurrent launch.
    plan = runner.preflight(selected.path)
    require(plan.experiment == selected.experiment,
            'Experiment destination changed during inspection.')
    lock = helper('execution_lock')
    reporter = helper('isolation_report')
    with lock.guard(plan.experiment):
        runner.check_frozen(plan)
        require(safe_bytes(selected.path) == selected.content,
                'Source settings changed during inspection.')
        require(safe_bytes(meta_path) == meta_bytes,
                'Preparation metadata changed during inspection.')
        require(not (selected.experiment.parent.name == 'participants' and details.name == 'run_details'
                     and (coordinator.exists() or coordinator.is_symlink())),
                'A coordinator owns this setup; do not repeat checks during an experiment.')
        plan = runner.preflight(selected.path)
        require(plan.experiment == selected.experiment,
                'Experiment destination changed before checking.')
        require(plan.hashes[str(selected.path)] == runner.digest(selected.content),
                'Source settings changed while checking preparation bindings.')
        actual = safe_bytes(plan.state / 'config.toml').decode('utf-8')
        report = plan.lab.validate_setup(plan.root, plan.run, plan.cli, actual)
        if report.get('status') != 'passed':
            emit(reporter.render(report, plan.experiment, settings_path=selected.path))
            return False
        try:
            require(report.get('fingerprint') == plan.selections['isolation_fingerprint'],
                    'The repeated check no longer matches the approved launch settings.')
            for name, expected in plan.hashes.items():
                if Path(name) != plan.audit / 'isolation.json':
                    require(file_digest(Path(name)) == expected,
                            'Setup changed during checking. Do not launch; prepare a fresh setup.')
            final_plan = runner.preflight(selected.path)
            require(final_plan.experiment == selected.experiment,
                    'Experiment destination changed during checking.')
            require(final_plan.hashes[str(selected.path)] == runner.digest(selected.content)
                    and safe_bytes(meta_path) == meta_bytes,
                    'Preparation or source settings changed during checking.')
        except (OSError, ValueError) as exc:
            report['status'] = 'failed'
            report['checks'].append({'name': 'repeat_check_bindings', 'passed': False,
                'status': 'failed', 'details': str(exc)})
            plan.lab.save_audit_json(plan.audit / 'isolation.json', report)
            output = plan.audit / 'validation.md'
            require(not output.is_symlink(), 'Validation report was redirected.')
            plan.lab.write_private(output, reporter.render(report, plan.experiment, markdown=True))
            raise
        emit(reporter.render(report, plan.experiment, settings_path=selected.path))
        return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('settings', help='Original single-task experiment.json used during preparation.')
    args = parser.parse_args(argv)
    try:
        passed = check(args.settings)
    except (OSError, ValueError) as exc:
        print('Isolation check: NOT COMPLETED\n' + str(exc) + '\nNo model call was made.', file=sys.stderr)
        return 1
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
