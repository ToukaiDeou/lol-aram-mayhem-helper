"""Feed local ZIP bytes to the unmodified v1.8.1 updater in the smoke sandbox."""
import hashlib
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import types
from unittest.mock import MagicMock, patch


def stage(bundle, archive, local):
    os.environ["LOCALAPPDATA"] = str(local)
    project = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(project))
    source = subprocess.check_output(["git", "show", "v1.8.1:portable_update.py"], cwd=project)
    old = types.ModuleType("old_updater")
    exec(compile(source, "v1.8.1:portable_update.py", "exec"), old.__dict__)
    old.ROOT = bundle
    if old.VERSION != "v1.8.1" or bundle.parent != local.parent:
        raise ValueError("Expected a v1.8.1 smoke test in an isolated directory")

    events = queue.Queue()
    name = "LOL-ARAM-Mayhem-Helper_Portable_v1.9.zip"
    with archive.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
        file.seek(0)
        metadata = MagicMock(status_code=200)
        metadata.json.return_value = dict(tag_name="v1.9", draft=False, prerelease=False,
            assets=[dict(name=name, size=archive.stat().st_size, digest="sha256:"+digest)])
        download = MagicMock()
        download.__enter__.return_value.iter_content.side_effect = lambda n: iter(lambda: file.read(n), b"")
        with patch.object(old.requests, "get", side_effect=[metadata, download]) as get:
            release = old.latest()
            old.prepare(release, events, threading.Event())
            if get.call_args.args[0] != f"https://github.com/{old.REPO}/releases/download/v1.9/{name}":
                raise ValueError("Wrong legacy download URL")
    while not events.empty():
        kind, value = events.get_nowait()
        if kind == "app_error":
            raise ValueError(value)
        if kind == "app_ready" and (value/old.APP/"assets/WinRTOcrWorker.exe").is_file():
            return value.name
    raise ValueError("Legacy staging failed")


if __name__ == "__main__":
    print(stage(*(Path(arg).resolve() for arg in sys.argv[1:])))
