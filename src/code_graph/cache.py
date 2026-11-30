"""Atomic generations, POSIX reader leases, and conservative managed retention."""
from contextlib import closing, contextmanager
import fcntl
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import time
import uuid

GENERATION = re.compile(r'gen-[a-f0-9]{32}')
DEFAULT_POLICY = {'keep': 2, 'auto_prune': True, 'min_age_seconds': 0}
KNOWN_FILES = {'graph.sqlite', 'generation.json'}


def read_json(path, default=None):
    if path.is_symlink():
        raise ValueError(f'Refusing symlink metadata: {path.name}')
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return default


def write_json(path, value):
    temporary = path.with_name(f'.{path.name}-{uuid.uuid4().hex}')
    try:
        with temporary.open('x', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def lock(path, exclusive=False, blocking=True):
    if path.parent.is_symlink():
        raise ValueError('Refusing symlink lock directory')
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) |
                    (0 if blocking else fcntl.LOCK_NB))
        yield
    finally:
        os.close(fd)


def validate_name(name):
    if not isinstance(name, str) or not GENERATION.fullmatch(name):
        raise ValueError('Invalid generation name')
    return name


def current(root):
    pointer = read_json(root / 'current.json')
    if not isinstance(pointer, dict):
        raise ValueError('Graph missing; run code-graph build or graph_build.')
    name = validate_name(pointer.get('generation'))
    path = root / name
    if path.is_symlink() or not path.is_dir():
        raise ValueError('Missing or unsafe generation')
    return path


@contextmanager
def reader(root):
    with lock(root / 'lifecycle.lock'):
        generation = current(root)
        lease = lock(root / '.leases' / f'{generation.name}.lock')
        lease.__enter__()
    try:
        yield generation
    finally:
        lease.__exit__(None, None, None)


def manager(root):
    value = read_json(root / 'manager.json')
    if value is not None and (not isinstance(value, dict) or not re.fullmatch(r'[a-f0-9]{32}', str(value.get('id', '')))):
        raise ValueError('Invalid cache manager metadata')
    return value


@contextmanager
def staging(root):
    try:
        with lock(root / 'build.lock', exclusive=True, blocking=False):
            with lock(root / 'lifecycle.lock', exclusive=True):
                owner = manager(root)
                if owner is None:
                    owner = {'id': uuid.uuid4().hex}
                    write_json(root / 'manager.json', owner)
                generation = root / f'gen-{uuid.uuid4().hex}'
                generation.mkdir()
                write_json(generation / 'generation.json', {
                    'manager_id': owner['id'], 'state': 'building', 'created_at': time.time()})
            try:
                yield generation
            finally:
                try:
                    published = current(root) == generation
                except ValueError:
                    published = False
                if not published:
                    shutil.rmtree(generation)
    except BlockingIOError as exc:
        raise ValueError('Another build is active; retry after it finishes.') from exc


def publish(root, generation):
    if generation.parent != root or not GENERATION.fullmatch(generation.name) or generation.is_symlink():
        raise ValueError('Invalid generation')
    with lock(root / 'lifecycle.lock', exclusive=True):
        marker = read_json(generation / 'generation.json')
        if not marker or marker.get('manager_id') != manager(root)['id'] or not (generation / 'graph.sqlite').is_file():
            raise ValueError('Cannot publish incomplete or foreign generation')
        write_json(generation / 'generation.json', {**marker, 'state': 'ready', 'published_at': time.time()})
        write_json(root / 'current.json', {'generation': generation.name})


def policy(root):
    custom = read_json(root / 'retention.json', {})
    if not isinstance(custom, dict) or custom.keys() - DEFAULT_POLICY.keys():
        raise ValueError('Unknown retention setting')
    value = {**DEFAULT_POLICY, **custom}
    if type(value['keep']) is not int or value['keep'] < 1:
        raise ValueError('keep must be a positive integer, including current')
    if type(value['auto_prune']) is not bool:
        raise ValueError('auto_prune must be boolean')
    if type(value['min_age_seconds']) is not int or value['min_age_seconds'] < 0:
        raise ValueError('min_age_seconds must be a nonnegative integer')
    return value


def configure(root, **changes):
    if changes.keys() - DEFAULT_POLICY.keys():
        raise ValueError('Unknown retention setting')
    with lock(root / 'lifecycle.lock', exclusive=True):
        value = {**policy(root), **changes}
        if type(value['keep']) is not int or value['keep'] < 1 or type(value['auto_prune']) is not bool:
            raise ValueError('Invalid keep or auto_prune setting')
        if type(value['min_age_seconds']) is not int or value['min_age_seconds'] < 0:
            raise ValueError('Invalid min_age_seconds setting')
        write_json(root / 'retention.json', value)
    return value


