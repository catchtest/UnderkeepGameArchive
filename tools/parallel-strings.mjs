// A cold archive build optimizes dozens of independent scripts. Each worker
// runs the same pure optimizer as the original build, one script at a time.
import { once } from 'node:events';
import { availableParallelism } from 'node:os';
import { isMainThread, parentPort, Worker } from 'node:worker_threads';
import { poolStrings } from './pool-strings.mjs';

if (!isMainThread) {
  parentPort.on('message', code => parentPort.postMessage(poolStrings(code)));
}

export async function optimize(scripts) {
  const count = Math.min(4, availableParallelism() - 1, scripts.length);
  if (count < 2) return scripts.map(poolStrings);
  const results = [];
  const pending = scripts.entries();
  async function run() {
    const worker = new Worker(new URL(import.meta.url));
    try {
      for (const [index, code] of pending) {
        worker.postMessage(code);
        [results[index]] = await once(worker, 'message');
      }
    } finally {
      await worker.terminate();
    }
  }
  await Promise.all(Array.from({ length: count }, run));
  return results;
}
