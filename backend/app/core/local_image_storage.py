"""Managed local files. IMAGE_ROOT must be writable only by trusted operators/services."""
import hashlib
import os
from pathlib import Path
import re
import stat
from contextlib import contextmanager
import ctypes
import errno
from uuid import uuid4


class LocalImageStorage:
    def __init__(self, root):
        self.root = Path(root)
        if not self.root.is_absolute() or not self.root.is_dir():
            raise ValueError("INVALID_IMAGE_ROOT")
        self._check(self.root)

    @staticmethod
    def _check(path):
        for part in (path, *path.parents):
            if part.exists() or part.is_symlink():
                info = part.lstat()
                if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                    raise ValueError("UNSAFE_IMAGE_PATH")

    def _path(self, key, create=False):
        if not re.fullmatch(r"coffeehub-managed/[a-z0-9_-]{1,30}/[a-z0-9_-]{1,100}/[1-9][0-9]*/[0-9a-f-]{36}\.(jpg|png|webp)", key):
            raise ValueError("INVALID_IMAGE_KEY")
        target = self.root.joinpath(*key.split("/"))
        self._check(target)
        if create:
            target.parent.mkdir(parents=True, exist_ok=True)
        self._check(target)
        if not target.resolve().is_relative_to(self.root.resolve()):
            raise ValueError("UNSAFE_IMAGE_PATH")
        return target

    @contextmanager
    def _parent(self, key, create=False):
        # Keep every directory anchored while operating. A path-only lstat/check
        # followed by open/unlink is insufficient when a directory is exchanged.
        self._path(key)
        parts = key.split('/')
        if os.name == 'nt':
            handles = []
            current = Path(self.root.anchor)
            try:
                for part in (*self.root.parts[1:], *parts[:-1]):
                    current /= part
                    if create and not current.exists():
                        current.mkdir()
                    handle = _windows_handle(current, directory=True)
                    handles.append(handle)
                self._check(current)
                yield current, None, parts[-1]
            finally:
                for handle in reversed(handles):
                    _windows_close(handle)
        else:
            descriptors = []
            descriptor = os.open(self.root.anchor, os.O_RDONLY | os.O_DIRECTORY)
            descriptors.append(descriptor)
            try:
                for part in (*self.root.parts[1:], *parts[:-1]):
                    if create:
                        try:
                            os.mkdir(part, 0o755, dir_fd=descriptor)
                        except FileExistsError:
                            pass
                    descriptor = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                         dir_fd=descriptor)
                    descriptors.append(descriptor)
                yield None, descriptor, parts[-1]
            finally:
                for descriptor in reversed(descriptors):
                    os.close(descriptor)

    @staticmethod
    def _open(parent, descriptor, name, flags, mode=0o600):
        if descriptor is None:
            return os.open(parent / name, flags | os.O_BINARY, mode)
        return os.open(name, flags | os.O_NOFOLLOW, mode, dir_fd=descriptor)

    @staticmethod
    def _rename(parent, descriptor, source, destination):
        if descriptor is None:
            # Windows rename fails rather than replacing an existing destination.
            os.rename(parent / source, parent / destination)
        else:
            # Linux's no-replace rename also protects an already-published image.
            libc = ctypes.CDLL(None, use_errno=True)
            rename = libc.renameat2
            rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
            rename.restype = ctypes.c_int
            if rename(descriptor, os.fsencode(source), descriptor, os.fsencode(destination), 1):
                code = ctypes.get_errno()
                if code in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP):
                    # Some Docker Desktop host mounts do not implement
                    # RENAME_NOREPLACE. Publishing a same-filesystem hard link
                    # is also atomic and fails if the destination exists. Only
                    # then remove our source name; never fall back to an
                    # overwriting rename or copy partially visible bytes.
                    os.link(source, destination, src_dir_fd=descriptor,
                            dst_dir_fd=descriptor, follow_symlinks=False)
                    os.unlink(source, dir_fd=descriptor)
                    return
                raise OSError(code, os.strerror(code))

    @staticmethod
    def _unlink(parent, descriptor, name):
        if descriptor is None:
            os.unlink(parent / name)
        else:
            os.unlink(name, dir_fd=descriptor)

    @staticmethod
    def _read(parent, descriptor, name):
        if descriptor is None:
            import msvcrt
            handle = _windows_handle(parent / name)
            try:
                fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
            except Exception:
                _windows_close(handle)
                raise
        else:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor)
        stream = os.fdopen(fd, 'rb')
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            stream.close()
            raise ValueError('INVALID_IMAGE_FILE')
        return stream

    def upload_bytes(self, key, contents):
        with self._parent(key, create=True) as (parent, descriptor, name):
            temporary = '.upload-' + uuid4().hex
            fd = self._open(parent, descriptor, temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(contents)
                    stream.flush()
                    os.fsync(stream.fileno())
                    if descriptor is not None:
                        os.fchmod(stream.fileno(), 0o644)
                try:
                    self._rename(parent, descriptor, temporary, name)
                except FileExistsError:
                    raise ValueError('IMAGE_ALREADY_EXISTS') from None
                if descriptor is not None:
                    os.fsync(descriptor)
            finally:
                try:
                    self._unlink(parent, descriptor, temporary)
                except FileNotFoundError:
                    pass

    def inspect_object(self, key):
        try:
            with self._parent(key) as (parent, descriptor, name):
                with self._read(parent, descriptor, name) as stream:
                    return hashlib.file_digest(stream, 'sha256').hexdigest()
        except FileNotFoundError:
            return None

    def delete_object(self, key, expected_hash):
        try:
            with self._parent(key) as (parent, descriptor, name):
                if descriptor is None:
                    # Deny rename/delete sharing and delete the same open handle
                    # whose contents were verified, rather than reopening a path.
                    import msvcrt
                    handle = _windows_handle(parent / name, delete=True)
                    fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
                    with os.fdopen(fd, 'rb') as stream:
                        if hashlib.file_digest(stream, 'sha256').hexdigest() != expected_hash:
                            raise ValueError('IMAGE_IDENTITY_MISMATCH')
                        _windows_delete(msvcrt.get_osfhandle(stream.fileno()))
                else:
                    # Capture one directory entry before hashing. A concurrent
                    # replacement cannot make us unlink an unverified new file.
                    tombstone = '.delete-' + name
                    try:
                        self._rename(parent, descriptor, name, tombstone)
                    except (FileExistsError, FileNotFoundError):
                        pass  # Open the captured entry if a previous attempt renamed it.
                    try:
                        with self._read(parent, descriptor, tombstone) as stream:
                            if hashlib.file_digest(stream, 'sha256').hexdigest() != expected_hash:
                                raise ValueError('IMAGE_IDENTITY_MISMATCH')
                        try:
                            os.stat(name, dir_fd=descriptor, follow_symlinks=False)
                        except FileNotFoundError:
                            pass
                        else:
                            raise ValueError('IMAGE_IDENTITY_MISMATCH')
                        self._unlink(parent, descriptor, tombstone)
                        os.fsync(descriptor)
                    except Exception:
                        try:
                            self._rename(parent, descriptor, tombstone, name)
                        except OSError:
                            pass  # Retain the captured object for safe reconciliation.
                        raise
        except FileNotFoundError:
            return


def _windows_api():
    from ctypes import wintypes
    api = ctypes.WinDLL('kernel32', use_last_error=True)
    api.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                               ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    api.CreateFileW.restype = wintypes.HANDLE
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    api.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    return api


def _windows_handle(path, directory=False, delete=False):
    api = _windows_api()
    # Attributes-only handles do not enforce Windows sharing restrictions.
    # GENERIC_READ is needed to actually deny directory rename/delete races.
    access = 0x80000000
    if delete:
        access |= 0x10000
    # Directories allow child creation/rename; omitting DELETE sharing pins the
    # directory entry itself. Files deny both write and delete sharing.
    handle = api.CreateFileW(str(path), access, 3 if directory else 1, None, 3, 0x00200000 | (0x02000000 if directory else 0), None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    class AttributeTag(ctypes.Structure):
        _fields_ = [('attributes', ctypes.c_ulong), ('tag', ctypes.c_ulong)]
    info = AttributeTag()
    if not api.GetFileInformationByHandleEx(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
        api.CloseHandle(handle)
        raise ctypes.WinError(ctypes.get_last_error())
    if info.attributes & 0x400 or (not directory and info.attributes & 0x10):
        api.CloseHandle(handle)
        raise ValueError('UNSAFE_IMAGE_PATH')
    return handle


def _windows_close(handle):
    _windows_api().CloseHandle(handle)


def _windows_delete(handle):
    deleted = ctypes.c_ubyte(1)
    if not _windows_api().SetFileInformationByHandle(handle, 4, ctypes.byref(deleted), ctypes.sizeof(deleted)):
        raise ctypes.WinError(ctypes.get_last_error())
