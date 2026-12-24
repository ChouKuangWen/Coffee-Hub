"""Cross-batch acceptance on unique, explicitly isolated InnoDB schemas only.

Never run init.sql's DROP/CREATE DATABASE, USE, seeds or real credentials.
Physical destination identity remains a separate NOT RUN acceptance item.
"""
import asyncio
import contextvars
import importlib.util
import os
from pathlib import Path
import re
import socket

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from tests.unit.test_account_permissions import isolated_app, csrf_client
from tests.integration.test_audit_retention_mysql import setup, login
from tests.integration.test_checkout_core_mysql import database
from tests.integration.test_maintenance_backup_mysql import real_gate, prepare
from tests.integration.test_recipient_cleanup_mysql import seed, state, request


pytestmark = pytest.mark.skipif(
    not os.getenv('COFFEEHUB_TEST_MYSQL_URL'), reason='No isolated MySQL configured')


def test_phase5_maintenance_fences_business_and_all_cleanup_mysql(isolated_app, monkeypatch, tmp_path):
    asyncio.run(maintenance_scenario(isolated_app, monkeypatch, tmp_path))


async def maintenance_scenario(env, monkeypatch, root):
    from app.core.config import settings
    from app.services.recipient_cleanup_service import cleanup_recipients
    monkeypatch.setattr(settings, 'APP_ENV', 'test', raising=False)
    monkeypatch.setattr(settings, 'IMAGE_STORAGE_ENABLED', True, raising=False)
    gate = real_gate(env, monkeypatch)
    async with setup(env) as (_, sessions):
        [order_id] = await seed(sessions)
        await prepare(env, sessions, root, monkeypatch)
        async with csrf_client(env.app) as admin, csrf_client(env.app) as buyer:
            await login(admin)
            await login(buyer, 3)
            before = await state(sessions)
            async with gate.quiesce(sessions):
                async def independent(coroutine):
                    # A request from another Worker does not inherit the
                    # controller's private admission context.
                    return await asyncio.create_task(coroutine, context=contextvars.Context())
                # These are real HTTP handlers/Service admissions, not mocked
                # gate results. Authentication occurred before maintenance.
                for client, method, path, body in (
                    (admin, 'post', '/audit-logs/cleanup', {'dry_run': False}),
                    (admin, 'post', '/upload/cleanup', {'dry_run': False}),
                    (buyer, 'post', '/orders/', {}),
                    (buyer, 'post', '/cart', {'product_id': 10, 'quantity': 1}),
                    (buyer, 'put', '/users/3', {'username': 'must-not-write'}),
                ):
                    response = await independent(getattr(client, method)(path, json=body))
                    assert response.status_code == 503, (path, response.json())
                    assert response.json()['code'] == 'MAINTENANCE_MODE'
                async with sessions() as db:
                    with pytest.raises(gate.MaintenanceUnavailable):
                        await independent(cleanup_recipients(db, request(), after_id=0,
                            through_id=order_id, dry_run=False))
                assert (await independent(admin.get('/audit-logs'))).status_code == 503
                ready = await admin.get('/health/ready')
                assert ready.status_code == 503
                assert set(ready.json()) == {'status', 'request_id'}
                assert (await admin.get('/health')).json() == {'status': 'ok'}
                assert await state(sessions) == before
            # Only the owned successful controller may reopen the gate.
            assert (await admin.get('/health/ready')).status_code == 200
            assert (await buyer.get('/cart')).status_code == 200
            assert (await admin.get('/audit-logs')).status_code == 200
            async with sessions() as db:
                assert (await db.execute(text('SELECT COUNT(*) FROM maintenance_operations'))).scalar_one() == 0
                assert (await db.execute(text("SELECT COUNT(*) FROM audit_logs WHERE action='ADMIN_AUDIT_READ'"))).scalar_one() == 1
                assert (await db.execute(text('SELECT recipient_cleared_at FROM orders WHERE order_id=:id'), {'id': order_id})).scalar_one() is None


def test_phase5_fresh_init_and_all_migration_reruns_preserve_legacy_mysql(isolated_app):
    asyncio.run(migration_scenario())


