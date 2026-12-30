"""Incremental, validated static publication for new plugins."""
from contextlib import ExitStack
from hashlib import sha256
from html.parser import HTMLParser
from .cache import build_sources, cached_file_hashes, digest, hash_inventory, read_record, scan_tree, write_record
from .publish import GOOGLE_VERIFICATION, google_verification, publish_changes
from .workflow import BuildPlan, current_build, execute_plans, read_only
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import unquote, urlsplit


def safe_file(root, name):
    p = root / name
    if (not name or not p.is_relative_to(root)
            or p.relative_to(root).as_posix() != name
            or '..' in p.parts or any(x.startswith('.') for x in p.relative_to(root).parts)
            or p.resolve() != p or ':' in name or '\\' in name):
        raise ValueError(f'Unsafe archive path: {name}')
    return p


def hashes(folder, receipt=None):
    files = scan_tree(folder, skip={'__pycache__'})[1]
    files = dict(sorted(files.items(), key=lambda item: item[1]))
    return hash_inventory(files) if receipt is None else cached_file_hashes(files, receipt)


class References(HTMLParser):
    def __init__(self, root, file):
        super().__init__()
        self.root, self.file = root, file

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if key not in ('src', 'href', 'poster') or not value:
                continue
            url = urlsplit(value)
            if url.scheme or url.netloc or not url.path:
                continue
            path = unquote(url.path)
            target = ((self.root if path.startswith('/') else self.file.parent) / path.lstrip('/')).resolve()
            if target.is_dir():
                target /= 'index.html'
            if not target.is_relative_to(self.root) or not target.is_file():
                raise ValueError(f'{self.file}: missing {value}')


def verify(ctx, folder, files, plugin):
    if 'index.html' not in files:
        raise ValueError('Missing index.html')
    for name in files:
        path = safe_file(folder, name)
        if path.suffix == '.html':
            parser = References(folder, path)
            parser.feed(path.read_text('utf8'))
            parser.close()
    if hasattr(plugin, 'verify'):
        plugin.verify(ctx, folder)


def _publication(root, stage, old, new):
    """Replace only owned files. Roll back on copy, verification or receipt errors."""
    changes = {}
    for name in sorted(old.keys() | new.keys()):
        path = safe_file(root, name)
        if path.exists() and name not in old:
            if name != GOOGLE_VERIFICATION:
                raise ValueError(f'Refusing to overwrite unmanaged file: {path}')
            # An older Builder may have installed the token outside its receipt.
            google_verification(root)
        if name not in new or not path.exists() or digest(path) != new[name]:
            changes[name] = stage / name if name in new else None
    return publish_changes(root, changes, consume=True)


def publish(root, stage, old, new, receipt, data):
    with _publication(root, stage, old, new):
        write_record(receipt, data, indent=2)


def _previous(ctx):
    target = ctx.output
    key = sha256(os.fsencode(str(target))).hexdigest()
    receipt = ctx.cache / f'{key}.json'
    state = read_record(receipt)
    old = state.get('files', {})

    def snapshot():
        return {n: digest(path) for n in old if (path := safe_file(target, n)).is_file()}

    return receipt, state, old, snapshot


def verify_site(ctx, plugin):
    _, _, old, snapshot = _previous(ctx)
    if not old:
        raise ValueError('Missing receipt or changed output')
    with read_only(snapshot, expected=old, stale='Missing receipt or changed output'):
        verify(ctx, ctx.output, old, plugin)
        if not ctx.args.static_only:
            subprocess.run([sys.executable, '-B', '-X', 'utf8', '-m', 'unittest', 'discover',
                            '-s', 'builder/tests'], cwd=ctx.root, check=True)


def build_plan(ctx, plugin):
    target = ctx.output
    receipt, state, old, snapshot = _previous(ctx)
    if not old and target.exists() and any(target.iterdir()):
        raise ValueError('Choose an empty folder or a previously managed output')
    inputs = {name: hashes(ctx.root / name) for name in
              ('archive-data', 'builder/game', 'builder/reader')}
    inputs['builder/core'] = {p.name: digest(p) for p in build_sources(ctx.root / 'builder/core', uses_local_server=True)}
    inputs['config'] = digest(ctx.root / 'archive.toml')
    inputs['launcher'] = digest(ctx.root / 'builder/archive.py')
    if hasattr(plugin, 'inputs'):
        inputs['custom'] = plugin.inputs(ctx)

    def reuse():
        hit = current_build(state, inputs, snapshot, force=ctx.args.force_rebuild, output_key='files')
        if hit:
            print('沿用已驗證網站')
        return hit

    def load():
        nonlocal stage, model
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=target.parent, prefix='.archive-stage-')
        stage = Path(stack.enter_context(temp)).resolve()
        model = plugin.load(ctx)

    def check():
        nonlocal files
        google_verification(stage, create=True)
        files = hashes(stage)
        verify(ctx, stage, files, plugin)

    with ExitStack() as stack:
        stage = model = files = None
        yield BuildPlan(
            reuse=reuse, load=load,
            assets=lambda: shutil.copytree(ctx.root / 'builder/reader', stage / 'assets'),
            render=lambda: plugin.render(ctx, model, stage),
            check=check,
            transaction=lambda: _publication(target, stage, old, files),
            record=lambda: write_record(receipt, dict(files=files, inputs=inputs), indent=2),
        )


def build(ctx, plugin):
    """Compatibility for previously generated sites."""
    if ctx.args.test_only:
        return verify_site(ctx, plugin)
    return execute_plans(build_plan(ctx, plugin))
