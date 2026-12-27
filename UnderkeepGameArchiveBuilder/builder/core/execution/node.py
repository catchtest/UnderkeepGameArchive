"""Use one lazy Node process for a series of JSON requests."""
from atexit import register
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryFile
from threading import Lock


class NodeWorker:
    def __init__(self, script):
        self.script = Path(script)
        self.process = None
        self.errors = None
        self.lock = Lock()
        register(self.close)

    def close(self):
        process, self.process = self.process, None
        try:
            if process is not None:
                try:
                    process.stdin.close()
                    process.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    process.kill()
                    process.wait()
                finally:
                    process.stdout.close()
        finally:
            if self.errors is not None:
                self.errors.close()
                self.errors = None

    def _start(self):
        self.errors = TemporaryFile()
        try:
            self.process = subprocess.Popen(
                ['node', str(self.script), '--server'], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=self.errors, encoding='utf8',
            )
        except OSError as error:
            self.close()
            raise ValueError(f'Could not start Node for {self.script.name}: {error}') from error

    def request(self, payload, *, retry_on_exit=False):
        line = json.dumps(payload, ensure_ascii=False) + '\n'
        with self.lock:
            for attempt in range(2 if retry_on_exit else 1):
                if self.process is None or self.process.poll() is not None:
                    self.close()
                    self._start()
                try:
                    self.process.stdin.write(line)
                    self.process.stdin.flush()
                    response = self.process.stdout.readline()
                except OSError:
                    response = ''
                if response:
                    result = json.loads(response)
                    if 'error' in result:
                        raise ValueError(result['error'])
                    return result
                self.errors.seek(0)
                message = self.errors.read().decode('utf8', errors='replace').strip()
                self.close()
                if retry_on_exit and attempt == 0 and not message:
                    continue
                raise ValueError(message or f'Node worker exited while running {self.script.name}')
