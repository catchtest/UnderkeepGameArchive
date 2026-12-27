"""Recycle only obsolete items identified by the site's own cache format."""
import os
from pathlib import Path
import stat


def _check(path, root):
    if (not path.is_absolute() or path == root or not path.is_relative_to(root)
            or '..' in path.parts or path.resolve(strict=True) != path):
        raise ValueError(f'Unsafe cache path: {path}')
    return _size(path, path.lstat())


def _size(path, info):
    # After validating the root, use the directory's own entries. Never
    # descend through a link or reparse point, even inside an obsolete tree.
    if (not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f'Linked or unsupported cache entry: {path}')
    if stat.S_ISDIR(info.st_mode):
        with os.scandir(path) as entries:
            return sum(_size(entry.path, entry.stat(follow_symlinks=False)) for entry in entries)
    return info.st_size


def _send_to_bin(paths):
    if os.name != 'nt':
        raise ValueError('此平台無法使用 Windows 資源回收桶，保留所有快取。')
    try:
        import pythoncom
        from win32com.server.exception import COMException
        from win32com.server.policy import DesignatedWrapPolicy
        from win32com.shell import shell, shellcon
    except ImportError as exc:
        raise ValueError('快取回收需要 pywin32，保留所有快取。') from exc

    class RecycleOnly(DesignatedWrapPolicy):
        _com_interfaces_ = [shell.IID_IFileOperationProgressSink]
        _public_methods_ = ['PreDeleteItem', 'PostDeleteItem']

        def __init__(self):
            self._wrap_(self)

        def PreDeleteItem(self, flags, item):
            if not flags & shellcon.TSF_DELETE_RECYCLE_IF_POSSIBLE:
                raise COMException(desc='Permanent deletion refused', scode=-2147467260)

        def PostDeleteItem(self, flags, item, result, destination):
            pass

    pythoncom.CoInitialize()
    try:
        operation = pythoncom.CoCreateInstance(shell.CLSID_FileOperation, None,
                                               pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IFileOperation)
        recycle_on_delete = 0x00080000  # FOFX_RECYCLEONDELETE
        operation.SetOperationFlags(recycle_on_delete | shellcon.FOF_ALLOWUNDO | shellcon.FOFX_EARLYFAILURE
                                    | shellcon.FOF_SILENT | shellcon.FOF_NOERRORUI | shellcon.FOF_NOCONFIRMATION)
        guard = pythoncom.WrapObject(RecycleOnly(), shell.IID_IFileOperationProgressSink)
        for path in paths:
            item = shell.SHCreateItemFromParsingName(str(path), None, shell.IID_IShellItem)
            operation.DeleteItem(item, guard)
        operation.PerformOperations()
        if operation.GetAnyOperationsAborted() or any(path.exists() for path in paths):
            raise ValueError('資源回收桶操作未完成，請確認剩餘的快取。')
    except pythoncom.com_error as exc:
        raise ValueError(f'無法移到資源回收桶，已停止清理。{exc}') from exc
    finally:
        pythoncom.CoUninitialize()


def recycle(paths, *, root, preview=False):
    """Validate every entry before asking Windows to move anything."""
    paths = sorted(set(map(Path, paths)))
    size = sum(_check(path, root) for path in paths)
    if paths and not preview:
        _send_to_bin(paths)
    return size


def clean_cache(ctx, plugin, *, preview):
    roots = (ctx.root / '.build-cache', ctx.root / 'builder/.build-cache', ctx.root / 'builder/cache')
    candidates = sorted(set(plugin.stale_cache(ctx))) if hasattr(plugin, 'stale_cache') else []
    for path in candidates:
        if not any(path != root and path.is_relative_to(root) for root in roots):
            raise ValueError(f'快取超出可清理範圍：{path}')
        if preview:
            print(path.relative_to(ctx.root))
    size = recycle(candidates, root=ctx.root, preview=preview)
    action = '可回收' if preview else '已移至資源回收桶'
    print(f'{action} {len(candidates)} 項失效快取（{size:,} bytes）。', flush=True)
