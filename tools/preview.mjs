import { execFile } from 'node:child_process';
import { createServer } from 'node:http';
import { extname } from 'node:path';

const host = '127.0.0.1';
const port = 8004;
const origin = `http://${host}:${port}`;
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

export function servePreview(files, openBrowser) {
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

    response.writeHead(200, {
      'Cache-Control': 'no-store',
      'Content-Length': content.length,
      'Content-Type': contentTypes[extname(path)] ?? 'application/octet-stream'
    }).end(request.method === 'GET' ? content : undefined);
  });
  server.on('error', error => {
    console.error(`Could not start local preview at ${origin}/. ${error.message}`);
    process.exitCode = 1;
  });
  server.listen(port, host, () => {
    const address = origin + '/';
    console.log(`Local preview: ${address}\nPress Ctrl+C to stop.`);
    if (openBrowser && process.platform === 'win32') {
      execFile('cmd.exe', ['/d', '/c', 'start', '', address], { windowsHide: true }, error => {
        if (error) console.error(`Could not open the browser. Open ${address} manually.`);
      });
    }
  });
}
