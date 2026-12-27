"""Read Windows change times in batches for large extracted input trees."""
import ctypes
import os
from struct import Struct

from ..file_stamp import (OPEN_EXISTING, SHARE_READ_WRITE_DELETE, UNIX_EPOCH_FILETIME,
                          close_handle, open_attributes, query_attributes)

FILE_LIST_DIRECTORY = 1
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
FILE_ID_BOTH_DIR_INFO = 10
ERROR_NO_MORE_FILES = 18
# FILE_ID_BOTH_DIR_INFO through FileId. FileName follows as counted UTF-16.
_ROW = Struct('<II6qIIIBx24s2xQ')


def _single_link(path, file_id):
    # NTFS may leave a directory entry's change time stale after a write
    # through another hard link. Only trust a unique, still matching file.
    try:
        info = os.stat(path, follow_symlinks=False)
    except OSError:
        return False
    return info.st_nlink == 1 and info.st_ino == file_id


def directory_stamps(folder, *, identity=False):
    """Return an empty mapping on unsupported volumes, so callers stat each file."""
    prefix = os.path.join(str(folder), '')
    if identity:
        try:
            device = folder.stat().st_dev
        except OSError:
            return {}
        if not device:
            return {}
    handle = open_attributes(str(folder), FILE_LIST_DIRECTORY, SHARE_READ_WRITE_DELETE, None,
                             OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, None)
    if handle == ctypes.c_void_p(-1).value:
        return {}
    try:
        buffer = ctypes.create_string_buffer(65536)
        stamps = {}
        while query_attributes(handle, FILE_ID_BOTH_DIR_INFO, buffer, len(buffer)):
            offset = 0
            while True:
                step, _, created, _, write, change, size, _, attrs, length, *_, file_id = _ROW.unpack_from(buffer, offset)
                start = offset + _ROW.size
                if length % 2 or start + length > len(buffer):
                    return {}
                if file_id and change and not attrs & 0x410:  # Skip directories and reparse points.
                    name = buffer[start:start + length].decode('utf-16-le', 'surrogatepass')
                    modified = (write - UNIX_EPOCH_FILETIME) * 100
                    changed = (change - UNIX_EPOCH_FILETIME) * 100
                    if not identity:
                        # InputSnapshot keeps the link count in its own receipt.
                        stamps[name] = (size, modified, changed)
                    elif _single_link(prefix + name, file_id):
                        stamps[name] = [size, modified, (created - UNIX_EPOCH_FILETIME) * 100,
                                        file_id, device, changed]
                if not step:
                    break
                if step < _ROW.size + length or offset + step + _ROW.size > len(buffer):
                    return {}
                offset += step
        return stamps if ctypes.get_last_error() == ERROR_NO_MORE_FILES else {}
    finally:
        close_handle(handle)
