"""Observe a source inventory once and derive independent build signatures from it."""
from hashlib import sha256
import os
from pathlib import Path
import stat
from time import time_ns

from ..cache import _metadata, digest, hash_inventory, read_record, valid_digest, write_record
from ..file_stamp import change_time
from ..metrics import cache_result

if os.name == 'nt':
    from .directory_stamps import directory_stamps


def scan_inputs(root, *, exclude=(), skip=()):
    """Collect regular files and the metadata already available from directory entries."""
    if not root.is_dir():
        return {}
    excluded = set(exclude)
    pending = [(root, '')]
    files = {}
    while pending:
        folder, prefix = pending.pop()
        with os.scandir(folder) as entries:
            for entry in entries:
                name = prefix + entry.name
                if name in excluded or entry.name in skip:
                    continue
                if entry.is_dir(follow_symlinks=False):
                    pending.append((Path(entry.path), name + '/'))
                elif entry.is_file():
                    path = Path(entry.path)
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except (FileNotFoundError, NotADirectoryError):
                        info = None
                    files[path] = info if info and stat.S_ISREG(info.st_mode) else None
    return files


def _stamp(path, info, changes=None):
    stamp = [info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    if os.name == 'nt':
        # Creation time alone cannot detect in-place writes with a restored mtime.
        row = changes.get(path.name) if changes else None
        change = (row[2] if row and row[0] == info.st_size and row[1] == info.st_mtime_ns
                  else change_time(path, info))
        stamp.append(change)
    return stamp


class InputSnapshot:
    def __init__(self, root, receipt, observed=None):
        self.root = root
        self.prefix = os.path.join(str(root), '')
        self.cutoff = time_ns() - 1_000_000_000 if os.name == 'nt' else None
        self.receipt = receipt
        self.observed = observed if observed is not None else {}
        self.cache = read_record(receipt)
        self.upgraded = False
        self.parents = {}
        self.entries = {}

    def _entry(self, path, pending):
        # Directory scans yield canonical lexical prefixes. Avoid reconstructing
        # and resolving thousands of Path objects for siblings on a cache hit.
        raw = str(path)
        relative = (raw[len(self.prefix):].replace(os.sep, '/') if raw.startswith(self.prefix)
                    else path.relative_to(self.root).as_posix())
        prefix = relative.encode('utf8') + b'\0'
        info = self.observed.get(path)
        scanned = info is not None
        linked = False
        if info is None:
            info, linked = _metadata(path)
        if info is None:
            return prefix + b'missing'
        changes = None
        if linked:
            name = str(path.resolve())
        else:
            parent, _, leaf = raw.rpartition(os.sep)
            if parent not in self.parents:
                resolved = os.path.join(str(path.parent.resolve()), '')
                batch = directory_stamps(resolved) if scanned and os.name == 'nt' else None
                self.parents[parent] = resolved, batch
            resolved, changes = self.parents[parent]
            name = resolved + leaf
        cached = self.cache.get(name)
        stamp = _stamp(path, info, changes)
        matched = isinstance(cached, dict) and cached.get('stamp') == stamp
        if changes is not None and not (matched and cached.get('single_link') is True):
            # NTFS updates the change time when a link is created. While multiple
            # names exist a writer via a different name may leave this row stale.
            # Check legacy receipts once, and linked files on every observation.
            actual = path.stat()
            if actual.st_nlink != 1 or matched:
                stamp = _stamp(path, actual)
            if matched and actual.st_nlink == 1 and cached.get('stamp') == stamp:
                cached['single_link'] = True
                self.upgraded = True
        stable = self.cutoff is None or (stamp[-1] and stamp[-1] < self.cutoff)
        if (stable and isinstance(cached, dict) and cached.get('stamp') == stamp
                and valid_digest(cached.get('sha256'))):
            cache_result('input_hashes', True)
            return prefix + bytes.fromhex(cached['sha256'])
        cache_result('input_hashes', False)
        pending[path] = name, stamp, stable, prefix
        return None

    def hash_entries(self, paths, *, hasher):
        """Return hash entries for sorted, deduplicated paths in the caller's order."""
        pending = {}
        for path in paths:
            if path not in self.entries:
                entry = self._entry(path, pending)
                if entry is not None:
                    self.entries[path] = entry
        if pending:
            def checked_hash(path):
                checksum = hasher(path)
                info = path.stat()
                if _stamp(path, info) != pending[path][1]:
                    raise ValueError(f'Source changed while hashing: {path}')
                return checksum, info.st_nlink == 1

            for path, (checksum, single) in hash_inventory({p: p for p in pending}, checked_hash).items():
                name, stamp, stable, prefix = pending[path]
                self.entries[path] = prefix + bytes.fromhex(checksum)
                if stable:
                    self.cache[name] = dict(stamp=stamp, sha256=checksum, single_link=single)
                else:
                    self.cache.pop(name, None)
        if pending or self.upgraded:
            write_record(self.receipt, self.cache)
            self.upgraded = False
        for path in paths:
            yield path, self.entries[path]

    def signature(self, paths):
        """Reuse observations for subsets without changing their order or digest format."""
        paths = sorted(set(paths))
        key = sha256()
        for _, entry in self.hash_entries(paths, hasher=digest):
            key.update(entry)
        return dict(signature=key.hexdigest(), files=len(paths))
