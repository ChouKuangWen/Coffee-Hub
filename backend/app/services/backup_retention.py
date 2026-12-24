"""Manual controlled retention. All configured copies must be inventoried.

Deletion never infers age from a filename or mtime, and never removes a held
copy. An old last backup is reported as a retention/recoverability conflict.
"""
from datetime import datetime, timedelta
import os
from pathlib import Path
from app.core.backup_storage import (BackupError, decrypt_package, digest,
    directory, read_artifact, filename)
from app.services.backup_service import validate_package


def plan(copies, key, *, source_id, holds, at):
    if at.tzinfo is None or not holds.get('approval_ref') or holds.get('valid_on') != at.date().isoformat():
        raise BackupError('BACKUP_RETENTION_APPROVAL_REQUIRED')
    candidates, usable = [], []
    for root in copies:
        with directory(root):
            for path in Path(root).iterdir():
                # A crashed partial or unknown file needs reconciliation, not
                # an invented creation time or automatic destructive cleanup.
                filename(path.name)
                encrypted = read_artifact(root, path.name)
                package = decrypt_package(encrypted, key)
                validate_package(package)
                m = package['manifest']
                created = datetime.fromisoformat(m['created_at'])
                point = datetime.fromisoformat(m['data_point'])
                if (m['source_id'] != source_id or path.name != m['backup_id'] + '.chbackup'
                        or created.tzinfo is None or point.tzinfo is None or point > created or created > at):
                    raise BackupError('BACKUP_RETENTION_SCOPE_MISMATCH')
                item = {'root': str(root), 'name': path.name, 'sha256': digest(encrypted),
                        'backup_id': m['backup_id']}
                if created <= at - timedelta(days=30):
                    if m['backup_id'] not in holds['backup_ids']:
                        candidates.append(item)
                else:
                    usable.append(item)
    return {'candidates': candidates, 'usable_count': len(usable),
            'usable':usable, 'conflict': bool(candidates and not usable)}


def apply(plan_result, *, approved, verify_copy):
    if not approved or plan_result['conflict']:
        raise BackupError('BACKUP_RETENTION_RECOVERABILITY_CONFLICT' if plan_result['conflict'] else 'BACKUP_RETENTION_NOT_APPROVED')
    for item in plan_result['usable']:
        verify_copy(item['root'])
        if digest(read_artifact(item['root'],item['name']))!=item['sha256']:
            raise BackupError('BACKUP_RETENTION_FILE_CHANGED')
    for item in plan_result['candidates']:
        verify_copy(item['root'])
        # Capture the verified entry under a unique private tombstone before
        # hashing/unlinking, preventing a swapped pathname deleting another file.
        from uuid import uuid4
        with directory(item['root']) as (root, fd):
            from app.core.local_image_storage import LocalImageStorage, _windows_handle, _windows_delete
            import hashlib
            if fd is None:
                import msvcrt
                handle = _windows_handle(root / item['name'], delete=True)
                with os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY), 'rb') as stream:
                    if hashlib.file_digest(stream, 'sha256').hexdigest() != item['sha256']:
                        raise BackupError('BACKUP_RETENTION_FILE_CHANGED')
                    _windows_delete(msvcrt.get_osfhandle(stream.fileno()))
            else:
                tomb = '.retire-' + str(uuid4())
                LocalImageStorage._rename(root, fd, item['name'], tomb)
                try:
                    with LocalImageStorage._read(root, fd, tomb) as stream:
                        if hashlib.file_digest(stream, 'sha256').hexdigest() != item['sha256']:
                            raise BackupError('BACKUP_RETENTION_FILE_CHANGED')
                    os.unlink(tomb, dir_fd=fd)
                    os.fsync(fd)
                except Exception:
                    LocalImageStorage._rename(root, fd, tomb, item['name'])
                    raise
    return len(plan_result['candidates'])
