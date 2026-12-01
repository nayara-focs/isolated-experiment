"""Publish verified coordinator deliverables for readers. No model or process calls."""
import hashlib
import importlib.util
import os
from pathlib import Path
import re
import stat
import uuid

PHASES = ('research', 'objection', 'response', 'judgment')
SUFFIX = {'research': 'report', 'objection': 'objection', 'response': 'response', 'judgment': 'verdict'}
MAX_PRESENTATION_BYTES = 16 * 1024 * 1024


def require(condition, message):
    if not condition:
        raise ValueError(message)


def helper():
    path = Path(__file__).resolve().with_name('handoff.py')
    spec = importlib.util.spec_from_file_location('presentation_handoff', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def digest(content):
    return hashlib.sha256(content).hexdigest()


def file_info(content):
    return {'sha256': digest(content), 'bytes': len(content)}


def read_existing(directory_fd, name):
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                         dir_fd=directory_fd)
    try:
        before = os.fstat(descriptor)
        require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1,
                'Published result must be a regular file without hardlinks.')
        require(0 < before.st_size <= MAX_PRESENTATION_BYTES, 'Published result size is invalid.')
        parts, remaining = [], MAX_PRESENTATION_BYTES + 1
        while remaining:
            block = os.read(descriptor, min(65536, remaining))
            if not block:
                break
            parts.append(block)
            remaining -= len(block)
        content = b''.join(parts)
        after = os.fstat(descriptor)
        current = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        signature = lambda item: (item.st_dev, item.st_ino, item.st_mode, item.st_nlink,
                                  item.st_size, item.st_mtime_ns, item.st_ctime_ns)
        require(signature(before) == signature(after) == signature(current)
                and len(content) == before.st_size, 'Published result changed during verification.')
        return content
    finally:
        os.close(descriptor)


