import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { once } from 'node:events';
import { createServer } from 'node:http';
import { extname } from 'node:path';

const host = '127.0.0.1';
const previewHeader = 'X-Underkeep-Source-Preview';
const contentTypes = {
  '.css': 'text/css; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.ico': 'image/x-icon',
  '.js': 'text/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.txt': 'text/plain; charset=utf-8',
  '.webp': 'image/webp',
  '.woff2': 'font/woff2'
};

function previewId(files) {
  // Distinguish checkouts and renderer modes even when their generated pages match.
  const renderer = [import.meta.url, process.argv[1], process.argv.includes('--minify')];
  const hash = createHash('sha256').update(JSON.stringify(renderer));
  for (const path of [...files.keys()].sort()) {
    const bytes = files.get(path);
    hash.update(JSON.stringify([path, bytes.length])).update(bytes);
  }
  return hash.digest('hex');
}

export async function listenPreview(files, port) {
  const origin = `http://${host}:${port}`;
  const id = previewId(files);
  const server = createServer((request, response) => {
    if (request.method !== 'GET' && request.method !== 'HEAD') {
      response.writeHead(405, { Allow: 'GET, HEAD' }).end();
      return;
    }

    let url, path;
    try {
      url = new URL(request.url, origin);
      path = decodeURIComponent(url.pathname).slice(1);
    } catch {
      response.writeHead(400).end();
      return;
    }

    if (url.pathname.endsWith('/')) path += 'index.html';
    const content = files.get(path);
    if (!content) {
      if (files.has(path + '/index.html')) {
        response.writeHead(308, { Location: url.pathname + '/' + url.search }).end();
      } else {
        response.writeHead(404).end();
      }
      return;
    }

    if (request.method === 'HEAD' && url.pathname === '/') response.setHeader(previewHeader, id);
    response.writeHead(200, {
      'Cache-Control': 'no-store',
      'Content-Length': content.length,
      'Content-Type': contentTypes[extname(path)] ?? 'application/octet-stream'
    }).end(request.method === 'GET' ? content : undefined);
  });
  try {
    server.listen(port, host);
    await once(server, 'listening');
    return server;
  } catch (error) {
    if (!['EADDRINUSE', 'EACCES'].includes(error.code)) throw error;
    const response = await fetch(origin, {
      method: 'HEAD', redirect: 'error', signal: AbortSignal.timeout(1500)
    }).catch(() => null);
    if (response?.status === 200 && response.headers.get(previewHeader) === id) return null;
    throw error;
  }
}

export async function servePreview(files, openBrowser) {
  const port = 8004;
  const address = `http://${host}:${port}/`;
  try {
    const server = await listenPreview(files, port);
    console.log(server ? `Local preview: ${address}\nPress Ctrl+C to stop.` : `Reusing local preview: ${address}`);
  } catch (error) {
    const reason = error.code === 'EADDRINUSE'
      ? `Port ${port} is in use. Stop the previous preview before switching sites or versions.`
      : error.message;
    console.error(`Could not start local preview at ${address} ${reason}`);
    process.exitCode = 1;
    return;
  }
  if (openBrowser && process.platform === 'win32') {
    execFile('cmd.exe', ['/d', '/c', 'start', '', address], { windowsHide: true }, error => {
      if (error) console.error(`Could not open the browser. Open ${address} manually.`);
    });
  }
}
