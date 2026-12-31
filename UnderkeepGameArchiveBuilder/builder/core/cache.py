"""Content hashes, stat-indexed lookups and atomic local receipts."""
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile
from time import time_ns

from . import ARCHIVE_ENTRY, SITE_CONFIG
from .execution import map_jobs
from .file_stamp import change_time, file_stamp
from .metrics import cache_result

if os.name == 'nt':
    from .execution.directory_stamps import directory_stamps

SHA256 = re.compile(r'[0-9a-f]{64}')


def valid_digest(value):
    return isinstance(value, str) and SHA256.fullmatch(value) is not None


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def entry_hashes(root):
    """Track the common Builder configuration and launcher in site receipts."""
    return dict(config=digest(root / SITE_CONFIG), launcher=digest(root / ARCHIVE_ENTRY))


def hash_inventory(files, hash_file=digest):
    """Hash independent files in batches, preserving the manifest's order."""
    items = list(files.items())

    def batch(group):
        return [(name, hash_file(path)) for name, path in group]

    groups = (items[i:i + 32] for i in range(0, len(items), 32))
    return dict(pair for group in map_jobs(batch, groups, limit=8) for pair in group)


def read_record(path, *, version=None):
    try:
        data = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or (version is not None and data.get('version') != version):
        return {}
    return data


def write_if_changed(path, content):
    try:
        if path.read_bytes() == content:
            return False
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return True


def write_record(path, data, *, indent=None):
    content = json.dumps(data, ensure_ascii=False, indent=indent,
                         separators=(',', ':') if indent is None else None)
    return write_if_changed(path, content.encode('utf8'))


def _fingerprint(path):
    info = path.stat()
    return [info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino, info.st_dev,
            change_time(path, info)]


def fingerprint(path):
    """Standalone media receipts need a comparable value even without change times."""
    stamp = _fingerprint(path)
    if not stamp[-1]:
        stamp[-1] = digest(path)
    return stamp


def _batch_stamps(paths, cutoff):
    """Fresh metadata for one inventory only. Uncertain entries take the regular path."""
    if cutoff is None:
        return {}
    folders = {}
    for path in paths:
        folders.setdefault(path.parent, []).append(path)

    def read(group):
        folder, members = group
        rows = directory_stamps(folder, identity=True)
        return {str(path): row for path in members
                if (row := rows.get(path.name)) and row[-1] < cutoff}

    result = {}
    groups = (group for group in folders.items() if len(group[1]) >= 8)
    for rows in map_jobs(read, groups, limit=8):
        result.update(rows)
    return result


def file_hashes(files, previous, binary_extensions):
    """Always read editable text. Only reuse binary hashes with stable change times."""
    previous = previous if isinstance(previous, dict) else {}
    cutoff = time_ns() - 1_000_000_000 if os.name == 'nt' else None
    observed = _batch_stamps((p for p in files.values() if p.suffix.lower() in binary_extensions),
                             cutoff) if previous else {}

    def hash_file(item):
        name, path = item
        old = previous.get(name)
        row = observed.get(str(path))
        if row and isinstance(old, dict) and old.get('stamp') == [str(path), *row] and valid_digest(old.get('sha')):
            cache_result('file_hashes', True)
            return {'stamp': old['stamp'], 'sha': old['sha']}
        before = _fingerprint(path)
        change = before[-1]
        stable = change and (cutoff is None or change < cutoff)
        stamp = [str(path), *before] if stable else None
        if (stamp and path.suffix.lower() in binary_extensions and isinstance(old, dict)
                and old.get('stamp') == stamp and valid_digest(old.get('sha'))):
            cache_result('file_hashes', True)
            return {'stamp': stamp, 'sha': old['sha']}
        cache_result('file_hashes', False)
        checksum = digest(path)
        if before != _fingerprint(path):
            raise ValueError(f'File changed while hashing: {path}')
        return {'stamp': stamp, 'sha': checksum}

    stamps = hash_inventory({name: (name, path) for name, path in files.items()}, hash_file)
    return {name: entry['sha'] for name, entry in stamps.items()}, stamps


