"""Shared static asset processing. The site chooses its codecs and hash policy."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil

from .cache import digest

TEXT_SUFFIXES = {'.html', '.htm', '.css', '.js', '.mjs', '.json', '.webmanifest', '.xml',
                 '.svg', '.txt', '.md', '.py', '.toml', '.yml', '.yaml'}


def compact_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def text_bytes(source: str) -> bytes:
    """Encode generated UTF-8 text once, before hashing and writing the same bytes."""
    return source.replace('\r\n', '\n').replace('\r', '\n').replace('\n', os.linesep).encode('utf8')


def copy_asset(source, target):
    """Copy templates or reader assets before rendering and versioning them."""
    path = Path(source)
    if path.suffix.lower() not in TEXT_SUFFIXES:
        return shutil.copy2(source, target)
    Path(target).write_bytes(text_bytes(path.read_text(encoding='utf8')))
    shutil.copystat(source, target)
    return target


def version(content, *, length=12, normalize_lines=False):
    if normalize_lines:
        content = content.replace(b'\r\n', b'\n')
    return sha256(content).hexdigest()[:length]


def file_versions(root, paths, *, aliases=None, length=12, hasher=digest):
    """Keep caller order because manifests may themselves be versioned assets."""
    versions = {path.relative_to(root).as_posix(): hasher(path)[:length] for path in paths}
    for name, target in (aliases or {}).items():
        versions[name] = hasher(root / target)[:length]
    return versions


def version_url(url, value):
    return f'{url}?v={value}'


def update_versions(markup, versions, *, quoted=False):
    """Replace existing hexadecimal version strings, including inline resource URLs."""
    for name, value in versions.items():
        prefix = ('"' if quoted else '') + name + '?v='
        markup = re.sub(re.escape(prefix) + '[a-f0-9]+', lambda _: prefix + value, markup)
    return markup


def version_attributes(markup, versions, aliases=None):
    """Version matching local src/href attributes. Only aliases can cross a locale root."""
    aliases = aliases or {}

    def rewrite(match):
        src = match[2]
        name = src.removeprefix('../')
        if name not in versions or (src.startswith('../') and name not in aliases):
            return match[0]
        return match[1] + version_url(aliases.get(name, src), versions[name]) + '"'

    return re.sub(r'((?:src|href)=")((?:\.\./)?assets/[^"?]+)(?:\?[^"]*)?"', rewrite, markup)


def asset_tags(prefix, styles, scripts, versions):
    from .render import script, stylesheet

    def url(name):
        return version_url(prefix + name, versions[name])
    return [stylesheet(url(name)) for name in styles] + [script(url(name), defer=True) for name in scripts]


def minify_css(source, *, minifier=None, layer=''):
    # Keep optional dependencies out of projects that use a different CSS pipeline.
    if minifier is None:
        from rcssmin import cssmin as minifier
    if layer:
        before, marker, body = source.partition(layer)
        if marker and body.endswith('}'):
            # Preserve descendant whitespace before :is() inside @layer.
            return minifier(before) + marker + minifier(body[:-1]) + '}'
    return minifier(source)


def version_modules(files, script_root, *, hasher=version):
    """Resolve relative import versions from leaves to entry points, without partial updates."""
    imports = re.compile(r"""((?:from\s*|import\s*\(\s*)['"])(\./[^'"]+\.js)(['"])""")
    resolved, visiting = {}, set()

    def module(name):
        if name in resolved:
            return resolved[name]
        if name in visiting:
            raise ValueError('Cyclic frontend import: ' + name)
        visiting.add(name)

        def replace(match):
            dep = script_root + match[2][2:]
            return match[1] + version_url(match[2], hasher(module(dep))) + match[3]

        resolved[name] = text_bytes(imports.sub(replace, files[name].decode('utf8')))
        visiting.remove(name)
        return resolved[name]

    for name in files:
        if name.endswith('.js'):
            module(name)
    files.update(resolved)


def frame_signature(image):
    """Check every frame duration and alpha plane without retaining decoded frames."""
    frames = []
    for index in range(image.n_frames):
        image.seek(index)
        image.load()
        alpha = image.convert('RGBA').getchannel('A')
        frames.append((image.info.get('duration'), sha256(alpha.tobytes()).digest()))
    return frames