def write_file(directory_fd, name, content, previous=None):
    """Exclusive first publication; replace only a verified coordinator-owned summary."""
    require(0 < len(content) <= MAX_PRESENTATION_BYTES, 'Presentation exceeds its size limit.')
    if previous is not None:
        require(file_info(read_existing(directory_fd, name)) == previous,
                'Previously published result changed; refusing to overwrite it.')
    temporary = '.presentation-' + uuid.uuid4().hex
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                         0o600, dir_fd=directory_fd)
    try:
        try:
            view = memoryview(content)
            while view:
                count = os.write(descriptor, view)
                require(count > 0, 'Presentation write made no progress.')
                view = view[count:]
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        require(read_existing(directory_fd, temporary) == content, 'Presentation copy verification failed.')
        if previous is None:
            # Link and unlink publish without replacing a destination that appeared meanwhile.
            os.link(temporary, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd,
                    follow_symlinks=False)
            os.unlink(temporary, dir_fd=directory_fd)
        else:
            require(file_info(read_existing(directory_fd, name)) == previous,
                    'Published result changed before replacement.')
            os.replace(temporary, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
    finally:
        try:
            os.unlink(temporary, dir_fd=directory_fd)
        except FileNotFoundError:
            pass
    require(read_existing(directory_fd, name) == content, 'Published presentation verification failed.')


def readable_documents(report, contents):
    completed = report['status'] == 'completed'
    status = 'Complete' if completed else 'Partial: experiment has not completed successfully'
    phases = ', '.join(report['completed_phases']) or 'none'
    preface = ('Status: ' + status + '.\n\nCompleted phases: ' + phases + '.\n\n'
        'Only verified deliverables from completed phases appear here. Runtime completion does not '
        'establish scientific correctness. No automatic retry or additional model call creates this view.\n\n')
    usage = report.get('recorded_tokens')
    if type(usage) is int and usage >= 0:
        preface += ('Recorded usage for this attempt: ' + format(usage, ',')
            + ' tokens using input minus cached input plus output. This is not a billing total.\n\n')
    links = ''.join('* [' + name + '](' + name + ')\n' for name in contents)
    if not contents:
        links = 'No completed phase deliverables are available yet.\n'
    details = ('Technical records and partial workspace drafts remain in [run_details](../run_details/). '
        'See the [experiment report](../run_details/audit/experiment_report.json) for status and accounting.\n')
    readme = ('# Experiment results\n\n' + preface
        + 'Read [RESULTS.md](RESULTS.md) to view every accepted deliverable in one document.\n\n'
        + links + '\n' + details)
    combined = '# Collected experiment results\n\n' + preface + links + '\n'
    for name, content in contents.items():
        combined += '## ' + name + '\n\n' + content.decode('utf-8').rstrip() + '\n\n'
    combined += details
    return {'RESULTS.md': combined.encode('utf-8'), 'README.md': readme.encode('utf-8')}


def publish_results(results_dir, report, *, advocates, judge, archive_root, previous=None):
    """Copy accepted named artifacts and return a manifest for the private audit directory.

    Historical relocation may supply rebased records in memory. Original audit JSON
    and participant files are never edited. Only explicit frozen records are read.
    """
    handoff = helper()
    results_dir, archive_root = handoff._absolute(results_dir), handoff._absolute(archive_root)
    require(results_dir.name == 'results', 'Publish into the experiment results directory.')
    require(archive_root == results_dir.parent / 'run_details' / 'audit' / 'artifacts',
            'Frozen artifacts must be in this experiment run_details/audit/artifacts.')
    roles = [*advocates, judge]
    require(len(advocates) == 2 and len(set(roles)) == 3
            and all(isinstance(role, str) and re.fullmatch(r'[a-z][a-z0-9_]{0,39}', role) for role in roles),
            'Supply the two advocate identities and distinct judge identity.')
    require(isinstance(report, dict) and report.get('status') in {'prepared', 'running', 'completed', 'failed'},
            'Unrecognized experiment status.')
    phases = report.get('completed_phases')
    require(isinstance(phases, list) and phases == list(PHASES[:len(phases)]),
            'Completed phases must be an ordered protocol prefix.')
    require(report['status'] != 'completed' or phases == list(PHASES),
            'Completed results require all four phases.')
    artifacts = report.get('artifacts')
    require(isinstance(artifacts, dict), 'Frozen artifact records are required.')
    expected = {role + '_' + SUFFIX[phase] + '.md': (role, phase)
                for phase in PHASES for role in ([judge] if phase == 'judgment' else advocates)}
    require(set(artifacts) <= set(expected), 'Unrecognized artifact cannot enter results.')
    contents = {}
    for name, (role, phase) in expected.items():
        if phase not in phases:
            continue
        require(name in artifacts, 'Completed phase is missing a designated artifact.')
        record = artifacts[name]
        require(isinstance(record, dict), 'Frozen artifact record must be an object.')
        require(record.get('filename') == name and record.get('path') == str(archive_root / phase / name)
                and record.get('provenance') == {'role': role, 'phase': phase},
                'Artifact does not match its designated frozen path and provenance.')
        contents[name] = handoff.verify_record(record)
    documents = {**contents, **readable_documents(report, contents)}
    previous_files = {} if previous is None else previous.get('files')
    require(isinstance(previous_files, dict) and set(previous_files) <= set(documents),
            'Previous presentation manifest is invalid or removes accepted artifacts.')
    if previous is not None:
        require(previous.get('schema_version') == 1 and previous.get('results_dir') == str(results_dir),
                'Previous presentation belongs to another directory.')
    with handoff._directory(results_dir.parent) as root_fd:
        with handoff._child_directory(root_fd, 'results', create=True) as results_fd:
            require(set(os.listdir(results_fd)) == set(previous_files),
                    'Unexpected result entries; refusing to replace or include them.')
            for name, info in previous_files.items():
                require(file_info(read_existing(results_fd, name)) == info,
                        'Previously published result changed.')
            # Artifact bytes never change. Generated reading views are updated at phase boundaries.
            for name, content in documents.items():
                old = previous_files.get(name)
                if old == file_info(content):
                    continue
                require(name not in contents or old is None, 'Accepted artifact bytes cannot be replaced.')
                write_file(results_fd, name, content, previous=old)
    return {'schema_version': 1, 'results_dir': str(results_dir), 'status': report['status'],
            'completed_phases': list(phases), 'files': {name: file_info(content) for name, content in documents.items()},
            'artifact_sha256': {name: digest(content) for name, content in contents.items()}}
