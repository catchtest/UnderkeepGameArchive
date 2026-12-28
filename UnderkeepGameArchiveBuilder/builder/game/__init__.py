"""Keep the repository's Node renderer and publish its validated, in-memory result."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from core.cache import FileHashes, read_record, scan_tree, write_record
from core.execution import map_jobs
from core.publish import RollbackError, publish_changes, workspace
from core.recycle import recycle
from core.workflow import BuildPlan, current_build, read_only
from .verification import verify, worker_revisions


def configure(parser, config):
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--minify', dest='minify', action='store_true', default=None, help='使用 Pages 壓縮版（預設）')
    mode.add_argument('--plain', dest='minify', action='store_false', help='使用一般版')
    parser.add_argument('--default-locale', choices=config['locales']['available'])
    parser.add_argument('--force-rebuild', action='store_true')
    parser.add_argument('--browser', action='store_true', help='搭配 --test-only 執行 Playwright 瀏覽器檢查')


def destination(ctx):
    # The sources live OUTSIDE the nested Builder. Only dist/ belongs to the
    # publisher. External --output trees are useful for isolated comparisons.
    repo, output = ctx.root.parent, ctx.output
    default = repo / 'dist'
    requested = ctx.root / (ctx.args.output or default)
    if (Path(os.path.abspath(requested)) != output or repo.is_relative_to(output)
            or (output.is_relative_to(repo) and output != default)):
        raise ValueError(f'輸出僅限原有 dist 或專案外的獨立目錄：{output}')
    if (output / '.git').exists():
        raise ValueError(f'不能使用儲存庫根目錄：{output}')
    return ctx.cache / (sha256(os.fsencode(os.path.normcase(str(output)))).hexdigest() + '.json')


def sources(ctx, tracker, node, options):
    repo = ctx.root.parent
    files = {}
    tools = ctx.root.name + '/builder/tools'
    for name in ('src', 'locales', 'images', 'fonts', tools, ctx.root.name + '/builder/game'):
        folder = repo / name
        skip = {'__pycache__'} if name.endswith('/game') else ()
        for rel, path in scan_tree(folder, strict=True, skip=skip)[1].items():
            if name != tools or rel.endswith('.mjs'):
                files[f'{name}/{rel}'] = path
    for name in ('archive.toml', 'builder/archive.py', 'builder/core/VERSION'):
        files[name] = ctx.root / name
    files.update((p.name, p) for p in repo.glob('google*.html'))
    if options['minify']:
        files['package-lock.json'] = repo / 'package-lock.json'
        files['package.json'] = repo / 'package.json'
        for package in ('acorn', 'esbuild', 'fflate'):
            path = repo / 'node_modules' / package / 'package.json'
            if not path.is_file():
                raise ValueError('壓縮版需要套件，請先在 UnderkeepGameArchive 執行 npm ci。')
            files[package] = path
        files['fflate/LICENSE'] = repo / 'node_modules/fflate/LICENSE'
    return dict(options=options, node=[str(node), node.stat().st_mtime_ns, node.stat().st_size],
                files=tracker.inventory(files))


def reusable_changes(previous, inputs):
    """Only catalogue and entry page edits leave the asset graph unchanged."""
    old = previous.get('inputs', {})
    files = inputs['files']
    before = old.get('files', {})
    if before.keys() != files.keys() or dict(old, files=files) != inputs:
        return None
    changes = [name for name in files if files[name] != before[name]]
    if all(name in ('src/index.html', 'src/scripts/site.js') or name.startswith('src/css/')
           or (name.startswith('locales/') and name.endswith('.json'))
           for name in changes):
        return changes


def unpack(data):
    """The Node stream is a JSON directory line and the exact bytes of each file."""
    end = data.find(b'\n')
    if end < 0:
        raise ValueError('Missing Underkeep file list')
    offset = end + 1
    result = {}
    manifest = json.loads(data[:end])
    for name, length in manifest['entries']:
        path = Path(name)
        if (not path.parts or path.anchor or path.as_posix() != name or ':' in name or '\\' in name
                or any(part.startswith('.') for part in path.parts) or name in result
                or type(length) is not int or length < 0):
            raise ValueError(f'Invalid Underkeep file: {name}')
        result[name] = data[offset:offset + length]
        offset += length
    if offset != len(data):
        raise ValueError('Unexpected Underkeep file lengths')
    return result, manifest.get('pages')


def snapshot(output, tracker):
    return tracker.inventory(scan_tree(output, strict=output.exists())[1])


def settings(ctx):
    return dict(locales=ctx.config['locales']['available'], base_url=ctx.config['site']['base_url'])


def verify_site(ctx):
    """Check either original Node build, including a checkout without Python receipts."""
    if ctx.args.browser and ctx.args.static_only:
        raise ValueError('--browser 不得搭配 --static-only')
    receipt = read_record(destination(ctx), version=1)
    output = ctx.output
    tracker = FileHashes(receipt.get('stamps'))
    with read_only(lambda: snapshot(output, tracker)) as files:
        options = verify(files, lambda name: (output / name).read_bytes(), **settings(ctx),
                         minify=ctx.args.minify, default_locale=ctx.args.default_locale)
        previous = receipt.get('outputs', {})
        if previous and receipt['inputs']['options'] == options:
            for name, checksum in previous.items():
                if files.get(name) != checksum:
                    raise ValueError(f'網站與建置紀錄不符：{name}')
        if not ctx.args.static_only:
            tests = ctx.root / 'builder/tests'
            python = [sys.executable, '-B', '-X', 'utf8']
            subprocess.run([*python, '-m', 'unittest', 'discover', '-s', tests], cwd=ctx.root, check=True)
            if ctx.args.browser:
                subprocess.run([*python, tests / 'check_browser.py', '--site', output], cwd=ctx.root, check=True)
    print(f'已核對 {len(files)} 個檔案、語系網址、資源版本及共用快取。', flush=True)


@contextmanager
def initial_site(output, files):
    """A new site has no previous files to back up. Install the whole tree at once."""
    with workspace(output) as work:
        stage = work / 'site'
        for folder in {Path(name).parent for name in files}:
            (stage / folder).mkdir(parents=True, exist_ok=True)

        def write(name):
            with (stage / name).open('xb') as stream:
                stream.write(files[name])

        list(map_jobs(write, files, limit=8))
        stage.rename(output)
        try:
            yield
        except BaseException:
            output.rename(stage)
            raise


@contextmanager
def retire(output, obsolete):
    """Keep superseded packs together for undo and restore them on receipt failure."""
    if not obsolete:
        yield
        return
    with workspace(output) as backup:
        moved = []
        try:
            for name in obsolete:
                path = backup / name
                path.parent.mkdir(parents=True, exist_ok=True)
                (output / name).replace(path)
                moved.append((path, output / name))
            yield
            recycle([backup], root=output.parent)
        except BaseException:
            try:
                for path, original in reversed(moved):
                    path.replace(original)
            except OSError as exc:
                raise RollbackError(f'復原檔案保留在 {backup}') from exc
            raise


def build_plan(ctx):
    if ctx.args.browser:
        raise ValueError('--browser 必須搭配 --test-only')
    receipt = destination(ctx)
    repo, output = ctx.root.parent, ctx.output
    executable = shutil.which('node')
    if not executable:
        raise ValueError('Underkeep 需要 Node.js 22 以上版本。')
    node = Path(executable)
    minify = ctx.config['plugin']['minify'] if ctx.args.minify is None else ctx.args.minify
    locale = ctx.args.default_locale or ctx.config['locales']['default']
    options = dict(minify=minify, default_locale=locale)
    previous = read_record(receipt, version=1)
    tracker = FileHashes(previous.get('stamps'))
    inputs = sources(ctx, tracker, node, options)
    actual = snapshot(output, tracker)
    files, products = {}, {}
    obsolete = set()
    pages = None

    def reuse():
        def managed():
            return {name: actual[name] for name in previous['outputs'] if name in actual}

        hit = current_build(previous, inputs, managed, force=ctx.args.force_rebuild)
        if hit:
            # Windows change stamps become reusable only after a short settling time.
            if previous.get('stamps') != tracker.stamps:
                write_record(receipt, dict(previous, stamps=tracker.stamps))
            print(f"Underkeep 來源與 {len(previous['outputs'])} 個輸出檔案皆未變更，沿用網站。")
        return hit

    def render():
        nonlocal pages
        args = [node, str(ctx.root / 'builder/tools/build.mjs'), '--archive', output, '--default-locale', locale]
        if minify:
            args.append('--minify')
        request = None
        if not ctx.args.force_rebuild and previous.get('outputs') == actual:
            changes = reusable_changes(previous, inputs)
            if changes:
                revisions = worker_revisions(lambda name: (output / name).read_bytes())
                request = json.dumps(dict(revisions=revisions, changes=changes, pages=previous.get('pages'))).encode()
                args.append('--reuse')
                print('沿用已驗證且未受修改影響的素材與語系資料包。')
        data = subprocess.check_output(args, cwd=repo, input=request)
        rendered, pages = unpack(data)
        files.update(rendered)
        if request:
            # The new worker is authoritative even when an obsolete translation
            # pack has disappeared because all languages now share one value.
            kept = worker_revisions(files.__getitem__).keys() - files.keys()
            products.update((name, actual[name]) for name in kept)
        products.update((name, sha256(content).hexdigest()) for name, content in files.items())

    def check():
        def read(name):
            return files[name] if name in files else (output / name).read_bytes()

        verify(products, read, **settings(ctx), **options)
        if sources(ctx, tracker, node, options) != inputs:
            raise ValueError('建置時來源已變動，請重新建置。')
        if snapshot(output, tracker) != actual:
            raise ValueError('建置時輸出已變動，請重新建置。')
        # A pre-existing Node build has no Python receipt. Its worker lists
        # the files owned by the renderer, including mode-specific language packs.
        if actual.keys() - products.keys():
            owned = previous.get('outputs', {})
            if 'shared-cache.js' in actual and actual['shared-cache.js'] != owned.get('shared-cache.js'):
                owned = worker_revisions(lambda name: (output / name).read_bytes())
            for name in actual.keys() - products.keys():
                if name in owned and actual[name].startswith(owned[name]):
                    obsolete.add(name)

    @contextmanager
    def transaction():
        changes = {name: files[name] for name, sha in products.items() if actual.get(name) != sha}
        publication = publish_changes(output, changes) if output.exists() else initial_site(output, changes)
        with publication:
            recorded = False
            try:
                with retire(output, obsolete):
                    yield
                    recorded = True
            except BaseException:
                if recorded:
                    write_record(receipt, previous)
                raise
        print(f'Underkeep 已核對 {len(products)} 個檔案，更新 {len(changes)} 個，回收 {len(obsolete)} 個。')

    def record():
        # The transaction installs the very buffers checked above. The next
        # reuse or --test-only independently hashes the published files.
        write_record(receipt, dict(version=1, inputs=inputs, outputs=products, pages=pages,
                                   stamps=tracker.stamps))

    return BuildPlan(name='underkeep', reuse=reuse, render=render, check=check,
                     transaction=transaction, record=record)
