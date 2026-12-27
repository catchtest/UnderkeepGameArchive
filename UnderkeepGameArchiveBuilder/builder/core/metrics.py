"""Opt-in diagnostics for the launcher and its Python renderer processes."""
import atexit
from collections import Counter, defaultdict
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Lock
from time import perf_counter
from urllib.parse import unquote


_CHANNEL = 'ARCHIVE_METRICS_DIR'
_EXPLAIN = 'ARCHIVE_EXPLAIN'
_enabled = _CHANNEL in os.environ
_lock = Lock()
_seconds = Counter()
_counts = Counter()


def explaining():
    return os.environ.get(_EXPLAIN) == '1'


@contextmanager
def explanation(enabled):
    """Forward diagnostics to script engines without changing their CLI or build keys."""
    if not enabled:
        yield
        return
    previous = os.environ.get(_EXPLAIN)
    os.environ[_EXPLAIN] = '1'
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(_EXPLAIN, None)
        else:
            os.environ[_EXPLAIN] = previous


def explain_changes(label, before, after, *, limit=10):
    """Print changed keys, never values (which may be large or sensitive)."""
    if not explaining() or before == after:
        return
    if before is None:
        print(f'[{label}] 沒有可比對的舊紀錄。', flush=True)
        return

    def changes(old, new, prefix):
        if isinstance(old, dict) and isinstance(new, dict):
            for name in sorted(old.keys() | new.keys(), key=str):
                path = f'{prefix}/{name}' if prefix else str(name)
                if name not in old:
                    yield '+ ' + path
                elif name not in new:
                    yield '- ' + path
                elif old[name] != new[name]:
                    yield from changes(old[name], new[name], path)
        else:
            yield '~ ' + (prefix or '簽章')

    for index, change in enumerate(changes(before, after, '')):
        if index >= limit:
            print(f'[{label}] 僅列出前 {limit} 項。', flush=True)
            break
        print(f'[{label}] {change}', flush=True)


def cache_result(name, hit):
    if _enabled:
        with _lock:
            _counts[name, bool(hit)] += 1


@contextmanager
def phase(name):
    """Inclusive elapsed time, summed across invocations of this stage."""
    if not _enabled:
        yield
        return
    start = perf_counter()
    try:
        yield
    finally:
        with _lock:
            _seconds[name] += perf_counter() - start


def _send(folder):
    if _seconds or _counts:
        data = [dict(_seconds), [[name, hit, n] for (name, hit), n in _counts.items()]]
        (folder / f'{os.getpid()}.json').write_text(json.dumps(data), encoding='utf8')


if _enabled:
    # The launcher waits for each renderer and collects its counters on success.
    atexit.register(_send, Path(os.environ[_CHANNEL]))


def _collect(folder):
    for path in folder.glob('*.json'):
        seconds, counts = json.loads(path.read_text('utf8'))
        _seconds.update(seconds)
        for name, hit, n in counts:
            _counts[name, hit] += n
    caches = {}
    for name in sorted({key[0] for key in _counts}):
        hits = _counts[name, True]
        total = hits + _counts[name, False]
        caches[name] = dict(hits=hits, lookups=total, hit_rate=round(hits / total, 4))
    return dict(seconds={k: round(v, 4) for k, v in sorted(_seconds.items())}, caches=caches)


def _inventory(root):
    from .cache import scan_tree
    files = scan_tree(root, lambda n: n.casefold() == '.git', strict=root.exists())[1]
    return {name: p.stat().st_size for name, p in files.items()}


_MEDIA = {'.webp', '.png', '.jpg', '.jpeg', '.gif', '.svg', '.webm', '.mp4', '.m4a', '.ogg',
          '.mp3', '.woff', '.woff2', '.js', '.css', '.json'}
_NAME = re.compile(r'[\w.@+-]+')


def _duplicates(root, sizes):
    from .cache import hash_inventory
    by_size = Counter(sizes.values())
    checksums = hash_inventory({name: root / name for name, size in sizes.items()
                                if size and by_size[size] > 1})
    groups = defaultdict(list)
    for name, checksum in checksums.items():
        groups[checksum].append(name)
    copies = [dict(files=sorted(names), extra_bytes=sizes[names[0]] * (len(names) - 1))
              for names in groups.values() if len(names) > 1]
    return sorted(copies, key=lambda item: (-item['extra_bytes'], item['files']))


def _asset_usage(root, sizes):
    """Track only unmatched names. Data packs may add extensions at runtime."""
    candidates, documents = {}, []
    extensions = Counter()
    for name, size in sizes.items():
        path = root / name
        suffix = path.suffix.lower()
        extensions[suffix or '(none)'] += size
        if suffix in _MEDIA:
            candidates[name] = path.name.casefold(), path.stem.casefold()
        if suffix in {'.html', '.css', '.js', '.json', '.mjs', '.svg', '.xml'}:
            documents.append(path)
    unseen = {token for pair in candidates.values() for token in pair}
    for path in documents:
        if not unseen:
            break
        text = unquote(path.read_text('utf8', errors='replace')).casefold()
        unseen.difference_update(_NAME.findall(text))
    stem_only = sum(key in unseen and stem not in unseen for key, stem in candidates.values())
    missing = sorted(n for n, (key, stem) in candidates.items() if key in unseen and stem in unseen)
    return dict(sorted(extensions.items())), stem_only, missing


def audit(root, before):
    """Find identical files and assets without a literal filename reference. Never prune."""
    sizes = _inventory(root)
    copies = _duplicates(root, sizes)
    extensions, stem_only, missing = _asset_usage(root, sizes)
    total = sum(sizes.values())
    return dict(files=len(sizes), bytes=total, delta_bytes=total - sum(before.values()),
                added=sorted(sizes.keys() - before.keys()), removed=sorted(before.keys() - sizes.keys()),
                bytes_by_extension=extensions,
                duplicate_bytes=sum(c['extra_bytes'] for c in copies), duplicates=copies,
                stem_only=stem_only, no_literal_reference=missing)


@contextmanager
def report(ctx):
    """Collect only when requested. Keep all diagnostics outside the published tree."""
    global _enabled
    if not ctx.args.report:
        yield
        return
    from .cache import write_record
    before = _inventory(ctx.output)
    previous = os.environ.get(_CHANNEL)
    _seconds.clear()
    _counts.clear()
    with TemporaryDirectory(dir=ctx.cache) as tmp:
        os.environ[_CHANNEL] = tmp
        _enabled = True
        try:
            yield
        finally:
            if previous is None:
                del os.environ[_CHANNEL]
            else:
                os.environ[_CHANNEL] = previous
            _enabled = previous is not None
        metrics = _collect(Path(tmp))
    result = audit(ctx.output, before)
    mode = 'test' if ctx.args.test_only else 'build'
    path = ctx.cache / f'{mode}-report.json'
    write_record(path, dict(output=str(ctx.output), mode=mode, **metrics, **result), indent=2)
    print(f'輸出 {result["bytes"] / 2**20:.2f} MiB（{result["delta_bytes"]:+} bytes），'
          f'重複 {result["duplicate_bytes"]} bytes。報告 {path}', flush=True)
