"""Select unittest modules from the last successful run, independently of website receipts."""
import ast
from collections import defaultdict
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from time import monotonic

from .. import SITE_CONFIG
from ..cache import digest, hash_inventory, read_record, write_record
from .sources import InputSnapshot, scan_inputs


def _runtime():
    tools = {}
    for name in ('node', 'npm', 'git', 'esbuild'):
        path = shutil.which(name)
        if path:
            info = Path(path).stat()
            tools[name] = [path, info.st_size, info.st_mtime_ns]
    for package in ('Pillow', 'numpy', 'fonttools', 'rcssmin'):
        try:
            tools[package] = version(package)
        except PackageNotFoundError:
            pass
    return [sys.executable, sys.version, sys.platform, tools, os.getenv('PYTHONPATH')]


def _sources(root, cache, extra, core):
    folders = ('core', 'templates', 'tools', 'tests') if core else ('builder', 'archive-data')
    observed = {}
    ignore = {'__pycache__', '.git', '.build-cache', 'node_modules'}
    generated = {'cache', 'extracted', 'generated', 'extracted_images', 'extracted_scripts',
                 'extracted_settings', 'tests/evidence'}
    for name in folders:
        observed.update(scan_inputs(root / name, skip=ignore, exclude=generated if name == 'builder' else ()))
    paths = [root / SITE_CONFIG, root / 'requirements.txt']
    external = {}
    for path in extra:
        if path.is_relative_to(root):
            if path.is_dir():
                observed.update(scan_inputs(path, skip=ignore))
            else:
                paths.append(path)
        elif path.is_dir():
            external.update({str(p): p for p in scan_inputs(path, skip=ignore)})
        elif path.is_file():
            external[str(path)] = path
    snapshot = InputSnapshot(root, cache / 'unit-inputs.json', observed)
    files = {}
    for path, entry in snapshot.hash_entries(sorted(set(paths) | observed.keys()), hasher=digest):
        name, value = entry.split(b'\0', 1)
        files[name.decode()] = value.hex()
    files.update(hash_inventory(external))
    return files


def _imports(path):
    """Over-select ambiguous short names used by site-specific sys.path layouts."""
    names = set()
    for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if isinstance(node, ast.ImportFrom) and node.module:
                names.update(node.module.split('.'))
            for item in node.names:
                names.update(item.name.split('.'))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.endswith('.py'):
            names.add(Path(node.value).stem)
    return names


def affected(root, tests, before, after):
    """A changed fixture, unknown dependency or new layout requires full discovery."""
    if before.keys() != after.keys():
        return tests
    changed = {name for name in after if before[name] != after[name]}
    if not changed:
        return set()
    if any(not name.endswith('.py') or Path(name).is_absolute() for name in changed):
        return tests
    modules = defaultdict(set)
    for name in after:
        if name.endswith('.py') and not Path(name).is_absolute():
            path = Path(name)
            modules[path.parent.name if path.name == '__init__.py' else path.stem].add(name)
    consumers = defaultdict(set)
    pending = list(tests)
    visited = set()
    while pending:
        name = pending.pop()
        if name in visited:
            continue
        visited.add(name)
        for key in _imports(root / name):
            for dependency in modules.get(key, ()):
                consumers[dependency].add(name)
                pending.append(dependency)
    if not changed <= visited:
        return tests
    pending = list(changed)
    while pending:
        for dependent in consumers[pending.pop()] - changed:
            pending.append(dependent)
            changed.add(dependent)
    return changed & tests


def _run(root, directory, tests, selected):
    package = (directory / '__init__.py').is_file()
    command = [sys.executable, '-B', '-X', 'utf8', '-m', 'unittest']
    if selected == tests:
        command.extend(['discover', '-s', str(directory.relative_to(root))])
        if package:
            command.extend(['-t', str(directory.parent.relative_to(root))])
    else:
        for name in sorted(selected):
            if name.endswith('.py'):
                name = ('tests.' if package else '') + Path(name).stem
            command.append(name)
    env = os.environ.copy()
    search = [str(directory.parent), str(directory)]
    if env.get('PYTHONPATH'):
        search.append(env['PYTHONPATH'])
    env['PYTHONPATH'] = os.pathsep.join(search)
    subprocess.run(command, cwd=root, env=env, check=True)


def _signature(files, runtime):
    return sha256(json.dumps([runtime, files], sort_keys=True).encode()).hexdigest()


def _inputs(root, extra, core, keys=None):
    files = keys() if keys else _sources(root, root / '.build-cache/archive', extra, core)
    runtime = [str(root), *_runtime()]
    return dict(version=1, files=files, runtime=runtime, signature=_signature(files, runtime))


def unit_signature(root, *, unit_paths=()):
    """Include the same inputs in an enclosing site verification receipt."""
    return _inputs(root, unit_paths, False)['signature']


def plan_units(root, *, unit_paths=(), full=False, core=False, keys=None):
    """Return a test action, or None on a hit. Sites may supply explicit module signatures."""
    started = monotonic()
    directory = root / ('tests' if core else 'builder/tests')
    cache = root / '.build-cache/archive'
    receipt = cache / 'unit-tests.json'
    previous = read_record(receipt, version=1)
    extra = tuple(unit_paths)

    current = _inputs(root, extra, core, keys)
    tests = (set(current['files']) if keys else
             {p.relative_to(root).as_posix() for p in directory.glob('test*.py') if p.is_file()})
    if not tests:
        raise ValueError(f'找不到測試模組：{directory}')
    old = previous.get('files')
    selected = tests
    if (not full and isinstance(old, dict) and previous.get('runtime') == current['runtime']
            and previous.get('signature') == _signature(old, current['runtime'])):
        if not keys:
            selected = affected(root, tests, old, current['files'])
        elif old.keys() == tests:
            selected = {name for name in tests if old[name] != current['files'][name]}
    if not selected:
        print(f'沿用全部 {len(tests)} 個單元測試模組（{monotonic()-started:.2f} 秒）', flush=True)
        return

    def execute():
        names = '全部' if selected == tests else ', '.join(Path(name).stem for name in sorted(selected))
        print(f'單元測試 {len(selected)}/{len(tests)} 個模組：{names}', flush=True)
        if full:
            write_record(receipt, {})
        _run(root, directory, tests, selected)
        if _inputs(root, extra, core, keys) != current:
            raise ValueError('單元測試期間來源已變更，請重新執行。')
        write_record(receipt, current)

    return execute


def run_units(root, *, unit_paths=(), full=False, core=False):
    """Run in a clean interpreter. Only successful, stable inputs can be reused."""
    pending = plan_units(root, unit_paths=unit_paths, full=full, core=core)
    if pending:
        pending()
