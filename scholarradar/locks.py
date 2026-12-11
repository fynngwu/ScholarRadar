"""Acquire nonblocking process locks on persistent lock files."""

import errno
import os

if os.name == "nt":
    import msvcrt
else:
    import fcntl


def try_lock(path):
    """Return a file whose lifetime holds the lock, or None if it is busy."""
    stream = path.open("a+b")
    try:
        if os.name == "nt":
            # Windows supports locking one byte beyond the end of an empty file.
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        stream.close()
        if isinstance(error, BlockingIOError) or (os.name == "nt" and error.errno == errno.EACCES):
            return None
        raise
    return stream
