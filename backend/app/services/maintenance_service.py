"""InnoDB shared admission leases survive business Commit boundaries.

The gate is durable. A controller first closes admission, then exclusively locks
the separate barrier. Existing requests keep shared barrier locks until their
complete ASGI/background operation ends. No process-local flag authorizes entry.
"""
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
import logging
import os
import socket
from uuid import uuid4
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncEngine, AsyncConnection
from sqlalchemy.engine import Engine

_inside = ContextVar('maintenance_admitted', default=False)
_controller = ContextVar('maintenance_controller', default=False)


class MaintenanceUnavailable(Exception):
    pass


async def rollback(db):
    try:
        await db.rollback()
    except Exception:
        try:
            await db.invalidate()
        except Exception:
            pass
        logging.getLogger(__name__).error('MAINTENANCE_LEASE_RELEASE_UNCONFIRMED')


@asynccontextmanager
async def lease_session(sessions, timeout):
    bind = sessions.kw['bind']
    engine = bind.engine if isinstance(bind, AsyncConnection) else bind
    # Recreate the existing pool with its exact driver/SSL/connect settings.
    # A lease must not exhaust the business pool while requests wait for their
    # business connection. This short-lived pool is disposed on every exit.
    lease_engine = AsyncEngine(Engine(engine.sync_engine.pool.recreate(), engine.sync_engine.dialect,
                                     engine.url, hide_parameters=True))
    entered = False
    try:
        async with lease_engine.connect() as connection:
            async with sessions(bind=connection) as db:
                async with _configured_lease(db,timeout):
                    entered = True
                    yield db
    except Exception:
        if not entered:
            raise MaintenanceUnavailable('MAINTENANCE_MODE') from None
        raise
    finally:
        await lease_engine.dispose()


@asynccontextmanager
async def _configured_lease(db,timeout):
    original = None
    try:
        try:
            original = (await db.execute(text('SELECT @@session.innodb_lock_wait_timeout'))).scalar_one()
            await db.execute(text('SET SESSION innodb_lock_wait_timeout=:timeout'), {'timeout':timeout})
        except Exception:
            raise MaintenanceUnavailable('MAINTENANCE_MODE') from None
        yield db
    finally:
        await rollback(db)
        if original is not None:
            try:
                await db.execute(text('SET SESSION innodb_lock_wait_timeout=:timeout'), {'timeout':original})
                await db.commit()
            except Exception:
                # A changed lease setting must not leak to business pooled
                # connections. Discard it when reset cannot be confirmed.
                await db.invalidate()


@asynccontextmanager
async def admission(db):
    if _inside.get() or _controller.get():
        yield
        return
    # A separate Session from the same engine: business Commit must not release
    # the admission lease during upload/delete's multiple transaction phases.
    sessions = async_sessionmaker(db.bind, expire_on_commit=False)
    async with lease_session(sessions, 2) as lease:
        try:
            barrier = (await lease.execute(text('SELECT id FROM maintenance_control WHERE id=2 LOCK IN SHARE MODE'))).one_or_none()
            row = (await lease.execute(text('SELECT state,owner FROM maintenance_control WHERE id=1'))).one_or_none()
            if barrier is None or row is None or row[0] != 'normal' or row[1] is not None:
                raise MaintenanceUnavailable('MAINTENANCE_MODE')
        except Exception:
            await rollback(lease)
            raise MaintenanceUnavailable('MAINTENANCE_MODE') from None
        token = _inside.set(True)
        operation = str(uuid4())
        registered = False
        try:
            connection_id = (await lease.execute(text('SELECT CONNECTION_ID()'))).scalar_one()
            async with sessions() as journal:
                inserted = await journal.execute(text("INSERT INTO maintenance_operations(operation_id,lease_connection_id,created_at,worker_host,worker_pid) "
                    "SELECT :operation,:connection,:at,:host,:pid FROM maintenance_control WHERE id=1 AND state='normal' AND owner IS NULL"),
                    {'operation':operation,'connection':connection_id,'at':datetime.now(timezone.utc).replace(tzinfo=None),
                     'host':socket.gethostname(),'pid':os.getpid()})
                if inserted.rowcount != 1:
                    raise MaintenanceUnavailable('MAINTENANCE_MODE')
                await journal.commit()
                registered = True
            yield
        except Exception:
            if not registered:
                raise MaintenanceUnavailable('MAINTENANCE_MODE') from None
            raise
        finally:
            _inside.reset(token)
            if registered:
                try:
                    async with sessions() as journal:
                        await journal.execute(text('DELETE FROM maintenance_operations WHERE operation_id=:id'),{'id':operation})
                        await journal.commit()
                except Exception:
                    logging.getLogger(__name__).error('MAINTENANCE_OPERATION_UNCONFIRMED operation=%s',operation)
            await rollback(lease)


def protected(operation):
    @wraps(operation)
    async def wrapped(db, *args, **kwargs):
        async with admission(db):
            return await operation(db, *args, **kwargs)
    return wrapped


async def transition(sessions, owner, state, *, expected=None):
    async with sessions() as db:
        sql = 'UPDATE maintenance_control SET state=:state,owner=:owner_value,updated_at=:at WHERE id=1'
        params = dict(state=state, owner=owner, owner_value=None if state=='normal' else owner,
                      at=datetime.now(timezone.utc).replace(tzinfo=None))
        if expected == 'normal':
            sql += " AND state='normal' AND owner IS NULL"
        else:
            sql += ' AND owner=:owner'
        changed = await db.execute(text(sql), params)
        if changed.rowcount != 1:
            raise MaintenanceUnavailable('MAINTENANCE_OWNER_CONFLICT')
        await db.commit()


