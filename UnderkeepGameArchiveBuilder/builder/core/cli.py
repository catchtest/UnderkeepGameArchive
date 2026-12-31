"""Common entry point for independent static archive projects."""
import argparse
import ast
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import tomllib
from urllib.parse import urlsplit

from . import SITE_CONFIG
from .adapters import run_engine
from .metrics import explanation, report
from .workflow import check_mode


def inventory(directory):
    return {p.relative_to(directory).as_posix(): sha256(p.read_bytes().replace(b'\r\n', b'\n')).hexdigest()
            for p in sorted(directory.rglob('*'))
            if p.is_file() and p.name != 'VERSION' and '__pycache__' not in p.parts}


def check_core(directory):
    record = json.loads((directory / 'VERSION').read_text('utf8'))
    expected, actual = record['files'], inventory(directory)
    changed = sorted(k for k in expected.keys() | actual.keys() if expected.get(k) != actual.get(k))
    for name, checksum in record.get('launchers', {}).items():
        path = directory.parents[1] / name
        if not path.is_file() or sha256(path.read_bytes().replace(b'\r\n', b'\n')).hexdigest() != checksum:
            changed.append(name)
    # During sync the calling tool may already be newer than this project.
    assignments = ast.parse((directory / '__init__.py').read_text('utf8')).body
    installed = next((ast.literal_eval(item.value) for item in assignments
                      if isinstance(item, ast.Assign) and any(
                          isinstance(t, ast.Name) and t.id == 'VERSION' for t in item.targets)), None)
    if changed or not installed or record['version'] != installed:
        raise ValueError('core 與版本記錄不符 ' + ', '.join(changed or ['VERSION']))
    print(f'core {installed} OK ({len(actual)} files)')
    return actual


@contextmanager
def lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as f:
        f.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            raise ValueError(f'已有建置或驗證程序使用 {path}') from e
        yield  # Closing the file releases the OS lock, including on process exit.


@dataclass(frozen=True)
class Context:
    root: Path
    config: dict
    output: Path
    args: argparse.Namespace

    @property
    def cache(self):
        return self.root / '.build-cache' / 'archive'

    def run_python(self, script, *args):
        subprocess.run([sys.executable, '-B', '-X', 'utf8', self.root / 'builder' / script,
                        *map(str, args)], cwd=self.root, check=True)


def read_config(root):
    cfg = tomllib.loads((root / SITE_CONFIG).read_text('utf-8-sig'))
    if cfg.get('schema') != 1:
        raise ValueError('archive.toml 需要 schema = 1')
    site = cfg['site']
    name = site['name']
    if not name or name in {'.', '..'} or Path(name).name != name or any(x in name for x in '/\\:'):
        raise ValueError('site.name 必須是單一目錄名稱')
    if type(site['port']) is not int or not 1 <= site['port'] <= 65535:
        raise ValueError('site.port 超出範圍')
    if site.get('base_url'):
        url = urlsplit(site['base_url'])
        if url.scheme not in ('http', 'https') or not url.netloc:
            raise ValueError('site.base_url 必須為完整網址')
    return cfg


def main(root, plugin, argv=None):
    cfg = read_config(root)
    site = cfg['site']
    if argv is None:
        argv = sys.argv[1:]
    if argv[:1] == ['preview']:
        from .preview import preview_cli
        return preview_cli(root, site, plugin, argv[1:], base=root)

    default = root.parent / site['name']
    parser = argparse.ArgumentParser(description=site['title'], allow_abbrev=False)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--check-core', action='store_true')
    parser.add_argument('--test-only', action='store_true', help='只驗證既有網站')
    parser.add_argument('--unit-only', action='store_true', help='只跑受影響的單元測試，加 --full 可重跑全部')
    parser.add_argument('--static-only', action='store_true', help='搭配 --test-only，只做靜態驗證')
    parser.add_argument('--report', action='store_true', help='在 .build-cache/archive 產生耗時、快取及輸出分析')
    parser.add_argument('--explain', action='store_true', help='顯示觸發重建的來源與輸出變更')
    cleanup = parser.add_mutually_exclusive_group()
    cleanup.add_argument('--clean-cache', action='store_true', help='建置成功後將已失效的快取移至資源回收桶')
    cleanup.add_argument('--list-stale-cache', action='store_true', help='只預覽失效快取，不建置或移動檔案')
    plugin.configure(parser, cfg)
    if '--unit-only' in argv:
        if set(argv) - {'--unit-only', '--full'}:
            parser.error('--unit-only 只能搭配 --full')
        from .execution.units import run_units
        ctx = Context(root, cfg, default, argparse.Namespace(full='--full' in argv))
        with lock(ctx.cache / 'builder.lock'):
            if hasattr(plugin, 'run_unit_tests'):
                return plugin.run_unit_tests(ctx)
            paths = plugin.unit_paths(ctx) if hasattr(plugin, 'unit_paths') else ()
            return run_units(root, unit_paths=paths, full=ctx.args.full)
    args = parser.parse_args(argv)
    if args.list_stale_cache and len(argv) != 1:
        parser.error('--list-stale-cache 必須單獨執行')
    if args.clean_cache and (args.test_only or any(getattr(args, mode, False)
                                                   for mode in getattr(plugin, 'special_modes', ()))):
        parser.error('--clean-cache 只能搭配建置')
    if args.check_core:
        if len(argv) != 1:
            parser.error('--check-core 必須單獨執行')
        check_core(root / 'builder/core')
        return
    try:
        check_mode(args, *getattr(plugin, 'special_modes', ()))
    except ValueError as exc:
        parser.error(str(exc))
    target = (root / (args.output or default)).resolve()
    if target.is_relative_to(root) or root.is_relative_to(target):
        parser.error('輸出不得與 Builder 重疊')
    if args.test_only and not (target / 'index.html').is_file():
        parser.error(f'找不到既有網站 {target}')
    marker = site.get('index_marker')
    if marker and target.is_dir() and any(target.iterdir()):
        index = target / 'index.html'
        if not index.is_file() or marker not in index.read_text('utf8'):
            parser.error(f'輸出目錄不屬於本站 {target}')
    ctx = Context(root, cfg, target, args)
    token = sha256(os.fsencode(os.path.normcase(str(target)))).hexdigest()
    started = time.monotonic()
    with lock(ctx.cache / 'builder.lock'), lock(Path(tempfile.gettempdir()) / f'archive-{token}.lock'):
        if not args.list_stale_cache:
            with explanation(args.explain), report(ctx):
                run_engine(ctx, plugin)
        if args.clean_cache or args.list_stale_cache:
            from .recycle import clean_cache
            clean_cache(ctx, plugin, preview=args.list_stale_cache)
    print(f'{site["name"]}  {time.monotonic() - started:.2f}s', flush=True)


def entry(root, plugin):
    try:
        main(root, plugin)
    except subprocess.CalledProcessError as exc:
        raise SystemExit(exc.returncode) from None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SystemExit(f'ArchiveBuilder: {exc}') from None
