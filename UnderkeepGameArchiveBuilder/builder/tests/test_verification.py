"""Exercise the release and plain manifests without building or touching dist/."""
from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from game.verification import verify, worker_revisions


def checksum(content):
    return sha256(content).hexdigest()


def sample(minified):
    files = {'scripts/map.js': b'map', 'en/views/map.html': b'view'}
    config = dict(locale='en', revisions={'views/map.html': checksum(b'view')[:16]})
    name = 'scripts/site.js' if minified else 'en/scripts/site.js'
    script = 'const sharedScriptRevisions = ' + json.dumps({'scripts/map.js': checksum(b'map')[:16]})
    page = ('<link rel="alternate" hreflang="en" href="https://archive/site/en/">'
            '<link rel="alternate" hreflang="x-default" href="https://archive/site/">')
    if minified:
        files['en/scripts/map.bin'] = b'pack'
        config['packs'] = [checksum(b'pack')[:16]]
        page += '<script id="underkeep-site-config">' + json.dumps(config) + '</script>'
    else:
        script += ';const underkeepSiteConfig = ' + json.dumps(config)
    files[name] = script.encode()
    revisions = {path: checksum(content)[:16] for path, content in files.items()}
    files['shared-cache.js'] = ('const revisions=' + json.dumps(revisions)).encode()
    files['google2bb38367b58a7b42.html'] = b'verification'
    for path, src in [('index.html', name), ('en/index.html', '../scripts/site.js' if minified else 'scripts/site.js')]:
        files[path] = (page + f'<script defer src="{src}?v={revisions[name]}"></script>').encode()
    return files


class VerificationTests(unittest.TestCase):
    def check(self, files, **kwargs):
        verify({key: checksum(value) for key, value in files.items()}, files.__getitem__,
               locales=['en'], base_url='https://archive/site/', **kwargs)

    def test_auto_detect_and_reject_wrong_mode(self):
        for mode in (True, False):
            with self.subTest(minify=mode):
                files = sample(mode)
                self.check(files)
                with self.assertRaisesRegex(ValueError, 'build mode'):
                    self.check(files, minify=not mode)

    def test_broken_paths_assets_and_pack_order(self):
        for path, old, new, error in [
            ('index.html', b'/site/en/', b'/en/', 'locale URLs'),
            ('en/index.html', b'../scripts/', b'../../scripts/', 'script link'),
            ('en/scripts/map.bin', b'pack', b'damaged', 'changed Underkeep asset'),
            ('index.html', b'"packs": [', b'"packs": [null,', 'translation packs'),
        ]:
            with self.subTest(path=path, error=error):
                files = sample(True)
                files[path] = files[path].replace(old, new)
                with self.assertRaisesRegex(ValueError, error):
                    self.check(files)

    def test_worker_cannot_claim_paths_outside_site(self):
        for name in ('../src/a', 'a/../../src', '/absolute', 'C:/root', 'a\\b', '.git/index'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                worker_revisions(lambda _: ('const revisions = ' + json.dumps({name: '0' * 16})).encode())
