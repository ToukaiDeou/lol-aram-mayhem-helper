"""Version ordering and storage shared by both verified snapshot stores."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import time

from windows_access import is_low_integrity, local_low_folder, process_integrity


def version_parts(value):
    """Read a numeric version with an optional build and revision."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+\.[0-9]+(?:\.[0-9]+){0,2}", value.strip()):
        return ()
    return tuple(int(part) for part in value.strip().split("."))


def patch_key(value):
    return version_parts(value)[:2]


CACHE_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError)


class SnapshotLocations:
    def __init__(self, bundled, default, user_folder=None):
        explicit = bundled is not None
        bundled = Path(bundled) if bundled is not None else default
        self.bundled = bundled
        if user_folder is not None or explicit:
            other = (Path(user_folder),) if user_folder is not None else ()
            self.read_folders = self.write_folders = (bundled, *other)
            return
        normal = Path(os.environ.get("LOCALAPPDATA", Path.home()))
        low = local_low_folder()
        suffix = Path("ARAMMayhemHelper") / "data" / bundled.name
        if is_low_integrity(process_integrity()):
            self.write_folders = (low / suffix, bundled)
        else:
            self.write_folders = (bundled, normal / suffix)
        self.read_folders = tuple(dict.fromkeys((bundled, normal / suffix, low / suffix)))

    def publish(self, write):
        errors = []
        for folder in self.write_folders:
            try:
                with snapshot_lock(folder):
                    return write(folder)
            except OSError as exc:
                errors.append(exc)
        raise errors[-1]


@contextmanager
def snapshot_lock(folder):
    """Serialize pointer replacement among app instances in the same directory."""
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".write.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            deadline = time.monotonic() + 3
            while True:
                lock.seek(0)
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(.05)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
            yield
