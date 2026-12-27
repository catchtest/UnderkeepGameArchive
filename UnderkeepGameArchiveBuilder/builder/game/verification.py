"""Validate the generated catalogue in memory or at its existing public paths."""
import json
import posixpath
import re


def _manifest(script, name):
    # These are JSON literals in both the original and esbuild-generated JS.
    match = re.search(r'\b' + name + r'\s*=\s*(?=\{)', script)
    if not match:
        raise ValueError(f'Missing Underkeep manifest: {name}')
    return json.JSONDecoder().raw_decode(script, match.end())[0]


def worker_revisions(read):
    revisions = _manifest(read('shared-cache.js').decode('utf8'), 'revisions')
    if not revisions or any(not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{16}', value)
                            or '\\' in name or ':' in name
                            or any(not part or part.startswith('.') for part in name.split('/'))
                            for name, value in revisions.items()):
        raise ValueError('Invalid shared-cache.js revisions')
    return revisions


def site_config(text):
    settings = re.search(r'<script id="underkeep-site-config"[^>]*>(.*?)</script>', text, re.S)
    return json.loads(settings[1]) if settings else None


def verify(files, read, *, locales, base_url, minify=None, default_locale=None):
    """Use existing SHA-256 digests, avoiding another read of every image and pack."""
    if 'shared-cache.js' not in files or 'google2bb38367b58a7b42.html' not in files:
        raise ValueError('Missing cache worker or Google verification file')
    assets = worker_revisions(read)
    for name, revision in assets.items():
        if files.get(name, '')[:16] != revision:
            raise ValueError(f'Missing or changed Underkeep asset: {name}')

    base = base_url.rstrip('/') + '/'
    alternates = {code: base + code + '/' for code in locales}
    alternates['x-default'] = base
    shared = None
    for directory in ('', *locales):
        page = posixpath.join(directory, 'index.html')
        if page not in files:
            raise ValueError(f'Missing Underkeep page: {page}')
        text = read(page).decode('utf8')
        links = dict(re.findall(r'<link rel="alternate" hreflang="([^"]+)" href="([^"]+)"', text))
        if links != alternates:
            raise ValueError(f'Wrong locale URLs in {page}')
        options = re.findall(r'<option lang="([^"]+)" value="([^"]+)"( selected)?>', text)
        selected = [code for code, _, active in options if active]
        code = directory or default_locale or (selected[0] if selected else locales[0])
        if not directory:
            default_locale = code
        expected = {lang: posixpath.relpath(lang, directory or '.') + '/' for lang in locales}
        if code not in locales or (len(locales) > 1 and
                (selected != [code] or {lang: url for lang, url, _ in options} != expected)):
            raise ValueError(f'Wrong language selector in {page}')

        settings = site_config(text)
        if minify is None:
            minify = bool(settings)
        script = 'scripts/site.js' if minify else code + '/scripts/site.js'
        if bool(settings) != minify or script not in assets:
            raise ValueError(f'Wrong build mode in {page}')
        expected_script = posixpath.relpath(script, directory or '.') + '?v=' + assets[script]
        if f'<script defer src="{expected_script}">' not in text:
            raise ValueError(f'Wrong script link in {page}')
        for path, revision in re.findall(r'(?:src|href)="([^"?]+)\?v=([^"]*)"', text):
            target = posixpath.normpath(posixpath.join(directory, path))
            if assets.get(target) != revision:
                raise ValueError(f'Broken asset URL in {page}: {path}')

        # Release pages reference one script and an ordered list of translation
        # packs. Plain pages embed the locale config in each language's script.
        if shared is None or not minify:
            js = read(script).decode('utf8')
            shared = _manifest(js, 'sharedScriptRevisions')
            if not shared or any(name not in assets or assets[name] != rev for name, rev in shared.items()):
                raise ValueError(f'Wrong shared script revisions in {script}')
        config = settings if settings else _manifest(js, 'underkeepSiteConfig')
        if not isinstance(config, dict) or config.get('locale') != code:
            raise ValueError(f'Wrong locale in {page}')
        localized = config.get('revisions')
        if not isinstance(localized, dict) or not localized or any(
                not rev or assets.get(code + '/' + name) != rev for name, rev in localized.items()):
            raise ValueError(f'Wrong locale assets in {page}')
        if minify:
            packs = [assets.get(code + '/' + name.removesuffix('.js') + '.bin') for name in shared]
            if config.get('packs') != packs:
                raise ValueError(f'Wrong translation packs in {page}')
    return dict(minify=minify, default_locale=default_locale)
