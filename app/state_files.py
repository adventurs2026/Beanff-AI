"""Small, private JSON files with atomic replacement and process-safe locks."""

from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import threading


class StateFileError(RuntimeError):
    pass


_threads_guard = threading.Lock()
_threads: dict[str, threading.RLock] = {}


@contextmanager
def locked_file(path: Path):
    """Lock a dedicated lock file; never lock a JSON inode that gets replaced."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _threads_guard:
        thread_lock = _threads.setdefault(str(path.resolve()), threading.RLock())
    with thread_lock:
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(descriptor, "r+b", buffering=0) as handle:
            if os.name == "nt":
                import msvcrt
                if os.fstat(handle.fileno()).st_size == 0:
                    handle.write(b"\0")
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                if os.name == "nt":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def read_json(path: Path, default=None):
    try:
        with Path(path).open("r", encoding="utf-8") as handle:
            text = handle.read(1_048_577)
        if len(text) > 1_048_576:
            raise ValueError("State exceeds size limit")
        return json.loads(text)
    except FileNotFoundError:
        return deepcopy(default)
    except (OSError, ValueError, UnicodeError) as exc:
        raise StateFileError("The saved server state could not be read.") from exc


def write_json(path: Path, data) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        temporary = None
        if os.name != "nt":
            # The renamed directory entry must also survive a machine failure.
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    except (OSError, ValueError, TypeError) as exc:
        raise StateFileError("The server state could not be saved.") from exc
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)
