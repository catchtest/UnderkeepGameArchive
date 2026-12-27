"""Shared build decisions, validation boundaries and ordered test groups."""
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Callable
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import os
import subprocess
import sys
import time

from .cache import FileHashes, read_record, tree_signature, write_record
from .metrics import cache_result, explain_changes, explaining, phase


@dataclass(frozen=True, kw_only=True, slots=True)
class BuildPlan:
    """One independently cached part of a site. Hooks share site-owned state.

    A true reuse/incremental result means that branch has completed successfully,
    including any checks and receipts it needs. A miss falls through to the next
    branch. Only a successful branch reaches finish.
    """
    name: str = ''
    reuse: Callable[[], bool] | None = None
    incremental: Callable[[], bool] | None = None
    extract: Callable | None = None
    load: Callable | None = None
    assets: Callable | None = None
    render: Callable | None = None
    check: Callable | None = None
    transaction: Callable[[], AbstractContextManager] | None = None
    publish: Callable | None = None
    record: Callable | None = None
    finish: Callable | None = None

    def _call(self, step):
        hook = getattr(self, step)
        if hook is not None:
            label = f'{self.name}.{step}' if self.name else step
            with phase('plan.' + label):
                if step in ('check', 'publish'):
                    with phase(step + '_stage'):
                        return hook()
                return hook()

    def execute(self):
        if not self._call('reuse') and not self._call('incremental'):
            self._call('extract')
            self._call('load')
            self._call('assets')
            self._call('render')
            self._call('check')
            # Receipt failures must unwind the same transaction as publication.
            with self.transaction() if self.transaction else nullcontext():
                self._call('publish')
                self._call('record')
        return self._call('finish')


def execute_plans(plans):
    """Request the next plan only after its prerequisites have succeeded."""
    if isinstance(plans, BuildPlan):
        return plans.execute()
    iterator = iter(plans)
    try:
        for plan in iterator:
            if not isinstance(plan, BuildPlan):
                raise TypeError('build_plan must return or yield BuildPlan instances')
            plan.execute()
    finally:
        # Close a suspended generator promptly: it may hold a stage or a lock.
        if hasattr(iterator, 'close'):
            iterator.close()


def check_mode(args, *special_modes):
    """Reject mixed modes before any dependency setup, extraction or output write."""
    modes = ('test_only', 'frontend_only', 'force_extract', *special_modes)
    if sum(bool(getattr(args, name, False)) for name in modes) > 1:
        raise ValueError('請只指定一種建置或驗證模式')
    if getattr(args, 'static_only', False) and not args.test_only:
        raise ValueError('--static-only 必須搭配 --test-only')
    if args.test_only and any(getattr(args, name, False) for name in
                              ('force_rebuild', 'recompress_images', 'clear_extracted')):
        raise ValueError('--test-only 不得搭配重建、解包或重新壓縮')


def current_build(previous, inputs, outputs, *, force=False, input_key='inputs', output_key='outputs'):
    """Inspect the published files lazily, only if the input fingerprint matches."""
    old_inputs, old_outputs = previous.get(input_key), previous.get(output_key)
    reused = False
    if force or inputs is None:
        if explaining():
            print('[建置] ' + ('已指定重建。' if force else '沒有可用的來源簽章。'), flush=True)
    elif old_inputs != inputs:
        explain_changes('建置來源', old_inputs, inputs)
    elif not old_outputs:
        if explaining():
            print('[建置] 缺少輸出紀錄。', flush=True)
    else:
        current = outputs()
        reused = old_outputs == current
        if not reused:
            explain_changes('網站輸出', old_outputs, current)
    cache_result('build', reused)
    return reused


def check_destination(output, protected_root, *, default, marker):
    if output.is_relative_to(protected_root) or protected_root.is_relative_to(output):
        raise ValueError(f'輸出不得覆蓋遊戲或建置專案：{output}')
    if output != default and output.exists() and any(output.iterdir()):
        index = output / 'index.html'
        if not index.is_file() or marker not in index.read_text('utf8'):
            raise ValueError(f'請使用空目錄或現有{marker}資料站：{output}')


def publish_checked(stage, output, *, verify, publish, guard=None):
    """Do not call the publisher until validation and source consistency checks pass."""
    with phase('check_stage'):
        result = verify(stage)
    if guard is not None:
        guard()
    with phase('publish_stage'):
        publish(stage, output)
    return result


