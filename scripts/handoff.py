"""Freeze and deliver explicitly approved text artifacts. No model or process calls.

The coordinator must call freeze_output only after the producing phase succeeds.
Directory arguments are trusted coordinator selections, never participant input.
Only the named file is read. No directory contents, code or transcripts are inferred.
"""
import contextlib
import hashlib
import os
from pathlib import Path
import re
import stat


MAX_BYTES = 2 * 1024 * 1024
TEXT_SUFFIXES = {'.md', '.txt', '.json'}
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


def require(condition, message):
    if not condition:
        raise ValueError(message)


def _absolute(value):
    raw = os.fspath(value)
    require(isinstance(raw, str) and bool(raw) and '\x00' not in raw,
            'Supply an explicit absolute directory or file path.')
    require('..' not in raw.split('/'), 'Path traversal is not permitted.')
    path = Path(raw)
    require(path.is_absolute() and path != Path('/'), 'Supply a nonroot absolute path.')
    return path


def _filename(value):
    require(isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,159}', value),
            'Select one explicit simple artifact basename.')
    require(Path(value).suffix.casefold() in TEXT_SUFFIXES,
            'Only approved Markdown, plain text or JSON artifacts are supported.')
    return value


@contextlib.contextmanager
def _directory(value, *, create=False):
    """Walk with no-follow openat calls and retain the final directory descriptor."""
    path = _absolute(value)
    descriptor = os.open('/', DIRECTORY_FLAGS)
    try:
        for name in path.parts[1:]:
            if create:
                try:
                    os.mkdir(name, 0o700, dir_fd=descriptor)
                except FileExistsError:
                    pass
            child = os.open(name, DIRECTORY_FLAGS, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        yield descriptor
    finally:
        os.close(descriptor)


@contextlib.contextmanager
def _child_directory(parent_fd, name, *, create=False):
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent_fd)
        except FileExistsError:
            pass
    descriptor = os.open(name, DIRECTORY_FLAGS, dir_fd=parent_fd)
    try:
        yield descriptor
    finally:
        os.close(descriptor)


def _signature(value):
    return (value.st_dev, value.st_ino, value.st_mode, value.st_nlink, value.st_size,
            value.st_mtime_ns, value.st_ctime_ns)


def _regular(value):
    require(stat.S_ISREG(value.st_mode), 'Artifact must be a regular file.')
    require(value.st_nlink == 1, 'Hardlinked artifacts are not allowed.')
    require(0 < value.st_size <= MAX_BYTES, 'Artifact is empty or exceeds the 2 MiB limit.')


def _text(content):
    try:
        value = content.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise ValueError('Artifact must contain UTF-8 text.') from exc
    require(bool(value.strip()) and '\x00' not in value, 'Artifact must contain nonempty text without NUL bytes.')


def _read_fd(descriptor):
    before = os.fstat(descriptor)
    _regular(before)
    chunks, remaining = [], MAX_BYTES + 1
    while remaining:
        block = os.read(descriptor, min(65536, remaining))
        if not block:
            break
        chunks.append(block)
        remaining -= len(block)
    content = b''.join(chunks)
    after = os.fstat(descriptor)
    _regular(after)
    require(_signature(before) == _signature(after) and len(content) == after.st_size,
            'Artifact changed while it was being read.')
    require(len(content) <= MAX_BYTES, 'Artifact exceeds the 2 MiB limit.')
    _text(content)
    return content, after


def _read_at(directory_fd, name):
    descriptor = os.open(name, READ_FLAGS, dir_fd=directory_fd)
    try:
        content, identity = _read_fd(descriptor)
        current = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        require(_signature(identity) == _signature(current), 'Artifact path changed while it was being read.')
        return content
    finally:
        os.close(descriptor)