async def migration_scenario():
    engine, _ = await database('coffeehub_phase5_init_')
    try:
        # Migration 006 explicitly commits; use a connection, not a surrounding
        # begin() context which forbids SQL after that deliberate Commit.
        async with engine.connect() as conn:
            script = Path('../database/init.sql').read_text(encoding='utf8')
            script = '\n'.join(line for line in script.splitlines() if not line.lstrip().startswith('--'))
            tables = []
            for statement in script.split(';'):
                match = re.match(r'\s*CREATE TABLE\s+(?:IF NOT EXISTS\s+)?`?(\w+)', statement, re.I)
                if match:
                    tables.append(match[1])
                    await conn.execute(text(statement))
            assert {'image_assets', 'stock_movements', 'order_cancellations',
                    'maintenance_control', 'maintenance_operations', 'schema_migrations'}.issubset(tables)
            await conn.execute(text("INSERT INTO orders(total,status) VALUES(12.50,'已完成')"))
            await conn.execute(text("INSERT INTO maintenance_control(id,state,owner) VALUES(1,'recovery_required','00000000-0000-4000-8000-000000000001'),(2,'barrier',NULL)"))
            columns = text('SELECT TABLE_NAME,COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,COLUMN_DEFAULT,EXTRA,GENERATION_EXPRESSION FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME,ORDINAL_POSITION')
            indexes = text('SELECT TABLE_NAME,INDEX_NAME,NON_UNIQUE,SEQ_IN_INDEX,COLUMN_NAME,SUB_PART FROM information_schema.statistics WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME,INDEX_NAME,SEQ_IN_INDEX')
            foreign_keys = text('SELECT TABLE_NAME,COLUMN_NAME,REFERENCED_TABLE_NAME,REFERENCED_COLUMN_NAME FROM information_schema.key_column_usage WHERE TABLE_SCHEMA=DATABASE() AND REFERENCED_TABLE_NAME IS NOT NULL ORDER BY TABLE_NAME,COLUMN_NAME')
            before = [(await conn.execute(query)).all() for query in (columns, indexes, foreign_keys)]
            for _ in range(2):
                for filename in ('006_image_storage', '007_checkout_core', '008_order_cancellation', '009_maintenance_control'):
                    spec = importlib.util.spec_from_file_location('acceptance_' + filename, '../database/migrations/' + filename + '.py')
                    module = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(module)
                    await module.migrate(conn, apply=True)
            assert before == [(await conn.execute(query)).all() for query in (columns, indexes, foreign_keys)]
            assert (await conn.execute(text('SELECT total,terminal_at,seller_id,buyer_username,recipient_name FROM orders'))).one() == (12.50, None, None, None, None)
            assert (await conn.execute(text('SELECT COUNT(*) FROM stock_movements'))).scalar_one() == 0
            assert (await conn.execute(text("SELECT state,owner FROM maintenance_control WHERE id=1"))).one() == ('recovery_required', '00000000-0000-4000-8000-000000000001')
            assert (await conn.execute(text('SELECT COUNT(*) FROM schema_migrations'))).scalar_one() == 4
            assert all(value == 'InnoDB' for value in (await conn.execute(text('SELECT ENGINE FROM information_schema.tables WHERE TABLE_SCHEMA=DATABASE()'))).scalars())
    finally:
        await engine.dispose()


def test_phase5_ready_real_dependency_failures_keep_liveness_mysql(isolated_app, monkeypatch, tmp_path):
    asyncio.run(readiness_scenario(isolated_app, monkeypatch, tmp_path))


async def readiness_scenario(env, monkeypatch, root):
    from app.core.config import settings
    monkeypatch.setattr(settings, 'APP_ENV', 'test', raising=False)
    monkeypatch.setattr(settings, 'IMAGE_STORAGE_ENABLED', True, raising=False)
    real_gate(env, monkeypatch)
    async with setup(env) as (engine, sessions):
        await prepare(env, sessions, root, monkeypatch)
        async with csrf_client(env.app) as client:
            async def unavailable():
                response = await client.get('/health/ready')
                assert response.status_code == 503
                assert set(response.json()) == {'status', 'request_id'}
                assert response.json()['status'] == 'not_ready'
                assert (await client.get('/health')).json() == {'status': 'ok'}
            assert (await client.get('/health/ready')).status_code == 200
            async with engine.connect() as conn:
                await conn.execute(text('ALTER TABLE orders RENAME COLUMN recipient_name TO isolated_hidden_recipient'))
            try:
                await unavailable()
            finally:
                async with engine.connect() as conn:
                    await conn.execute(text('ALTER TABLE orders RENAME COLUMN isolated_hidden_recipient TO recipient_name'))
            async with engine.connect() as conn:
                await conn.execute(text('ALTER TABLE maintenance_operations ENGINE=MyISAM'))
            try:
                await unavailable()
            finally:
                async with engine.connect() as conn:
                    await conn.execute(text('ALTER TABLE maintenance_operations ENGINE=InnoDB'))
            with monkeypatch.context() as patch:
                patch.setattr(settings, 'IMAGE_ROOT', str(root / 'missing-local-root'))
                await unavailable()
            # Real TCP refusal, not an injected SQL/ready return value. Never
            # stop the shared server or touch another test's database.
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                closed_port = sock.getsockname()[1]
            failed = create_async_engine(engine.url.set(port=closed_port), connect_args={'connect_timeout': 1})
            failed_sessions = async_sessionmaker(failed)
            async def failed_db():
                async with failed_sessions() as db:
                    yield db
            original = env.app.dependency_overrides[env.get_db]
            env.app.dependency_overrides[env.get_db] = failed_db
            try:
                await unavailable()
            finally:
                env.app.dependency_overrides[env.get_db] = original
                await failed.dispose()
            assert (await client.get('/health/ready')).status_code == 200
            assert list(root.iterdir()) == []
            async with sessions() as db:
                assert (await db.execute(text('SELECT COUNT(*) FROM orders'))).scalar_one() == 0
                assert (await db.execute(text('SELECT COUNT(*) FROM audit_logs'))).scalar_one() == 0
