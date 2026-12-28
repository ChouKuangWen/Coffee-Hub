"""Read-only dependency probes. Details stay private; no business writes."""
import asyncio
import os
from contextlib import ExitStack
from sqlalchemy import text


async def database_ready(db):
    if (await db.execute(text('SELECT 1'))).scalar_one() != 1:
        raise ValueError('DATABASE_UNAVAILABLE')
    versions = set((await db.execute(text('SELECT version FROM schema_migrations'))).scalars())
    if not {'006_image_storage', '007_checkout_core', '008_order_cancellation',
            '009_maintenance_control'}.issubset(versions):
        raise ValueError('SCHEMA_NOT_READY')
    from app.models import Base
    required={(table.name,column.name) for table in Base.metadata.tables.values() for column in table.columns}
    actual=set((await db.execute(text('SELECT TABLE_NAME,COLUMN_NAME FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE()'))).all())
    engines=dict((await db.execute(text('SELECT TABLE_NAME,ENGINE FROM information_schema.tables WHERE TABLE_SCHEMA=DATABASE()'))).all())
    if not required.issubset(actual) or any(engines.get(table.name)!='InnoDB' for table in Base.metadata.tables.values()):
        raise ValueError('SCHEMA_NOT_READY')
    await gate_ready(db)
    # Probe required columns without loading personal data.
    for query in (
        'SELECT storage_backend,storage_scope,cleanup_after FROM image_assets LIMIT 0',
        'SELECT recipient_cleared_at,terminal_at FROM orders LIMIT 0',
        'SELECT closed_by,pending_order_id FROM order_cancellations LIMIT 0',
        'SELECT worker_host,worker_pid FROM maintenance_operations LIMIT 0',
    ):
        await db.execute(text(query))


async def gate_ready(db):
    rows = (await db.execute(text('SELECT id,state,owner FROM maintenance_control ORDER BY id'))).all()
    if [tuple(row) for row in rows] != [(1, 'normal', None), (2, 'barrier', None)]:
        raise ValueError('MAINTENANCE_MODE')


def storage_ready():
    from app.services.image_service import _storage
    backend, scope, bucket, environment, prefix, local = _storage()
    if backend == 'local':
        from app.core.local_image_storage import _windows_handle, _windows_close
        # Image roots may be read by Nginx; backup-only 0700 rules do not apply.
        # Pin every existing directory and never create a probe image.
        with ExitStack() as stack:
            root = local.root
            if not os.access(root, os.R_OK | os.W_OK | os.X_OK):
                raise ValueError('IMAGE_STORAGE_UNAVAILABLE')
            if os.name == 'nt':
                current = type(root)(root.anchor)
                for part in root.parts[1:]:
                    current /= part
                    stack.callback(_windows_close, _windows_handle(current, directory=True))
                os.stat(root)
            else:
                fd = os.open(root.anchor, os.O_RDONLY | os.O_DIRECTORY)
                stack.callback(os.close, fd)
                for part in root.parts[1:]:
                    fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    stack.callback(os.close, fd)
                os.fstat(fd)
    else:
        from app.core.gcp_storage import gcs_storage
        from google.cloud import storage
        client = gcs_storage.client or storage.Client()
        required = {'storage.objects.get', 'storage.objects.create'}
        if not required.issubset(set(client.bucket(bucket).test_iam_permissions(sorted(required), timeout=3))):
            raise ValueError('IMAGE_STORAGE_UNAVAILABLE')


async def ready(db):
    try:
        await asyncio.wait_for(database_ready(db), timeout=4)
        await asyncio.wait_for(asyncio.to_thread(storage_ready), timeout=4)
        # End the read-only REPEATABLE READ view before the final gate check.
        # Storage probes may take time while another Worker enters maintenance.
        await asyncio.wait_for(db.rollback(), timeout=4)
        await asyncio.wait_for(gate_ready(db), timeout=4)
        return True
    except Exception:
        return False