@contextmanager
def read_only(snapshot, *, expected=None, stale='網站輸出已變動，測試不會自動建置。'):
    """Check the recorded baseline before testing and the same inventory on success."""
    before = snapshot()
    if expected is not None and before != expected:
        raise ValueError(stale)
    yield before
    if snapshot() != before:
        raise ValueError('測試期間網站輸出發生變動。')


def verify_recorded(output, receipt, *, snapshot, signature, validate, static_only=False, observed=None):
    """Cache full and static checks independently. A test never invokes a build."""
    output = output.resolve()
    state = read_record(receipt)
    if not state or not output.is_dir():
        raise ValueError('缺少建置記錄或網站輸出，請先建置。測試不會自動建置。')
    stale = '網站輸出與建置記錄不符，請先建置。測試不會自動建置。'
    if state.get('output') != str(output) or not state.get('outputs'):
        raise ValueError(stale)
    before = snapshot(output) if observed is None else observed
    if before != state['outputs']:
        raise ValueError(stale)
    key = signature(output, static_only=static_only)
    label = '靜態檢查' if static_only else '完整測試'
    reuse = (state.get('static_inputs') == key if static_only else
             state.get('tested') and state.get('test_inputs') == key)
    cache_result('validation', reuse)
    if reuse:
        print(f'這份網站輸出已通過{label}，略過重複檢查。', flush=True)
        return
    static_key = key if static_only else signature(output, static_only=True)
    print(f'檢查現有網站：{output}', flush=True)
    validate(output, full_tests=not static_only)
    if snapshot(output) != before:
        raise ValueError('測試期間網站輸出發生變動。')
    state['static_inputs'] = static_key
    if not static_only:
        state.update(tested=True, test_inputs=key)
    write_record(receipt, state)
    print(f'{label}完成。', flush=True)


def verify_tree(output, receipt, *, dependencies, validate, preserve, expected=None):
    """Reuse a successful check for the same files and dependencies of this test mode."""
    state = read_record(receipt, version=1)
    tracker = FileHashes(state.get('stamps'))

    def snapshot():
        return tree_signature(output, preserve, tracker=tracker, strict=True)

    before = snapshot()
    if expected is not None and before != expected:
        raise ValueError('網站輸出與建置記錄不符，請先建置。測試不會自動建置。')
    inputs = dependencies()
    key = sha256(json.dumps([str(output), before, inputs, sys.flags.optimize], sort_keys=True).encode('utf8')).hexdigest()
    reuse = state.get('key') == key and isinstance(state.get('result'), dict)
    cache_result('validation', reuse)
    if reuse:
        if tracker.stamps != state.get('stamps'):
            write_record(receipt, dict(state, stamps=tracker.stamps))
        return state['result'], True
    result = validate(before)
    if snapshot() != before or dependencies() != inputs:
        raise ValueError('測試期間網站輸出或來源發生變動。')
    write_record(receipt, dict(version=1, key=key, result=result, stamps=tracker.stamps))
    return result, False


def run_checks(groups, run, *, workers=1):
    """Groups are independent. Checks in a group run in dependency order."""
    def chain(checks):
        timings = []
        for check in checks:
            name = Path(check).stem if isinstance(check, (str, Path)) else check.__module__
            start = time.perf_counter()
            run(check)
            seconds = round(time.perf_counter() - start, 2)
            print(f'測試完成：{name}（{seconds} 秒）', flush=True)
            timings.append(dict(name=name, seconds=seconds))
        return timings

    if workers == 1:
        return [row for checks in groups for row in chain(checks)]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return [row for batch in pool.map(chain, groups) for row in batch]


def run_logged(command, *, cwd, log, env=None, timeout=300):
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open('w', encoding='utf8') as stream:
        process = subprocess.Popen(command, env=env, cwd=cwd, stdout=stream, stderr=subprocess.STDOUT)
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            if os.name == 'nt':
                subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                               stdout=stream, stderr=subprocess.STDOUT)
            if process.poll() is None:
                process.kill()
            process.wait()
            print(log.read_text(encoding='utf8', errors='replace'), flush=True)
            raise RuntimeError(f'{log.stem} 超過 {timeout} 秒，詳情見 {log}') from None
    output = log.read_text(encoding='utf8', errors='replace')
    if process.returncode:
        print(output, flush=True)
        raise subprocess.CalledProcessError(process.returncode, command)
    return output