def _write_exclusive(directory_fd, name, content):
    """Publish one private copy without ever replacing an existing directory entry."""
    descriptor = os.open(name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                         0o600, dir_fd=directory_fd)
    identity = os.fstat(descriptor)
    try:
        os.fchmod(descriptor, 0o600)
        view = memoryview(content)
        while view:
            written = os.write(descriptor, view)
            require(written > 0, 'Artifact write made no progress.')
            view = view[written:]
        os.fsync(descriptor)
        os.lseek(descriptor, 0, os.SEEK_SET)
        copied, after = _read_fd(descriptor)
        require(copied == content, 'Copied artifact verification failed.')
        current = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        require(_signature(after) == _signature(current), 'Artifact destination changed during publication.')
    except BaseException:
        # Remove only our own incomplete file. Never remove a concurrently replaced entry.
        try:
            current = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            if (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
                os.unlink(name, dir_fd=directory_fd)
        except FileNotFoundError:
            pass
        raise
    finally:
        os.close(descriptor)


def _outside_workspace(path, workspace):
    require(path != workspace and workspace not in path.parents,
            'Frozen coordinator artifacts must remain outside participant workspaces.')


def _provenance(role, phase):
    result = {}
    for name, value in [('role', role), ('phase', phase)]:
        if value is not None:
            require(isinstance(value, str) and 0 < len(value) <= 128 and value.strip() == value,
                    'Artifact provenance must be a short nonempty string.')
            result[name] = value
    return result


def freeze_output(workspace, filename, archive_dir, *, role=None, phase=None):
    """After successful phase completion, freeze one named output into private storage.

    The archive directory may be created; the workspace and outputs must exist.
    Existing snapshots are never overwritten. Returns a JSON serializable record.
    """
    workspace, archive_dir = _absolute(workspace), _absolute(archive_dir)
    filename = _filename(filename)
    provenance = _provenance(role, phase)
    _outside_workspace(archive_dir, workspace)
    with _directory(workspace) as workspace_fd:
        with _child_directory(workspace_fd, 'outputs') as outputs_fd:
            content = _read_at(outputs_fd, filename)
    with _directory(archive_dir, create=True) as archive_fd:
        _write_exclusive(archive_fd, filename, content)
    return {'schema_version': 1, 'path': str(archive_dir / filename), 'filename': filename,
            'sha256': hashlib.sha256(content).hexdigest(), 'bytes': len(content),
            'source_workspace': str(workspace), 'source': str(workspace / 'outputs' / filename),
            'provenance': provenance}


def _record(record):
    require(isinstance(record, dict) and type(record.get('schema_version')) is int
            and record['schema_version'] == 1, 'Unrecognized frozen artifact record.')
    filename = _filename(record.get('filename'))
    path = _absolute(record.get('path'))
    require(path.name == filename, 'Frozen filename differs from its recorded path.')
    require(type(record.get('bytes')) is int and 0 < record['bytes'] <= MAX_BYTES,
            'Invalid frozen artifact size.')
    require(isinstance(record.get('sha256'), str) and re.fullmatch(r'[0-9a-f]{64}', record['sha256']),
            'Invalid frozen artifact hash.')
    return path, filename


def _matches(record, content):
    require(len(content) == record['bytes'] and hashlib.sha256(content).hexdigest() == record['sha256'],
            'Frozen artifact content or source changed.')


def verify_record(record):
    """Return frozen bytes only if the named private snapshot still matches its record."""
    path, filename = _record(record)
    with _directory(path.parent) as archive_fd:
        content = _read_at(archive_fd, filename)
    _matches(record, content)
    return content


def verify_source(record):
    """Check a previously frozen producer output for later mutation; return its path."""
    _, filename = _record(record)
    workspace = _absolute(record.get('source_workspace'))
    source = _absolute(record.get('source'))
    require(source == workspace / 'outputs' / filename, 'Recorded source is outside its approved outputs path.')
    with _directory(workspace) as workspace_fd:
        with _child_directory(workspace_fd, 'outputs') as outputs_fd:
            content = _read_at(outputs_fd, filename)
    _matches(record, content)
    return source


def deliver(record, recipient_workspace, filename=None):
    """Copy one verified frozen artifact into the recipient's incoming directory."""
    path, original = _record(record)
    recipient_workspace = _absolute(recipient_workspace)
    filename = _filename(filename if filename is not None else original)
    _outside_workspace(path, recipient_workspace)
    content = verify_record(record)
    with _directory(recipient_workspace) as workspace_fd:
        with _child_directory(workspace_fd, 'incoming', create=True) as incoming_fd:
            _write_exclusive(incoming_fd, filename, content)
    return recipient_workspace / 'incoming' / filename


def verify_delivery(record, recipient_workspace, filename=None):
    """Detect mutation of a delivered input without replacing the participant copy."""
    _, original = _record(record)
    recipient_workspace = _absolute(recipient_workspace)
    filename = _filename(filename if filename is not None else original)
    verify_record(record)
    with _directory(recipient_workspace) as workspace_fd:
        with _child_directory(workspace_fd, 'incoming') as incoming_fd:
            content = _read_at(incoming_fd, filename)
    _matches(record, content)
    return recipient_workspace / 'incoming' / filename
