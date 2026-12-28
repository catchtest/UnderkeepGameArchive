"""Contract with the shared engine. All writable fixtures live in a private tree."""
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.cache import read_record, write_record
from core.cli import Context
from core.workflow import execute_plans
import game


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.base / 'UnderkeepGameArchive'
        self.output = self.repo / 'dist'
        self.output.mkdir(parents=True)
        config = dict(site=dict(base_url='https://example.test/'), plugin=dict(minify=True),
                      locales=dict(available=['en'], default='en'))
        args = SimpleNamespace(output=None, browser=False, minify=None, default_locale=None, force_rebuild=False)
        self.ctx = Context(self.repo / 'UnderkeepGameArchiveBuilder', config, self.output, args)

    def test_only_dist_or_external_output(self):
        for folder in (self.repo, self.repo / 'src', self.repo / 'locales', self.output / 'ja', self.base):
            ctx = Context(self.ctx.root, {}, folder, SimpleNamespace(output=folder))
            with self.subTest(folder=folder), self.assertRaises(ValueError):
                game.destination(ctx)
        external = self.base / 'out'
        self.assertNotEqual(game.destination(self.ctx), game.destination(
            Context(self.ctx.root, {}, external, SimpleNamespace(output=external))))

    def test_binary_output_and_malformed_frames(self):
        self.assertEqual(game.unpack(b'{"entries":[["ja/a.bin",3],["index.html",1]]}' + b'\n\0\n\xffx'),
                         ({'ja/a.bin': b'\0\n\xff', 'index.html': b'x'}, None))
        for rows in ([['../src', 1]], [['/bad', 1]], [['.git/config', 1]], [['a', 0], ['a', 1]],
                     [['b', -1]], [['a', 2]], [['a', 0]]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                game.unpack(json.dumps(dict(entries=rows)).encode() + b'\nx')

    def test_template_reuse_requires_matching_layout_and_options(self):
        files = {'locales/en/site.json': 'a', 'src/index.html': 'b', 'UnderkeepGameArchiveBuilder/builder/tools/build.mjs': 'c'}
        inputs = dict(options={'minify': True}, files=files)
        previous = dict(inputs=inputs)
        for name in ('locales/en/site.json', 'src/index.html'):
            changed = dict(inputs, files={**files, name: 'modified'})
            self.assertEqual(game.reusable_changes(previous, changed), [name])
        for changed in (dict(inputs, options={'minify': False}),
                        dict(inputs, files={**files, 'UnderkeepGameArchiveBuilder/builder/tools/build.mjs': 'modified'}),
                        dict(inputs, files={**files, 'locales/en/new.json': 'added'}),
                        dict(inputs, files={})):
            self.assertIsNone(game.reusable_changes(previous, changed))

    def test_failed_recycle_restores_files_and_receipt(self):
        files = {'index.html': b'old', 'en/guide.bin': b'pack'}
        for name, content in files.items():
            path = self.output / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(content)
        receipt = game.destination(self.ctx)
        old = dict(version=1, inputs={}, outputs={name: sha256(data).hexdigest() for name, data in files.items()})
        write_record(receipt, old)
        with patch.object(game, 'sources', return_value={'files': {'src/new.js': 'new'}}), patch.object(game, 'verify'), \
                patch.object(game.subprocess, 'check_output', return_value=b'{"entries":[["index.html",3]]}\nnew'), \
                patch.object(game, 'recycle', side_effect=ValueError('recycle unavailable')):
            with self.assertRaisesRegex(ValueError, 'recycle unavailable'):
                execute_plans(game.build_plan(self.ctx))
        self.assertEqual(read_record(receipt), old)
        for name, content in files.items():
            self.assertEqual((self.output / name).read_bytes(), content)

    def test_cache_preserves_unrelated_files_without_starting_node(self):
        (self.output / 'index.html').write_bytes(b'ok')
        extra = self.output / 'manual.txt'
        extra.write_bytes(b'keep')
        write_record(game.destination(self.ctx), dict(version=1, inputs={'same': 1},
                     outputs={'index.html': sha256(b'ok').hexdigest()}))
        with patch('builtins.print'), patch.object(game, 'sources', return_value={'same': 1}), \
                patch.object(game.subprocess, 'check_output') as node:
            execute_plans(game.build_plan(self.ctx))
        node.assert_not_called()
        self.assertEqual(extra.read_bytes(), b'keep')

    def test_first_install_rollback(self):
        output = self.base / 'new'
        with self.assertRaisesRegex(OSError, 'receipt failed'):
            with game.initial_site(output, {'index.html': b'index', 'ja/index.html': b'ja'}):
                self.assertEqual((output / 'ja/index.html').read_bytes(), b'ja')
                raise OSError('receipt failed')
        self.assertFalse(output.exists())

    def test_source_or_output_change_blocks_install(self):
        for source_change in (True, False):
            inputs = [{'v': 1}, {'v': 2 if source_change else 1}]
            outputs = [{}, {} if source_change else {'manual.txt': 'abc'}]
            with self.subTest(source_change=source_change), patch.object(game, 'verify'), \
                    patch.object(game, 'sources', side_effect=inputs), \
                    patch.object(game, 'snapshot', side_effect=outputs), \
                    patch.object(game.subprocess, 'check_output', return_value=b'{"entries":[["index.html",3]]}\nnew'), \
                    self.assertRaisesRegex(ValueError, '已變動'):
                execute_plans(game.build_plan(self.ctx))
            self.assertFalse((self.output / 'index.html').exists())