def scan_tree(root, preserve=lambda name: False, *, strict=False, skip=()):
    """List files and directories in one pass. Apply preserve at the root."""
    if strict:
        info = root.lstat()
        if (root.resolve(strict=True) != root or not stat.S_ISDIR(info.st_mode)
                or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError(f'Invalid website directory: {root}')
    elif not root.is_dir():
        return [], {}

    directories, files = [], {}
    pending = [(root, '')]
    while pending:
        directory, prefix = pending.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.name in skip or (not prefix and preserve(entry.name)):
                    continue
                name = prefix + entry.name
                path = directory / entry.name
                if strict and (entry.is_symlink() or getattr(entry.stat(follow_symlinks=False),
                        'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    raise ValueError(f'Refusing to traverse a website link or reparse point: {path}')
                if entry.is_file():
                    files[name] = path
                elif entry.is_dir(follow_symlinks=False):
                    directories.append(path)
                    pending.append((path, name + '/'))
                elif strict:
                    raise ValueError(f'Unsupported website entry: {path}')
    return directories, files


def tree_signature(root, preserve=lambda name: False, *, tracker=None, strict=False, skip=()):
    files = dict(sorted(scan_tree(root, preserve, strict=strict, skip=skip)[1].items()))
    return hash_inventory(files) if tracker is None else tracker.inventory(files)


def cached_tree_signature(root, receipt, preserve):
    """Cache digests beside the build record, with fresh inventory and change stamps."""
    files = scan_tree(root, preserve, strict=root.exists())[1]
    return cached_file_hashes(dict(sorted(files.items())), receipt)


def cached_file_hashes(files, receipt):
    """Remember only digests backed by a stable filesystem change stamp."""
    state = read_record(receipt, version=1)
    tracker = FileHashes(state.get('stamps'))
    hashes = tracker.inventory(files)
    stamps = {key: tracker.stamps[key] for path in files.values()
              if (key := str(path)) in tracker.stamps}
    if stamps != state.get('stamps'):
        write_record(receipt, dict(version=1, stamps=stamps))
    return hashes


def build_sources(directory, *, uses_local_server=False, execution=()):
    """Core publication code, excluding dispatch, release metadata, and unused preview code."""
    shared = (path for path in directory.glob('*.py') if path.name not in {'__init__.py', 'adapters.py', 'metrics.py', 'recycle.py'}
              and (uses_local_server or path.name != 'preview.py'))
    return iter(sorted([*shared, *(directory / 'execution' / name for name in execution)]))


def _metadata(path):
    try:
        info = path.lstat()
        linked = stat.S_ISLNK(info.st_mode)
        if linked:
            info = path.stat()
    except OSError as exc:
        if (exc.errno not in (errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP)
                and getattr(exc, 'winerror', None) not in (21, 123, 1921)):
            raise
        return None, False
    except ValueError:
        return None, False
    return (info if stat.S_ISREG(info.st_mode) else None), linked


def input_hash_entries(paths, root, cache_path=None, *, hasher=digest):
    """Sorted relative name, NUL, then binary digest or a missing-file marker."""
    paths = sorted(set(paths))
    if cache_path is None:
        def hash_input(path):
            info, _ = _metadata(path)
            return bytes.fromhex(hasher(path)) if info is not None else b'missing'

        for path, value in hash_inventory({path: path for path in paths}, hash_input).items():
            yield path, path.relative_to(root).as_posix().encode('utf8') + b'\0' + value
        return
    # Keep all cached source signatures on the same change-time and race checks.
    from .execution.sources import InputSnapshot
    yield from InputSnapshot(root, cache_path).hash_entries(paths, hasher=hasher)


def signature(paths, root, cache_path=None, *, salt='', hasher=digest):
    key = hashlib.sha256(salt.encode('utf8'))
    count = 0
    for _, entry in input_hash_entries(paths, root, cache_path, hasher=hasher):
        key.update(entry)
        count += 1
    return dict(signature=key.hexdigest(), files=count)


def input_digest(paths, root, salt=''):
    return signature(paths, root, salt=salt)['signature']


def cached_json(folder, name, key, produce):
    state = folder / (name + '.json')
    data = folder / (name + '.data.json')
    record = read_record(state)
    if record.get('key') == key:
        try:
            content = data.read_bytes()
            if hashlib.sha256(content).hexdigest() == record.get('sha256'):
                data = json.loads(content)
                cache_result('json', True)
                return data, True
        except (OSError, ValueError):
            pass
    cache_result('json', False)
    raw = json.dumps(produce(), ensure_ascii=False, separators=(',', ':')).encode('utf8')
    write_if_changed(data, raw)
    write_record(state, dict(key=key, sha256=hashlib.sha256(raw).hexdigest()))
    return json.loads(raw), False


class FileHashes:
    """Thread-compatible per-path cache. A station may supply a stronger OS change stamp."""
    def __init__(self, stamps=None, *, stamp=None, hasher=digest, minimum_size=0):
        self.stamps = stamps.copy() if isinstance(stamps, dict) else {}
        cutoff = time_ns() - 1_000_000_000 if os.name == 'nt' else None
        self.batch_cutoff = cutoff if stamp is None else None
        self.stamp = stamp if stamp is not None else lambda path, info: file_stamp(path, info, cutoff)
        self.hasher = hasher
        self.minimum_size = minimum_size

    def inventory(self, files, *, check_links=False):
        """Try directory records only for previous hits, then stat and recheck misses."""
        observed = _batch_stamps(files.values(), self.batch_cutoff) if self.stamps else {}

        def lookup(path):
            if check_links and path != path.resolve():
                raise ValueError(f'Build file uses a symbolic link: {path}')
            key = str(path)
            row = observed.get(key)
            if row and row[0] >= self.minimum_size:
                size, modified, _, inode, device, changed = row
                hit = self._cached(key, [device, inode, size, modified, changed])
                if hit:
                    return hit
            return self.digest(path)

        if not observed and not check_links:
            return hash_inventory(files, self.digest)
        return hash_inventory(files, lookup)

    def _cached(self, key, stamp):
        previous = self.stamps.get(key)
        if (stamp and isinstance(previous, list) and len(previous) == 2
                and previous[0] == stamp and valid_digest(previous[1])):
            cache_result('file_stamps', True)
            return previous[1]

    def digest(self, path, *, check_links=False):
        if check_links and path != path.resolve():
            raise ValueError(f'Build file uses a symbolic link: {path}')
        try:
            info = path.stat()
        except (FileNotFoundError, NotADirectoryError):
            return None
        if not stat.S_ISREG(info.st_mode):
            return None
        key = str(path)
        stamp = self.stamp(path, info) if info.st_size >= self.minimum_size else None
        if hit := self._cached(key, stamp):
            return hit
        cache_result('file_stamps', False)
        value = self.hasher(path)
        if stamp and self.stamp(path, path.stat()) != stamp:
            raise ValueError(f'File changed while checking the build: {path}')
        if stamp:
            self.stamps[key] = [stamp, value]
        return value
