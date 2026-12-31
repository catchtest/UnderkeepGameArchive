import assert from 'node:assert/strict';
import { once } from 'node:events';
import { createServer } from 'node:http';
import test from 'node:test';
import { listenPreview } from '../tools/preview.mjs';

const files = new Map([['index.html', Buffer.from('home')], ['ja/index.html', Buffer.from('ja')]]);
const occupied = { code: /^(EADDRINUSE|EACCES)$/ };

test('only the same in-memory preview can reuse a port', async t => {
  const server = await listenPreview(files, 0);
  t.after(() => server.close());
  const { port } = server.address();
  assert.equal(await listenPreview(new Map([...files].reverse()), port), null);

  const changed = new Map(files).set('ja/index.html', Buffer.from('jp'));
  await assert.rejects(listenPreview(changed, port), occupied);
  const other = await import('../tools/preview.mjs?other-checkout');
  await assert.rejects(other.listenPreview(files, port), occupied);
  process.argv.push('--minify');
  try {
    await assert.rejects(listenPreview(files, port), occupied);
  } finally {
    process.argv.pop();
  }
  const page = await fetch(`http://127.0.0.1:${port}/ja/`);
  assert.equal(await page.text(), 'ja');
});

test('another HTTP server with the same home page cannot be reused', async t => {
  const server = createServer((request, response) => response.end(files.get('index.html')));
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => server.close());
  await assert.rejects(listenPreview(files, server.address().port), occupied);
});
