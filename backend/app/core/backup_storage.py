"""Authenticated bounded backup packages. Keys are supplied by the operator.

Only encrypted bytes reach disk. The manifest is inside the Fernet envelope,
not a separately editable checksum file. No custom cryptographic construction.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from app.core.local_image_storage import LocalImageStorage, _windows_handle, _windows_close

MAX_PACKAGE = 128 * 1024 * 1024


class BackupError(Exception):
    """Fixed diagnostic codes only. Never include SQL, credentials or payloads."""


def now():
    return datetime.now(timezone.utc)


def digest(value):
    return hashlib.sha256(value).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                      allow_nan=False).encode('utf-8')


def encrypt_package(package, key):
    raw = canonical(package)
    if len(raw) > MAX_PACKAGE // 2:
        raise BackupError('BACKUP_SIZE_LIMIT')
    try:
        return Fernet(key).encrypt(raw)
    except Exception:
        raise BackupError('BACKUP_ENCRYPTION_FAILED') from None


def decrypt_package(contents, key):
    if len(contents) > MAX_PACKAGE:
        raise BackupError('BACKUP_SIZE_LIMIT')
    try:
        return json.loads(Fernet(key).decrypt(contents))
    except (InvalidToken, ValueError, TypeError, UnicodeError):
        raise BackupError('BACKUP_AUTHENTICATION_FAILED') from None


@contextmanager
def directory(root):
    """Pin all directory components against path replacement during file IO."""
    root = Path(root)
    if not root.is_absolute() or not root.is_dir():
        raise BackupError('BACKUP_DIRECTORY_MISSING')
    LocalImageStorage._check(root)
    handles = []
    fd = None
    try:
        if os.name == 'nt':
            current = Path(root.anchor)
            for part in root.parts[1:]:
                current /= part
                handles.append(_windows_handle(current, directory=True))
        else:
            fd = os.open(root.anchor, os.O_RDONLY | os.O_DIRECTORY)
            handles.append(fd)
            for part in root.parts[1:]:
                fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                handles.append(fd)
            if os.fstat(fd).st_mode & 0o077:
                raise BackupError('BACKUP_DIRECTORY_PERMISSIONS')
        yield root, fd
    finally:
        for handle in reversed(handles):
            _windows_close(handle) if os.name == 'nt' else os.close(handle)


def filename(name):
    if not re.fullmatch(r'[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.chbackup', name):
        raise BackupError('INVALID_BACKUP_NAME')
    return name


def read_artifact(root, name):
    filename(name)
    with directory(root) as (path, fd):
        handle = _windows_handle(path / name) if fd is None else None
        try:
            stream = os.open(path / name, os.O_RDONLY | os.O_BINARY) if fd is None else os.open(
                name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(stream, 'rb') as source:
                info = os.fstat(source.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_PACKAGE:
                    raise BackupError('UNSAFE_BACKUP_FILE')
                data = source.read(MAX_PACKAGE + 1)
                if len(data) > MAX_PACKAGE:
                    raise BackupError('BACKUP_SIZE_LIMIT')
                return data
        finally:
            if handle is not None:
                _windows_close(handle)


def publish(root, name, encrypted):
    filename(name)
    temporary = f'.{uuid4()}.partial'
    if len(encrypted) > MAX_PACKAGE:
        raise BackupError('BACKUP_SIZE_LIMIT')
    with directory(root) as (path, fd):
        def unlink(part):
            os.unlink(path / part) if fd is None else os.unlink(part, dir_fd=fd)
        try:
            stream = os.open(path / temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_BINARY, 0o600) if fd is None else os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            with os.fdopen(stream, 'wb') as output:
                output.write(encrypted)
                output.flush()
                os.fsync(output.fileno())
            with LocalImageStorage._read(path,fd,temporary) as source:
                if source.read(MAX_PACKAGE+1)!=encrypted:
                    raise BackupError('BACKUP_READBACK_FAILED')
            if fd is None:
                os.rename(path / temporary, path / name)  # Windows never replaces.
            else:
                os.link(temporary, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                unlink(temporary)
                os.fsync(fd)
        finally:
            try:
                unlink(temporary)
            except FileNotFoundError:
                pass
    if read_artifact(root, name) != encrypted:
        raise BackupError('BACKUP_READBACK_FAILED')


def quarantine(root,name,expected):
    """Retain this attempt as an unselectable encrypted failure, never delete it."""
    if digest(read_artifact(root,name))!=digest(expected):
        raise BackupError('BACKUP_FILE_CHANGED')
    with directory(root) as (path,fd):
        LocalImageStorage._rename(path,fd,name,'.failed-'+str(uuid4())+'.partial')
        if fd is not None: os.fsync(fd)


def physical_device(path):
    """Native Linux only. Overlay/virtual/NAS/Windows mappings need approval.

Require a single physical block ancestor with a stable hardware serial/WWN.
Neither partition IDs nor st_dev alone establish physical separation.
"""
    if os.name != 'posix' or Path('/.dockerenv').exists():
        raise BackupError('PHYSICAL_DEVICE_VERIFICATION_UNAVAILABLE')
    try:
        virtualization = subprocess.run(['systemd-detect-virt'], capture_output=True, timeout=10)
        if virtualization.returncode != 1 or virtualization.stdout.strip() != b'none':
            raise ValueError()  # virtual disk IDs do not prove physical isolation
        mount = json.loads(subprocess.run(['findmnt', '--json', '--target', str(path),
            '--output', 'SOURCE,TARGET,FSTYPE'], capture_output=True, check=True, timeout=10).stdout)['filesystems'][0]
        source = mount['source']
        if not source.startswith('/dev/') or mount['fstype'] in ('overlay', 'tmpfs'):
            raise ValueError()
        devices = json.loads(subprocess.run(['lsblk', '--json', '--inverse', '--paths', '--output',
            'NAME,TYPE,SERIAL,WWN', source], capture_output=True, check=True, timeout=10).stdout)['blockdevices']
        disks = []
        def visit(entries):
            for item in entries:
                if item['type'] == 'disk':
                    disks.append(item.get('wwn') or item.get('serial'))
                visit(item.get('children', []))
        visit(devices)
        if len(set(disks)) != 1 or not disks[0]:
            raise ValueError()
        return {'device': disks[0], 'mount': mount['target']}
    except Exception:
        raise BackupError('PHYSICAL_DEVICE_VERIFICATION_UNAVAILABLE') from None


def verify_destination(root, db_root, image_root, approved, *, required_bytes,
                       device_probe=physical_device):
    with directory(root):
        actual = device_probe(Path(root))
        sources = [device_probe(Path(p)) for p in (db_root, image_root)]
        info = Path(root).stat()
        if (actual != approved.get('device') or [info.st_dev, info.st_ino] != approved.get('directory_id')
                or any(actual['device'] == source['device'] for source in sources)):
            raise BackupError('BACKUP_DESTINATION_IDENTITY_MISMATCH')
        if not os.access(root, os.W_OK) or shutil.disk_usage(root).free < required_bytes:
            raise BackupError('BACKUP_DESTINATION_UNAVAILABLE')
        return actual
