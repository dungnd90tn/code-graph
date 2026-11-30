"""Atomic generations and POSIX leases for a repository-local derived cache."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import uuid

GENERATION = re.compile(r"gen-[a-f0-9]{32}")


def write_json(path, value):
    temporary = path.with_name(f".{path.name}-{uuid.uuid4().hex}")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def lock(path, exclusive=False, blocking=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) |
                    (0 if blocking else fcntl.LOCK_NB))
        yield
    finally:
        os.close(fd)


def current(root):
    try:
        name = json.loads((root / "current.json").read_text())["generation"]
    except FileNotFoundError as exc:
        raise ValueError("Graph missing; run code-graph build or graph_build.") from exc
    if not isinstance(name, str) or not GENERATION.fullmatch(name):
        raise ValueError("Invalid generation pointer")
    path = root / name
    if path.is_symlink() or not path.is_dir():
        raise ValueError("Missing or unsafe generation")
    return path


@contextmanager
def reader(root):
    with lock(root / "lifecycle.lock"):
        generation = current(root)
        lease = lock(root / ".leases" / f"{generation.name}.lock")
        lease.__enter__()
    try:
        yield generation
    finally:
        lease.__exit__(None, None, None)


@contextmanager
def staging(root):
    try:
        with lock(root / "build.lock", exclusive=True, blocking=False):
            generation = root / f"gen-{uuid.uuid4().hex}"
            generation.mkdir()
            try:
                yield generation
            finally:
                # Only this operation's unpublished staging directory is removed.
                try:
                    published = current(root) == generation
                except ValueError:
                    published = False
                if not published:
                    shutil.rmtree(generation)
    except BlockingIOError as exc:
        raise ValueError("Another build is active; retry after it finishes.") from exc


def publish(root, generation):
    if generation.parent != root or not GENERATION.fullmatch(generation.name):
        raise ValueError("Invalid generation")
    with lock(root / "lifecycle.lock", exclusive=True):
        write_json(root / "current.json", {"generation": generation.name})


def generations(root):
    """Inspection only. Older published generations are never silently deleted."""
    if not root.exists():
        return []
    return [{"generation": p.name, "bytes": sum(f.stat().st_size for f in p.iterdir() if f.is_file())}
            for p in sorted(root.iterdir()) if GENERATION.fullmatch(p.name) and p.is_dir() and not p.is_symlink()]
