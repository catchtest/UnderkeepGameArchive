"""Compile frontend assets using global esbuild or the standalone browser bundler."""
from contextlib import ExitStack
from functools import cache
from hashlib import sha256, sha512
from io import BytesIO
import base64
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tarfile
import tempfile
from threading import Lock
from time import monotonic, sleep
from urllib.request import urlopen

from ..cache import digest, write_if_changed
from ..cli import lock
from .node import NodeWorker


ESBUILD_VERSION = '0.28.2'
ESBUILD_SOURCES = ('esbuild.py', 'esbuild.cjs', 'node.py')
STANDALONE_SOURCES = ('esbuild.py', 'esbuild-tools.json')
SCRIPT = Path(__file__).with_name('esbuild.cjs')
_bootstrap_lock = Lock()


@cache
def compiler_recipe():
    """Identify the compiler and worker used by cached transforms and bundles."""
    sources = (SCRIPT.with_name(name).read_bytes().replace(b'\r\n', b'\n') for name in ESBUILD_SOURCES)
    return sha256(b'\0'.join(sources)).digest()


def _npm(executable, *args):
    try:
        result = subprocess.run([executable, *args], check=True, capture_output=True,
                                encoding='utf8', errors='replace', timeout=180)
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or str(error)).strip()
        raise ValueError(f"npm {' '.join(args)} failed: {detail}") from error
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"npm {' '.join(args)} timed out") from error
    return result.stdout.strip()


@cache
def _global_esbuild():
    npm = shutil.which('npm')
    if not npm or not shutil.which('node'):
        raise ValueError('Compiling CSS and JavaScript requires Node.js and npm on PATH')
    root = Path(_npm(npm, 'root', '--global'))
    if not root.is_absolute():
        raise ValueError(f'npm did not report an absolute global package directory: {root}')
    package = root.resolve() / 'esbuild'
    manifest = package / 'package.json'
    key = sha256(os.fsencode(os.path.normcase(str(package)))).hexdigest()
    lock_path = Path(tempfile.gettempdir()) / f'archive-esbuild-{key}.lock'
    deadline = monotonic() + 185
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(lock(lock_path))
                break
            except ValueError:
                if monotonic() >= deadline:
                    raise
                sleep(0.1)
        if not manifest.is_file():
            print(f"Installing esbuild@{ESBUILD_VERSION} in npm's global directory", flush=True)
            _npm(npm, 'install', '--global', '--no-audit', '--no-fund', f'esbuild@{ESBUILD_VERSION}')
            if not manifest.is_file():
                raise ValueError(f'npm did not install esbuild at {package}')
    return str(package)


def global_esbuild():
    """Reuse the active npm installation, installing esbuild only when absent."""
    with _bootstrap_lock:
        return _global_esbuild()


class Esbuild:
    """A compiler session whose Node worker starts on the first request."""

    def __init__(self):
        self.worker = NodeWorker(SCRIPT)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.worker.close()

    def _compile(self, **request):
        return self.worker.request({'packagePath': global_esbuild(), **request},
                                   retry_on_exit=True)['code']

    def transform(self, source, kind, filename=None, *, format=None, global_name=None, resolve_dir=None, trim=True):
        return self._compile(kind=kind, code=source, filename=filename, format=format,
                             globalName=global_name, resolveDir=str(resolve_dir) if resolve_dir else None,
                             trim=trim)

    def bundle_entry(self, entry, *, trim=True):
        return self._compile(kind='js', entry=str(entry), format='esm', trim=trim)


_compiler = Esbuild()
compile_text = _compiler.transform
bundle_entry = _compiler.bundle_entry


def compile_module(source, format, *, global_name=None, resolve_dir=None):
    return compile_text(source, 'js', format=format, global_name=global_name, resolve_dir=resolve_dir)


def _standalone_binary(cache_dir):
    manifest = json.loads(SCRIPT.with_name('esbuild-tools.json').read_text('utf8'))
    system = {'Windows': 'win32', 'Linux': 'linux', 'Darwin': 'darwin'}.get(platform.system())
    arch = {
        'amd64': 'x64', 'x86_64': 'x64', 'aarch64': 'arm64', 'arm64': 'arm64',
        'x86': 'ia32', 'i386': 'ia32',
    }.get(platform.machine().lower())
    target = f'{system}-{arch}'
    integrity = manifest.get(target)
    if not integrity:
        raise ValueError('此平台尚未設定 JS 打包工具：' + target)
    folder = cache_dir / 'tools/esbuild' / ESBUILD_VERSION / target
    binary = folder / ('esbuild.exe' if system == 'win32' else 'esbuild')
    checksum = folder / 'binary.sha256'
    if binary.is_file() and checksum.is_file() and digest(binary) == checksum.read_text('ascii'):
        return binary

    print('準備獨立 JS 打包工具（首次下載，後續沿用快取）。', flush=True)
    url = f'https://registry.npmjs.org/@esbuild/{target}/-/{target}-{ESBUILD_VERSION}.tgz'
    with urlopen(url, timeout=60) as response:
        raw = response.read()
    if 'sha512-' + base64.b64encode(sha512(raw).digest()).decode('ascii') != integrity:
        raise ValueError('JS 工具下載校驗失敗')
    member_name = 'package/esbuild.exe' if system == 'win32' else 'package/bin/esbuild'
    with tarfile.open(fileobj=BytesIO(raw), mode='r:gz') as archive:
        member = archive.getmember(member_name)
        if not member.isfile():
            raise ValueError('下載內容缺少 JS 工具')
        with archive.extractfile(member) as stream:
            payload = stream.read()
    write_if_changed(binary, payload)
    binary.chmod(0o755)
    version = subprocess.run([str(binary), '--version'], capture_output=True, encoding='utf8', check=True).stdout.strip()
    if version != ESBUILD_VERSION:
        raise ValueError('JS 工具版本不符')
    write_if_changed(checksum, sha256(payload).hexdigest().encode('ascii'))
    return binary


def bundle_files(sources, entries, *, cache_dir, external=(), target):
    """Build multiple browser ESM entry points with the standalone compiler."""
    cache_dir = Path(cache_dir).resolve()
    binary = _standalone_binary(cache_dir)
    with tempfile.TemporaryDirectory(prefix='esbuild-sources-', dir=cache_dir) as temporary:
        root = Path(temporary)
        for name, source in sources.items():
            (root / name).write_text(source, encoding='utf8', newline='\n')
        command = [
            str(binary), *entries, '--bundle', '--format=esm', '--platform=browser',
            f'--target={target}', '--minify', '--charset=utf8', '--legal-comments=none',
            '--log-level=error', '--outdir=out', *(f'--external:{name}' for name in external),
        ]
        result = subprocess.run(command, cwd=root, encoding='utf8', capture_output=True)
        if result.returncode:
            raise ValueError('前端打包失敗：\n' + result.stderr)
        return {name: (root / 'out' / name).read_text('utf8') for name in entries}
