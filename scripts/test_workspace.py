"""Run pytest with an owned, short-lived base directory."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import psutil


def linked(path):
    return path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0) & 1024)


def reclaim(path):
    try:
        marker = path / "owner.json"
        if (path.parent != Path(tempfile.gettempdir()).resolve() or not path.name.startswith("minermaster-test-")
                or linked(path) or linked(marker)):
            raise ValueError("unsafe directory")
        owner = json.loads(marker.read_text())
        if (owner["name"] != path.name or not isinstance(owner["processes"], list)
                or not all(isinstance(pid, int) and pid > 0 for pid in owner["processes"])
                or any(f.name not in {"owner.json", "work", "fixtures"} for f in path.iterdir())):
            raise ValueError("unknown owner")
        if any(psutil.pid_exists(pid) for pid in owner["processes"]):
            return
        def fail(error):
            raise error

        for root, dirs, files in os.walk(path, onerror=fail):
            if any(linked(Path(root) / item) for item in dirs + files):
                raise ValueError("linked entry")
        for attempt in range(4):
            try:
                for child in path.iterdir():
                    if child != marker:
                        shutil.rmtree(child) if child.is_dir() else child.unlink()
                marker.unlink()
                path.rmdir()
                return
            except OSError:
                if attempt == 3:
                    raise
                time.sleep(.2)
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        print("Skipped test directory", path, exc, file=sys.stderr)


@contextmanager
def isolated():
    base = Path(tempfile.gettempdir()).resolve()
    for old in base.glob("minermaster-test-*"):
        reclaim(old)
    path = Path(tempfile.mkdtemp(prefix="minermaster-test-", dir=base))
    children = []

    def mark(process=None, *, finished=False):
        if process:
            children.append(process)
        pids = [p.pid for p in children if p.poll() is None]
        if not finished:
            pids.append(os.getpid())
        (path / "owner.json").write_text(json.dumps(dict(name=path.name, processes=pids)))

    mark()
    try:
        yield path / "work", mark
    finally:
        try:
            mark(finished=True)
            reclaim(path)
        except OSError as exc:
            print("Cleanup skipped", path, exc, file=sys.stderr)


if __name__ == "__main__":
    with isolated() as (work, track):
        with subprocess.Popen([sys.executable, "-B", "-m", "pytest", *sys.argv[1:],
                               "-p", "no:cacheprovider", "--basetemp", str(work)]) as process:
            track(process)
            sys.exit(process.wait())