def pins(root):
    value = read_json(root / 'pins.json', {})
    if not isinstance(value, dict) or any(not GENERATION.fullmatch(n) for n in value):
        raise ValueError('Invalid cache pins')
    return value


def set_pin(root, name, enabled=True, reason=''):
    with lock(root / 'lifecycle.lock', exclusive=True):
        name = current(root).name if name == 'current' else validate_name(name)
        path = root / name
        if path.is_symlink() or not path.is_dir():
            raise ValueError('Cannot pin unknown or unsafe generation')
        value = pins(root)
        if enabled:
            value[name] = {'reason': reason, 'pinned_at': time.time()}
        else:
            value.pop(name, None)
        write_json(root / 'pins.json', value)
    return {'generation': name, 'pinned': enabled}


def _inventory(root, keep=None):
    settings = policy(root)
    if keep is not None:
        if type(keep) is not int or keep < 1:
            raise ValueError('keep must be a positive integer')
        settings['keep'] = keep
    pointer = current(root).name if (root / 'current.json').exists() else None
    owner = manager(root)
    pinned = pins(root)
    rows = []
    if not root.exists():
        return {'current': None, 'policy': settings, 'generations': []}
    for path in root.iterdir():
        if not GENERATION.fullmatch(path.name):
            continue
        reasons = []
        if path.is_symlink() or not path.is_dir():
            rows.append({'generation': path.name, 'bytes': 0, 'protected': ['unsafe_path']})
            continue
        children = list(path.iterdir())
        safe = all(p.is_file() and not p.is_symlink() and p.name in KNOWN_FILES and p.stat().st_uid == os.getuid() for p in children)
        if not safe:
            reasons.append('unknown_or_unsafe_files')
        if {p.name for p in children} != KNOWN_FILES:
            reasons.append('incomplete')
        try:
            marker = read_json(path / 'generation.json', {})
        except ValueError:
            marker = {}
        if not isinstance(marker, dict):
            marker = {}
            reasons.append('invalid_marker')
        managed = isinstance(marker, dict) and owner is not None and marker.get('manager_id') == owner['id']
        if not managed:
            reasons.append('legacy_or_foreign')
        if marker.get('state') != 'ready':
            reasons.append('incomplete')
        if path.name == pointer:
            reasons.append('current')
        if path.name in pinned:
            reasons.append('pinned')
        timestamp = marker.get('published_at', 0)
        if type(timestamp) not in {int, float} or not math.isfinite(timestamp):
            timestamp = 0
            reasons.append('invalid_timestamp')
        if time.time() - timestamp < settings['min_age_seconds']:
            reasons.append('minimum_age')
        rows.append({'generation': path.name, 'bytes': sum(p.lstat().st_size for p in children),
                     'published_at': timestamp, 'managed': managed, 'protected': reasons})
    rows.sort(key=lambda r: (r.get('published_at', 0), r['generation']), reverse=True)
    retained = [pointer] if pointer else []
    for row in rows:
        if row.get('managed') and row['generation'] not in retained and len(retained) < settings['keep']:
            retained.append(row['generation'])
    for row in rows:
        if row['generation'] in retained and 'current' not in row['protected']:
            row['protected'].append('retention')
    return {'current': pointer, 'policy': settings, 'generations': rows}


def inventory(root, keep=None):
    with lock(root / 'lifecycle.lock'):
        return _inventory(root, keep)


def generations(root):
    return inventory(root)['generations']


def _check_database(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('Unsafe or missing retained database; cleanup refused')
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise ValueError('Unhealthy retained database; cleanup refused')
        # Check graph tables, not merely a valid but empty SQLite file.
        db.execute('SELECT count(*) FROM nodes').fetchone()
        db.execute('SELECT count(*) FROM edges').fetchone()


def prune(root, keep=None, apply=False):
    """Dry-run by default. Delete only this manager's unprotected generations."""
    try:
        with lock(root / 'build.lock', exclusive=True, blocking=False):
            with lock(root / 'lifecycle.lock', exclusive=True):
                state = _inventory(root, keep)
                if apply:
                    for row in state['generations']:
                        if 'current' in row['protected'] or 'retention' in row['protected']:
                            _check_database(root / row['generation'] / 'graph.sqlite')
                deleted, eligible, freed = [], [], 0
                for row in state['generations']:
                    if row['protected']:
                        continue
                    name = row['generation']
                    try:
                        with lock(root / '.leases' / f'{name}.lock', exclusive=True, blocking=False):
                            eligible.append(name)
                            if apply:
                                shutil.rmtree(root / name)
                                deleted.append(name)
                                freed += row['bytes']
                    except BlockingIOError:
                        row['protected'].append('active_reader')
                return {**state, 'dry_run': not apply, 'eligible': eligible, 'deleted': deleted, 'freed_bytes': freed}
    except BlockingIOError as exc:
        raise ValueError('A build or cache cleanup is active; retry after it finishes.') from exc
