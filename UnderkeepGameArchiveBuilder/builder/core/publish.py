"""Publish a checked tree or an explicit list of site-owned files."""
from contextlib import contextmanager
from pathlib import Path
import os
import shutil
import stat
import tempfile
import time

from .cache import scan_tree
from .execution import map_jobs

GOOGLE_VERIFICATION = 'google2bb38367b58a7b42.html'
_GOOGLE_CONTENT = f'google-site-verification: {GOOGLE_VERIFICATION}'.encode('ascii')


class RollbackError(RuntimeError):
    """Do not discard recovery files after an incomplete rollback."""


def member(root, name):
    relative = Path(name)
    if (not relative.parts or relative.anchor or '..' in relative.parts
            or any(':' in part or part.casefold() == '.git' for part in relative.parts)):
        raise ValueError(f'Unsafe publication path: {name}')
    path = root / relative
    if path.resolve() != path:
        raise ValueError(f'Linked publication path: {path}')
    return path


def google_verification(root, *, create=False):
    """Check the site root, optionally supplying a missing file for a build."""
    path = member(root, GOOGLE_VERIFICATION)
    if create and not path.exists():
        with publish_changes(root, {GOOGLE_VERIFICATION: _GOOGLE_CONTENT}):
            return
    if not path.is_file():
        raise ValueError(f'網站根目錄缺少 Google 驗證檔：{path}')
    if path.read_bytes().rstrip(b'\r\n') != _GOOGLE_CONTENT:
        raise ValueError(f'Google 驗證檔內容錯誤：{path}')


def _file_info(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f'Linked publication path: {path}')
    if stat.S_ISDIR(info.st_mode):
        raise ValueError(f'File and folder conflict: {path}')
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f'Unsupported file: {path}')
    return info


def same_bytes(source, target):
    return _same_content(source, target, None if isinstance(source, bytes) else source.stat(), target.stat())


def _same_content(source, target, source_info, target_info):
    if isinstance(source, bytes):
        return target_info.st_size == len(source) and target.read_bytes() == source
    if source_info.st_size != target_info.st_size:
        return False
    # Staging may borrow unchanged media via hard links. Some volumes lack file IDs.
    if source_info.st_ino and os.path.samestat(source_info, target_info):
        return True
    with source.open('rb') as left, target.open('rb') as right:
        while chunk := left.read(1024 * 1024):
            if chunk != right.read(len(chunk)):
                return False
        return not right.read(1)


def _parents(path, created):
    missing = []
    while not path.exists():
        missing.append(path)
        path = path.parent
    for folder in reversed(missing):
        folder.mkdir()
        created.append(folder)


def _retry(operation):
    for attempt in range(4):
        try:
            return operation()
        except PermissionError:
            if attempt == 3:
                raise
            time.sleep(0.15 * (attempt + 1))


@contextmanager
def workspace(output):
    output.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f'.{output.name}-', dir=output.parent)).resolve()
    keep = False
    try:
        yield work
    except RollbackError:
        keep = True
        raise
    finally:
        if not keep and work.resolve() == work and work.parent == output.parent:
            shutil.rmtree(work, ignore_errors=True)


@contextmanager
def initial_site(output, files):
    """Install an in-memory site as one directory and undo it on receipt failure."""
    output = output.absolute()
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    with workspace(output) as work:
        stage = work / 'site'
        stage.mkdir()
        targets = [(member(stage, name), data) for name, data in files.items()]
        for folder in {path.parent for path, _ in targets}:
            folder.mkdir(parents=True, exist_ok=True)

        def write(item):
            path, data = item
            with path.open('xb') as stream:
                stream.write(data)

        list(map_jobs(write, targets, limit=8))
        _retry(lambda: stage.rename(output))
        try:
            yield len(targets)
        except BaseException:
            try:
                _retry(lambda: output.rename(stage))
            except OSError as error:
                raise RollbackError(f'Could not roll back new site at {output}') from error
            raise


def _plan_changes(output, changes):
    """Preflight every path once, reusing its metadata for content comparisons."""
    seen = set()
    for name, source in changes.items():
        target = member(output, name)
        if target in seen:
            raise ValueError(f'Duplicate publication path: {target}')
        seen.add(target)
        try:
            target_info = _file_info(target)
        except FileNotFoundError:
            target_info = None
        if source is None:
            if target_info is not None:
                yield None, target
            continue
        source_info = None if isinstance(source, bytes) else _file_info(source)
        if target_info is None or not _same_content(source, target, source_info, target_info):
            yield source, target


@contextmanager
def publish_changes(output, changes, *, consume=False):
    """Map relative names to source Paths, bytes or None (delete).

    The caller selects owned paths. Validate and back up before installing any
    change. Keep the backup until post-publication checks and receipt writes pass.
    consume=True transfers disposable staging files on the same volume.
    """
    output = output.resolve()
    if output == output.parent:
        raise ValueError(f'Invalid publication root: {output}')
    plan = list(_plan_changes(output, changes))
    if not plan:
        yield 0
        return

    with workspace(output) as work:
        ready = []
        for i, (source, target) in enumerate(plan):
            backup = work / f'old-{i}'
            if target.is_file():
                shutil.copy2(target, backup)
            else:
                backup = None
            incoming = work / f'new-{i}'
            if source is None:
                incoming = None
            elif isinstance(source, bytes):
                incoming.write_bytes(source)
            elif consume:
                incoming = source
            else:
                shutil.copy2(source, incoming)
            ready.append((incoming, target, backup))

        created, applied = [], []
        try:
            for incoming, target, backup in ready:
                _parents(target.parent, created)
                if incoming is None:
                    _retry(target.unlink)
                else:
                    _retry(lambda: incoming.replace(target))
                applied.append((target, backup))
            yield len(ready)
        except BaseException as exc:
            failures = []
            for target, backup in reversed(applied):
                try:
                    if backup is None:
                        target.unlink(missing_ok=True)
                    else:
                        _retry(lambda: backup.replace(target))
                except OSError as error:
                    failures.append(str(error))
            for folder in reversed(created):
                try:
                    folder.rmdir()
                except OSError as error:
                    failures.append(str(error))
            if failures:
                raise RollbackError(f'Recovery files retained at {work}: {failures}') from exc
            raise


def sync_tree(source, output, preserve=lambda name: False, *, exclude=(), extra=None,
              seed=None, validate=None):
    """Mirror generated files. extra refreshes managed metadata, seed only fills gaps."""
    source, output = source.resolve(), output.resolve()
    if source.is_relative_to(output) or output.is_relative_to(source):
        raise ValueError('Source and output overlap')
    _, incoming = scan_tree(source, lambda name: name in exclude, strict=True)
    output.mkdir(parents=True, exist_ok=True)
    directories, current = scan_tree(output, lambda name: name.casefold() == '.git' or preserve(name), strict=True)
    for name, path in (seed or {}).items():
        if not member(output, name).exists():
            incoming[name] = path
    obsolete = current.keys() - incoming.keys()
    scheduled = {name: path for name, path in incoming.items()
                 if not (preserve(Path(name).parts[0]) and member(output, name).exists())}
    if extra:
        scheduled.update(extra)
        obsolete = obsolete - extra.keys()
    scheduled.update(dict.fromkeys(sorted(obsolete)))
    with publish_changes(output, scheduled) as total:
        if validate:
            validate(output)
    for path in reversed(directories):
        try:
            path.rmdir()
        except OSError:
            pass
    copied = total - len(obsolete)
    return dict(copied=copied, kept=len(incoming.keys() | (extra or {}).keys()) - copied,
                removed=len(obsolete))
