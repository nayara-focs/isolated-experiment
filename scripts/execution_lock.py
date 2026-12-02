"""Exclusive local ownership for optional checks and explicit live launches."""
from contextlib import contextmanager
import errno
import fcntl
import os
from pathlib import Path
import stat


LOCK_NAME = 'execution.lock'


def _directory(path):
    """Walk directory descriptors without following any symbolic link."""
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('Execution guard requires a canonical absolute experiment path.')
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    descriptor = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _identity(metadata):
    return metadata.st_dev, metadata.st_ino


def _verify_lock(descriptor):
    metadata = os.fstat(descriptor)
    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1
            or metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) & 0o077):
        raise ValueError('Execution lock must be one private regular file owned by this user.')
    return metadata


@contextmanager
def guard(experiment):
    """Fail immediately if a check or launch owns this setup; never delete the lock.

    The persistent lock inode is shared by cooperating launchers and checkers.
    Holding it covers preflight, diagnostics or execution, and final evidence writes.
    """
    audit = Path(experiment) / 'audit'
    directory = _directory(audit)
    descriptor = None
    locked = False
    try:
        descriptor = os.open(LOCK_NAME,
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
            0o600, dir_fd=directory)
        _verify_lock(descriptor)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                raise ValueError('Another isolation check or launch already owns this experiment.') from exc
            raise
        current = _directory(audit)
        try:
            selected = os.stat(LOCK_NAME, dir_fd=current, follow_symlinks=False)
            if (_identity(os.fstat(current)) != _identity(os.fstat(directory))
                    or _identity(selected) != _identity(_verify_lock(descriptor))):
                raise ValueError('Execution lock path changed while acquiring ownership.')
        finally:
            os.close(current)
        yield
    finally:
        if descriptor is not None:
            try:
                if locked:
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)
        os.close(directory)