@asynccontextmanager
async def quiesce(sessions):
    owner = str(uuid4())
    await transition(sessions, owner, 'entering', expected='normal')
    async with lease_session(sessions, 30) as lease:
        token = None
        try:
            barrier = (await lease.execute(text('SELECT id FROM maintenance_control WHERE id=2 FOR UPDATE'))).first()
            if barrier is None:
                raise MaintenanceUnavailable('MAINTENANCE_BARRIER_MISSING')
            async with sessions() as db:
                await assert_no_operations(db)
            await transition(sessions, owner, 'quiesced')
            token = _controller.set((lease,sessions,owner))
            yield owner
            await check_controller()
            # Caller must have verified the complete operation before exit.
            await transition(sessions, owner, 'normal')
        except BaseException:
            try:
                await transition(sessions, owner, 'recovery_required')
            except Exception:
                logging.getLogger(__name__).error('MAINTENANCE_RECOVERY_REQUIRED owner=%s', owner)
            raise
        finally:
            if token is not None:
                _controller.reset(token)
            await rollback(lease)


async def assert_drained(db):
    # A persisted cross-resource intent cannot be assumed abandoned just because
    # the request lease ended or a Worker restarted. Operator reconciliation is
    # required; never kill a storage operation or fabricate completion here.
    await assert_no_operations(db)
    pending = (await db.execute(text("SELECT image_id FROM image_assets WHERE state IN ('uploading','deleting') LIMIT 1"))).first()
    if pending:
        raise MaintenanceUnavailable('IMAGE_INTENT_RECONCILIATION_REQUIRED')


async def assert_no_operations(db):
    if (await db.execute(text('SELECT operation_id FROM maintenance_operations LIMIT 1'))).first():
        raise MaintenanceUnavailable('MAINTENANCE_OPERATION_RECONCILIATION_REQUIRED')


async def check_controller():
    control = _controller.get()
    if not isinstance(control, tuple):
        raise MaintenanceUnavailable('MAINTENANCE_CONTROLLER_UNCONFIRMED')
    lease,sessions,owner = control
    try:
        # Same pinned, uncommitted connection; never rollback/reconnect here.
        await lease.execute(text('SELECT id FROM maintenance_control WHERE id=2 FOR UPDATE'))
        async with sessions() as db:
            state = (await db.execute(text('SELECT state,owner FROM maintenance_control WHERE id=1'))).one()
            if state[1]!=owner or state[0] not in ('quiesced','backing_up'):
                raise MaintenanceUnavailable('MAINTENANCE_OWNER_CONFLICT')
            await assert_no_operations(db)
    except Exception:
        raise MaintenanceUnavailable('MAINTENANCE_CONTROLLER_UNCONFIRMED') from None


def worker_confirmed_gone(host,pid):
    # Never infer a remote/container process's death from a local PID. A
    # hostname mismatch or missing/denied OS evidence requires manual review.
    if host!=socket.gethostname() or type(pid) is not int or pid<=0:
        return False
    if os.name=='nt':
        import ctypes
        api=ctypes.WinDLL('kernel32',use_last_error=True)
        api.OpenProcess.restype=ctypes.c_void_p
        handle=api.OpenProcess(0x1000,False,pid)
        if not handle:return ctypes.get_last_error()==87
        try:
            code=ctypes.c_ulong()
            return bool(api.GetExitCodeProcess(ctypes.c_void_p(handle),ctypes.byref(code))) and code.value!=259
        finally:api.CloseHandle(ctypes.c_void_p(handle))
    try:os.kill(pid,0)
    except ProcessLookupError:return True
    except PermissionError:return False
    return False


async def recover(sessions, owner, verifier, *, reconciled_operations=()):
    """Explicit owned recovery only, with a fresh exclusive barrier and checks.

    This cannot release an active controller: its exclusive barrier is held
    until completion. No force-unlock, killing transactions or reset-to-normal.
    """
    async with lease_session(sessions, 2) as lease:
        await lease.execute(text('SELECT id FROM maintenance_control WHERE id=2 FOR UPDATE'))
        async with sessions() as db:
            state = (await db.execute(text('SELECT state,owner FROM maintenance_control WHERE id=1'))).one()
            if state[1] != owner or state[0] not in ('entering','quiesced','backing_up','recovery_required'):
                raise MaintenanceUnavailable('MAINTENANCE_OWNER_CONFLICT')
            for operation in reconciled_operations:
                row=(await db.execute(text('SELECT lease_connection_id,worker_host,worker_pid FROM maintenance_operations WHERE operation_id=:id FOR UPDATE'),{'id':operation})).one()
                alive=(await db.execute(text('SELECT ID FROM information_schema.processlist WHERE ID=:id'),{'id':row[0]})).first()
                if alive or not worker_confirmed_gone(row[1],row[2]):
                    raise MaintenanceUnavailable('MAINTENANCE_WORKER_TERMINATION_UNCONFIRMED')
                await db.execute(text('DELETE FROM maintenance_operations WHERE operation_id=:id'),{'id':operation})
            await assert_drained(db)
            await db.commit()
        # Fence an old controller before checking whether recovery is safe.
        await transition(sessions,owner,'recovery_required')
        token = _controller.set(True)
        try:
            if await verifier() is not True:
                raise MaintenanceUnavailable('MAINTENANCE_RECOVERY_NOT_VERIFIED')
            await transition(sessions, owner, 'normal')
        finally:
            _controller.reset(token)
            await rollback(lease)
