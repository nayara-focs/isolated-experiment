#!/usr/bin/env python3
"""Organize one completed legacy coordinated run. Preview by default; never run a model.

Historical configuration and records remain byte identical. Their old absolute
paths are resolved through a relocation map, not rewritten into new evidence.
This is an archive migration, not preparation for resuming the old sessions.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import sys

sys.dont_write_bytecode = True
ENTRIES = ('audit', 'control', 'participants', 'START_HERE.md')


def helper(name):
    spec = importlib.util.spec_from_file_location('organize_' + name,
        Path(__file__).resolve().with_name(name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def require(value, message):
    if not value:
        raise ValueError(message)


def identity(path):
    s = path.lstat()
    require(stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode),
            'Legacy records must contain ordinary files and directories, without symlinks.')
    require(not stat.S_ISREG(s.st_mode) or s.st_nlink == 1, 'Hardlinked legacy files are not supported.')
    return {'device': s.st_dev, 'inode': s.st_ino, 'mode': s.st_mode,
            'size': s.st_size, 'mtime_ns': s.st_mtime_ns,
            'kind': 'directory' if stat.S_ISDIR(s.st_mode) else 'file'}


def inventory(root):
    """Metadata only: private credentials and sessions are never opened."""
    out = {}
    def visit(path):
        item = identity(path)
        out[str(path.relative_to(root))] = item
        if item['kind'] == 'directory':
            for child in sorted(path.iterdir()):
                visit(child)
    for name in ENTRIES:
        visit(root / name)
    return out


def preflight(root):
    root = Path(os.path.abspath(Path(root).expanduser()))
    handoff = helper('handoff')
    # The no-follow walk rejects an alias in the selected root or any ancestor.
    with handoff._directory(root):
        pass
    require({p.name for p in root.iterdir()} - {'.DS_Store'} == set(ENTRIES),
            'Expected an unmodified legacy coordinated folder. Already organized or unknown entries.')
    original = inventory(root)
    with handoff._directory(root / 'audit') as fd:
        raw = handoff._read_at(fd, 'experiment_report.json')
    report = json.loads(raw)
    require(report.get('status') == 'completed', 'Only completed coordinated runs can be organized.')
    require(report.get('completed_phases') == ['research', 'objection', 'response', 'judgment'],
            'All four stages must have completed.')
    roles = report.get('participant_results', {})
    require(len(roles) == 3, 'Expected three completed participants.')
    for name, role in roles.items():
        require(role.get('status') == 'completed'
                and role.get('native_exit_code') == 0
                and role.get('monitor', {}).get('finished') is True
                and role['monitor'].get('accounting_status') == 'recorded_reconciled'
                and not role['monitor'].get('stop_reasons')
                and not role['monitor'].get('uncertainty_reasons'),
                'Every participant must have stopped cleanly with reconciled usage.')
        require(name in [p.name for p in (root / 'participants').iterdir()], 'Participant identity mismatch.')
    artifacts = report.get('artifacts', {})
    require(len(artifacts) == 7, 'Expected all seven frozen outputs.')
    advocates, judges = [], []
    for filename, record in artifacts.items():
        prov = record.get('provenance', {})
        role, phase = prov.get('role'), prov.get('phase')
        require(role in roles, 'Unknown artifact producer.')
        suffix = {'research': 'report', 'objection': 'objection', 'response': 'response',
                  'judgment': 'verdict'}.get(phase)
        require(suffix and filename == role + '_' + suffix + '.md', 'Unexpected output name.')
        require(record.get('path') == str(root / 'audit' / 'artifacts' / phase / filename),
                'Frozen output is outside this historical run.')
        require(record.get('source_workspace') == str(root / 'participants' / role / 'workspace'),
                'Output workspace is outside this historical run.')
        handoff.verify_record(record)
        handoff.verify_source(record)
        if phase == 'research':
            advocates.append(role)
        if phase == 'judgment':
            judges.append(role)
    require(len(advocates) == 2 and len(judges) == 1 and judges[0] not in advocates,
            'Unexpected advocate or judge roles.')
    return root, report, original, advocates, judges[0], hashlib.sha256(raw).hexdigest()


def plan(root):
    root, report, original, advocates, judge, digest = preflight(root)
    return {'status': 'preview_only', 'experiment': str(root), 'results': str(root / 'results'),
            'run_details': str(root / 'run_details'), 'historical_entries': list(ENTRIES),
            'historical_files': sum(v['kind'] == 'file' for v in original.values()),
            'original_report_sha256': digest, 'outputs': sorted(report['artifacts']),
            'historical_run_resumable': False, 'model_requests': 0, 'auth_contents_read': False}


def write_json(path, value):
    with path.open('x', encoding='utf-8') as f:
        os.chmod(path, 0o600)
        json.dump(value, f, indent=2)
        f.write('\n')


def apply(root):
    root, report, original, advocates, judge, digest = preflight(root)
    details, results = root / 'run_details', root / 'results'
    details.mkdir(mode=0o700)
    details_inode = details.stat().st_ino
    results_inode = None
    moved = []
    try:
        require(inventory(root) == original, 'Historical records changed before migration.')
        for name in ENTRIES:
            (root / name).rename(details / name)
            moved.append(name)
        # Renames preserve file identity and contents, including credentials,
        # without reading them. Directory timestamps may change when moved.
        after = inventory(details)
        require(after == original, 'Historical file metadata changed during migration.')
        rebased = json.loads(json.dumps(report))
        for record in rebased['artifacts'].values():
            for key in ('path', 'source', 'source_workspace'):
                old = Path(record[key])
                record[key] = str(details / old.relative_to(root))
        results.mkdir(mode=0o700)
        results_inode = results.stat().st_ino
        presentation = helper('presentation')
        manifest = presentation.publish_results(results, rebased, advocates=advocates,
            judge=judge, archive_root=details / 'audit' / 'artifacts')
        relocation = {'schema_version': 1, 'status': 'organized_completed_archive',
            'time_utc': datetime.now(timezone.utc).isoformat(), 'original_root': str(root),
            'path_mappings': [{'old': str(root / name), 'new': str(details / name)} for name in ENTRIES],
            'historical_report_sha256': digest, 'historical_bytes_rewritten': False,
            'historical_files': sum(v['kind'] == 'file' for v in original.values()),
            'preservation_check': 'Identical file identity, size, mode and modification time before and after same-filesystem rename.',
            'model_requests': 0, 'auth_contents_read': False, 'historical_run_resumable': False,
            'limitations': ['Historical absolute paths remain as originally recorded; use this map to inspect them.',
                'Historical policy and validation evidence are archival, not newly validated launch configuration.',
                'New launches require a fresh name and freshly generated configuration.']}
        write_json(details / 'relocation.json', relocation)
        write_json(details / 'results_manifest.json', manifest)
        write_json(details / 'preserved_file_inventory.json', original)
        readme = details / 'README.md'
        with readme.open('x', encoding='utf-8') as f:
            os.chmod(readme, 0o600)
            f.write('# Run details\n\nThis completed run was organized after execution. '
                'The original configuration, logs and outputs are preserved without rewriting their bytes.\n\n'
                'Open ../results/RESULTS.md for the readable outputs. '
                'The original report is audit/experiment_report.json.\n\n'
                'relocation.json maps each historical absolute path prefix to its current location. '
                'Historical configurations and validation records are archival and must not be used to resume this run. '
                'A new experiment requires a fresh name and new validation.\n\n'
                'No model or authentication calls were made during organization.\n')
        require(inventory(details) == original, 'Historical records changed after result publication.')
        return relocation
    except BaseException:
        # Only directories exclusively created by this operation are removed.
        # Historical entries are restored before removing the new metadata.
        if (results_inode is not None and results.exists() and not results.is_symlink()
                and results.stat().st_ino == results_inode):
            shutil.rmtree(results)
        require(not details.is_symlink() and details.stat().st_ino == details_inode,
                'Migration directory replaced; manual recovery of original records required.')
        for name in reversed(moved):
            require(not (root / name).exists() and not (root / name).is_symlink(),
                    'Historical destination changed; manual recovery required.')
            (details / name).rename(root / name)
        shutil.rmtree(details)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('experiment', help='Completed legacy coordinator folder.')
    parser.add_argument('--apply', action='store_true', help='Organize the completed archive; no model calls.')
    args = parser.parse_args(argv)
    try:
        result = apply(args.experiment) if args.apply else plan(args.experiment)
        print(json.dumps(result, indent=2))
        return 0
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
