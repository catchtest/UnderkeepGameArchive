"""Filesystem change stamps for content caches."""
import os


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    class FileBasicInfo(ctypes.Structure):
        _fields_ = [("creation", ctypes.c_int64), ("access", ctypes.c_int64),
                    ("write", ctypes.c_int64), ("change", ctypes.c_int64), ("attributes", wintypes.DWORD)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_attributes = kernel.CreateFileW
    open_attributes.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    open_attributes.restype = wintypes.HANDLE
    query_attributes = kernel.GetFileInformationByHandleEx
    query_attributes.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    query_attributes.restype = wintypes.BOOL
    close_handle = kernel.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL
    FILE_READ_ATTRIBUTES = 0x80
    SHARE_READ_WRITE_DELETE = 0x7
    OPEN_EXISTING = 3
    FILE_BASIC_INFO = 0
    UNIX_EPOCH_FILETIME = 116444736000000000

    def change_time(path, info):
        # Python's Windows st_ctime is the creation time. FileBasicInfo also detects
        # in-place changes followed by restoring the original modification time.
        handle = open_attributes(str(path), FILE_READ_ATTRIBUTES, SHARE_READ_WRITE_DELETE, None, OPEN_EXISTING, 0, None)
        if handle == ctypes.c_void_p(-1).value:
            return None
        try:
            basic = FileBasicInfo()
            if query_attributes(handle, FILE_BASIC_INFO, ctypes.byref(basic), ctypes.sizeof(basic)) and basic.change:
                return (basic.change - UNIX_EPOCH_FILETIME) * 100
        finally:
            close_handle(handle)
else:
    def change_time(path, info):
        return info.st_ctime_ns


def file_stamp(path, info, stable_before=None):
    change = change_time(path, info)
    if not change or (stable_before is not None and change >= stable_before):
        return None
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, change]
