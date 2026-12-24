"""Fresh InnoDB schemas only; no operating data, GCS or destructive bootstrap."""
import asyncio
from datetime import datetime, timedelta
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4
import pytest
from sqlalchemy import select, text, event
from sqlalchemy.ext.asyncio import AsyncSession
from tests.unit.test_account_permissions import isolated_app, csrf_client
from tests.integration.test_audit_retention_mysql import setup, login

pytestmark = pytest.mark.skipif(not os.getenv('COFFEEHUB_TEST_MYSQL_URL'), reason='No isolated MySQL configured')
AT = datetime(2026, 4, 1)


def request():
    return SimpleNamespace(state=SimpleNamespace(request_id=str(uuid4())))


async def seed(sessions, count=1):
    from app.models import Orders, Products, OrderItems, StockMovement, OrderCancellation
    async with sessions() as db:
        db.add(Products(product_id=10, owner_id=2, name='current bean', price=10, stock=8))
        await db.flush()
        ids = []
        for _ in range(count):
            row = Orders(user_id=3, seller_id=2, buyer_username='historical buyer',
                status='已取消', total=10, created_at=datetime(2025,12,1), terminal_at=datetime(2026,1,1),
                status_updated_at=datetime(2026,1,1), recipient_name='fictional name',
                recipient_phone='fictional phone', recipient_address='fictional address',
                checkout_fingerprint_version='canonical-v1:test', stock_deducted=True)
            db.add(row); await db.flush(); ids.append(row.order_id)
            line = OrderItems(order_id=row.order_id, product_id=10, seller_id=2,
                product_name='historical bean', price=10, quantity=1)
            db.add(line); await db.flush()
            for kind in ('DEDUCT', 'RETURN'):
                db.add(StockMovement(order_id=row.order_id, order_item_id=line.order_item_id,
                    product_id=10, quantity=1, kind=kind, actor_id=3, created_at=datetime(2026,1,1)))
            db.add(OrderCancellation(order_id=row.order_id, requested_by=3,
                reason='historical reason', status='approved', reviewed_by=2))
        await db.commit()
        return ids


async def state(sessions):
    async with sessions() as db:
        return {table: (await db.execute(text(f'SELECT * FROM {table} ORDER BY 1'))).all()
            for table in ('orders', 'order_items', 'stock_movements', 'products', 'order_cancellations', 'audit_logs')}


async def clean(sessions, **kwargs):
    from app.services.recipient_cleanup_service import cleanup_recipients
    async with sessions() as db:
        return await cleanup_recipients(db, request(), after_id=0, through_id=10000, at=AT, **kwargs)


def test_recipient_cleanup_history_boundaries_cursor_and_cli_mysql(isolated_app, monkeypatch):
    asyncio.run(history_scenario(isolated_app, monkeypatch))


async def history_scenario(env, monkeypatch):
    from app.models import Orders
    from app.services import order_query_service as query
    from app.services.recipient_cleanup_service import cleanup_recipients
    async with setup(env) as (engine, sessions):
        [oid] = await seed(sessions)
        before = await state(sessions)
        for at in (AT-timedelta(days=1), AT-timedelta(microseconds=1)):
            async with sessions() as db:
                out = await cleanup_recipients(db, request(), after_id=0, through_id=10000, dry_run=False, at=at)
                assert out['cleared'] == 0
        assert await state(sessions) == before
        assert (await clean(sessions))['candidates'] == 1
        assert await state(sessions) == before
        # Every role sees expired without any GET cleanup write, even when an
        # injected Audit failure prevents the maintenance from committing.
        monkeypatch.setattr(query, 'now', lambda: AT)
        async with csrf_client(env.app) as buyer, csrf_client(env.app) as seller, csrf_client(env.app) as admin:
            await login(buyer, 3); await login(seller, 2); await login(admin)
            for client, path in ((buyer, f'/orders/{oid}'), (seller, f'/orders/{oid}?sales=true'), (admin, f'/orders/{oid}')):
                response = await client.get(path)
                assert response.status_code == 200, response.text
                assert response.json()['recipient_state'] == 'expired' and response.json()['recipient'] is None
            async with sessions() as db:
                row = await db.get(Orders, oid)
                assert row.recipient_name and row.recipient_cleared_at is None
        # Execute the actual CLI runner, default dry-run and explicit apply.
        spec = importlib.util.spec_from_file_location('cleanup_cli_mysql', Path('scripts/cleanup_recipients.py'))
        cli = importlib.util.module_from_spec(spec); spec.loader.exec_module(cli)
        monkeypatch.setenv('APP_ENV', 'test')
        monkeypatch.setenv('RECIPIENT_CLEANUP_DATABASE_URL', engine.url.render_as_string(hide_password=False))
        async with sessions() as db:
            server_uuid, datadir = (await db.execute(text('SELECT @@server_uuid, @@datadir'))).one()
        approved = dict(environment='test', database=engine.url.database, server_uuid=server_uuid,
                        datadir=datadir, through_id=10000)
        monkeypatch.setenv('RECIPIENT_CLEANUP_APPROVED_SCOPE', json.dumps(approved))
        monkeypatch.setenv('RECIPIENT_CLEANUP_ENABLED', 'true')
        args = SimpleNamespace(environment='test', database=engine.url.database, after_id=0,
            through_id=10000, limit=100, scan_limit=1000, operation_id=None, apply=False, confirm_database=None)
        assert (await cli.run(args))['cleared'] == 0
        args.apply, args.confirm_database = True, engine.url.database
        for fault in ('disabled', 'server', 'datadir', 'database'):
            with monkeypatch.context() as patch:
                if fault == 'disabled':
                    patch.setenv('RECIPIENT_CLEANUP_ENABLED', 'false')
                else:
                    wrong = approved | {dict(server='server_uuid', datadir='datadir', database='database')[fault]: 'wrong-target'}
                    patch.setenv('RECIPIENT_CLEANUP_APPROVED_SCOPE', json.dumps(wrong))
                with pytest.raises(ValueError):
                    await cli.run(args)
            async with sessions() as db:
                assert (await db.get(Orders, oid)).recipient_cleared_at is None
        # Controlled clock for the CLI's shared Service, without changing its DB.
        import app.services.recipient_cleanup_service as service
        original = service.cleanup_recipients
        async def controlled(*a, **kw):
            kw.setdefault('at', AT)
            return await original(*a, **kw)
        monkeypatch.setattr(service, 'cleanup_recipients', controlled)
        out = await cli.run(args)
        assert out['cleared'] == 1 and not out['has_more']
        after = await state(sessions)
        privacy_fields = {'recipient_name', 'recipient_phone', 'recipient_address', 'recipient_cleared_at'}
        assert ({k:v for k,v in before['orders'][0]._mapping.items() if k not in privacy_fields}
                == {k:v for k,v in after['orders'][0]._mapping.items() if k not in privacy_fields})
        for table in ('order_items', 'stock_movements', 'products', 'order_cancellations'):
            assert after[table] == before[table]
        async with sessions() as db:
            row = await db.get(Orders, oid)
            assert (row.recipient_name, row.recipient_phone, row.recipient_address) == (None, None, None)
            assert row.recipient_cleared_at == AT
            assert row.status_updated_at == row.terminal_at == datetime(2026,1,1)
            assert (row.buyer_username, row.status, row.total, row.seller_id) == ('historical buyer', '已取消', 10, 2)
        audit = [row for row in after['audit_logs'] if row.action == 'RECIPIENT_CLEANUP']
        assert len(audit) == 1 and audit[0].retention_class == 'HIGH_RISK'
        assert audit[0].expires_at.year == audit[0].created_at.year + 3
        assert 'fictional' not in str(audit)
        assert (await clean(sessions, dry_run=False))['cleared'] == 0
        # Bounded cursor progresses past invalid legacy rows, never fills in time.
        async with sessions() as db:
            invalid = [Orders(total=1, status='已完成', created_at=datetime(2025,1,1),
                recipient_name='fictional old') for _ in range(105)]
            db.add_all(invalid); await db.flush()
            due = Orders(total=1, status='已完成', created_at=datetime(2025,1,1), terminal_at=datetime(2026,1,1),
                recipient_name='fictional late', recipient_phone='0', recipient_address='fictional')
            db.add(due); await db.commit(); due_id = due.order_id
        async with sessions() as db:
            first = await original(db, request(), after_id=0, through_id=due_id, limit=1, scan_limit=100, dry_run=False, at=AT)
        assert first['scanned'] == 100 and first['cleared'] == 0 and first['has_more']
        assert all(entry['code'] == 'TERMINAL_TIME_REVIEW_REQUIRED' for entry in first['anomalies'])
        async with sessions() as db:
            second = await original(db, request(), after_id=first['next_after_id'], through_id=due_id,
                limit=1, scan_limit=100, dry_run=False, at=AT)
        assert second['cleared'] == 1
        async with sessions() as db:
            assert (await db.get(Orders, invalid[0].order_id)).terminal_at is None


@pytest.mark.parametrize('fault', ['update', 'insert', 'flush', 'commit', 'rollback', 'disconnect'])
def test_recipient_cleanup_atomic_failures_mysql(isolated_app, monkeypatch, fault):
    asyncio.run(fault_scenario(isolated_app, monkeypatch, fault))


async def fault_scenario(env, monkeypatch, fault):
    from app.services import recipient_cleanup_service as service
    from app.models.audit_log import AuditLog
    async with setup(env) as (engine, sessions):
        await seed(sessions, 2)
        before = await state(sessions)
        with monkeypatch.context() as patch:
            if fault == 'update':
                def fail_update(conn, cursor, statement, parameters, context, many):
                    if statement.startswith('UPDATE orders SET recipient_name='):
                        raise RuntimeError('private update failure')
                event.listen(engine.sync_engine, 'before_cursor_execute', fail_update)
            elif fault == 'disconnect':
                original = service.record_required_action
                async def kill_after_flush(db, *a, **kw):
                    await original(db, *a, **kw)
                    connection = (await db.execute(text('SELECT CONNECTION_ID()'))).scalar_one()
                    async with engine.connect() as killer:
                        await killer.execute(text(f'KILL CONNECTION {int(connection)}'))
                patch.setattr(service, 'record_required_action', kill_after_flush)
            elif fault == 'insert':
                async def invalid(db, *a, **kw):
                    db.add(AuditLog(category=None, action='RECIPIENT_CLEANUP')); await db.flush()
                patch.setattr(service, 'record_required_action', invalid)
            elif fault == 'flush':
                patch.setattr(service, 'record_required_action', AsyncMock(side_effect=RuntimeError('private error')))
            else:
                commit, rollback = AsyncSession.commit, AsyncSession.rollback
                async def fail_commit(db):
                    raise RuntimeError('private commit')
                patch.setattr(AsyncSession, 'commit', fail_commit)
                if fault == 'rollback':
                    async def fail_rollback(db):
                        raise RuntimeError('private rollback')
                    patch.setattr(AsyncSession, 'rollback', fail_rollback)
            try:
                with pytest.raises(service.RecipientCleanupFailed):
                    await clean(sessions, dry_run=False)
            finally:
                if fault == 'update':
                    event.remove(engine.sync_engine, 'before_cursor_execute', fail_update)
        assert await state(sessions) == before
        assert (await clean(sessions, dry_run=False))['cleared'] == 2


def test_recipient_cleanup_concurrency_and_lock_failures_mysql(isolated_app, monkeypatch):
    asyncio.run(race_scenario(isolated_app, monkeypatch))


def test_recipient_scan_cap_cleanup_cap_and_failed_resume_mysql(isolated_app, monkeypatch):
    asyncio.run(cursor_scenario(isolated_app, monkeypatch))


async def cursor_scenario(env, monkeypatch):
    from app.models import Orders
    from app.services import recipient_cleanup_service as service
    async with setup(env) as (engine, sessions):
        async with sessions() as db:
            protected = [Orders(total=1,status='已完成',created_at=datetime(2025,1,1),
                terminal_at=datetime(2026,1,1) if i % 2 else None, recipient_name='fictional',
                recipient_hold=bool(i % 2),recipient_hold_ref='approved' if i % 2 else None) for i in range(1000)]
            db.add_all(protected)
            due = [Orders(total=1,status='已完成',created_at=datetime(2025,1,1),
                terminal_at=datetime(2026,1,1),recipient_name='fictional') for _ in range(105)]
            db.add_all(due); await db.commit(); ceiling = due[-1].order_id
        async def page(after, dry=False):
            async with sessions() as db:
                return await service.cleanup_recipients(db, request(), after_id=after,
                    through_id=ceiling, dry_run=dry, at=AT)
        preview = await page(0, True)
        assert preview['scanned'] == 1000 and preview['next_after_id'] == 0 and preview['cleared'] == 0
        first = await page(0)
        assert first['scanned'] == 1000 and first['cleared'] == 0 and first['next_after_id'] == 1000
        # Concurrent insert does not extend the approved range or keep the run alive.
        async with sessions() as db:
            outside = Orders(total=1,status='已完成',created_at=datetime(2025,1,1),
                terminal_at=datetime(2026,1,1),recipient_name='fictional outside')
            db.add(outside); await db.commit(); outside_id = outside.order_id
        second = await page(first['next_after_id'])
        assert second['cleared'] == 100 and second['next_after_id'] == 1100 and second['has_more']
        before = await state(sessions)
        with monkeypatch.context() as patch:
            patch.setattr(service,'record_required_action',AsyncMock(side_effect=RuntimeError('controlled failure')))
            with pytest.raises(service.RecipientCleanupFailed): await page(second['next_after_id'])
        assert await state(sessions) == before
        last = await page(second['next_after_id'])
        assert last['cleared'] == 5 and last['next_after_id'] == ceiling and not last['has_more']
        async with sessions() as db:
            rows = (await db.execute(text('SELECT order_id,recipient_cleared_at FROM orders ORDER BY order_id'))).all()
            assert all(stamp is None for oid,stamp in rows if oid <= 1000 or oid == outside_id)
            assert all(stamp == AT for oid,stamp in rows if 1000 < oid <= ceiling)
        # Exercise real CLI cursor serialization/resumption, not just the helper.
        spec = importlib.util.spec_from_file_location('cleanup_cursor_cli', Path('scripts/cleanup_recipients.py'))
        cli = importlib.util.module_from_spec(spec); spec.loader.exec_module(cli)
        async with sessions() as db:
            server_uuid, datadir = (await db.execute(text('SELECT @@server_uuid, @@datadir'))).one()
        monkeypatch.setenv('APP_ENV', 'test')
        monkeypatch.setenv('RECIPIENT_CLEANUP_DATABASE_URL', engine.url.render_as_string(hide_password=False))
        monkeypatch.setenv('RECIPIENT_CLEANUP_ENABLED', 'true')
        monkeypatch.setenv('RECIPIENT_CLEANUP_APPROVED_SCOPE', json.dumps(dict(environment='test',
            database=engine.url.database, server_uuid=server_uuid, datadir=datadir, through_id=ceiling)))
        args = SimpleNamespace(environment='test',database=engine.url.database,through_id=ceiling,
            after_id=0,limit=1,scan_limit=10,operation_id=None,apply=False,confirm_database=None,cursor=None)
        before = await state(sessions)
        preview = await cli.run(args)
        assert preview['next_after_id'] == 0 and preview['preview_next_after_id'] == 10
        args.cursor = preview['resume_cursor']
        assert (await cli.run(args))['preview_next_after_id'] == 20
        args.apply, args.confirm_database = True, engine.url.database
        with pytest.raises(ValueError, match='CURSOR_MISMATCH'): await cli.run(args)
        args.cursor = None
        actual = await cli.run(args)
        args.cursor = actual['resume_cursor']
        resumed = await cli.run(args)
        assert actual['next_after_id'] == 10 and resumed['next_after_id'] == 20
        assert await state(sessions) == before


async def race_scenario(env, monkeypatch):
    from app.models import Orders
    from app.services import recipient_cleanup_service as service
    async with setup(env) as (engine, sessions):
        ids = await seed(sessions, 5)
        a, b = await asyncio.gather(clean(sessions, dry_run=False, limit=2), clean(sessions, dry_run=False, limit=3))
        assert a['cleared'] + b['cleared'] == 5
        async with sessions() as db:
            audits = (await db.execute(text("SELECT target_id FROM audit_logs WHERE action='RECIPIENT_CLEANUP'"))).scalars().all()
            assert len(audits) == len(set(audits)) == 5
            # New isolated rows for hold/state and InnoDB lock errors.
            rows = [Orders(total=1, status='已完成', created_at=datetime(2025,1,1), terminal_at=datetime(2026,1,1),
                recipient_name='fictional', recipient_phone='0', recipient_address='fictional') for _ in range(2)]
            db.add_all(rows); await db.commit(); rids = [r.order_id for r in rows]
        async def wait_blocker(blocker_id):
            for _ in range(200):
                async with sessions() as observer:
                    found = (await observer.execute(text('SELECT COUNT(*) FROM performance_schema.data_lock_waits w '
                        'JOIN performance_schema.threads t ON t.THREAD_ID=w.BLOCKING_THREAD_ID '
                        'WHERE t.PROCESSLIST_ID=:id'), {'id': blocker_id})).scalar_one()
                if found: return
                await asyncio.sleep(.01)
            raise AssertionError('Expected real InnoDB row wait')
        for oid, assignment in ((rids[0], "recipient_hold=1,recipient_hold_ref='approved-test'"),
                                (rids[1], "status='已出貨'")):
            async with sessions() as blocker:
                blocker_id = (await blocker.execute(text('SELECT CONNECTION_ID()'))).scalar_one()
                await blocker.execute(select(Orders).where(Orders.order_id == oid).with_for_update())
                async def scoped_cleanup():
                    async with sessions() as db:
                        return await service.cleanup_recipients(db, request(), after_id=oid-1,
                            through_id=oid, dry_run=False, at=AT)
                task = asyncio.create_task(scoped_cleanup())
                await wait_blocker(blocker_id)
                await blocker.execute(text(f'UPDATE orders SET {assignment} WHERE order_id=:id'), {'id': oid})
                await blocker.commit(); await asyncio.wait_for(task, 10)
            async with sessions() as db:
                row = await db.get(Orders, oid)
                assert row.recipient_name == 'fictional' and row.recipient_cleared_at is None
        # Real unhold/cleanup wait: the current read sees the committed release,
        # but still uses the original terminal time rather than a new 90 days.
        async with sessions() as releaser:
            blocker_id = (await releaser.execute(text('SELECT CONNECTION_ID()'))).scalar_one()
            await releaser.execute(text('UPDATE orders SET recipient_hold=0,recipient_hold_ref=NULL WHERE order_id=:id'), {'id': rids[0]})
            task = asyncio.create_task(clean(sessions, dry_run=False))
            await wait_blocker(blocker_id)
            await releaser.commit()
            assert (await asyncio.wait_for(task, 10))['cleared'] == 1
        # A protected GET waits for in-flight cleanup and cannot return the old
        # recipient from its earlier authentication snapshot.
        async with sessions() as db:
            row = Orders(user_id=3,seller_id=2,total=1,status='已完成',created_at=datetime(2025,1,1),
                terminal_at=datetime(2026,1,1),recipient_name='fictional concurrent',
                recipient_phone='0',recipient_address='fictional')
            db.add(row); await db.commit(); read_id = row.order_id
        ready, proceed = asyncio.Event(), asyncio.Event()
        connection_id = []
        original = service.record_required_action
        async def paused_audit(db, *a, **kw):
            await original(db, *a, **kw)
            connection_id.append((await db.execute(text('SELECT CONNECTION_ID()'))).scalar_one())
            ready.set(); await proceed.wait()
        async with csrf_client(env.app) as buyer:
            await login(buyer, 3)
            with monkeypatch.context() as patch:
                patch.setattr(service, 'record_required_action', paused_audit)
                task = asyncio.create_task(clean(sessions, dry_run=False))
                await asyncio.wait_for(ready.wait(), 10)
                lookup = asyncio.create_task(buyer.get(f'/orders/{read_id}'))
                await wait_blocker(connection_id[0])
                proceed.set()
                assert (await asyncio.wait_for(task, 10))['cleared'] == 1
                response = await asyncio.wait_for(lookup, 10)
            assert response.status_code == 200, response.text
            assert response.json()['recipient_state'] == 'cleared' and response.json()['recipient'] is None
            assert 'fictional concurrent' not in response.text
        async with sessions() as db:
            row = Orders(total=1,status='已完成',created_at=datetime(2025,1,1),terminal_at=datetime(2026,1,1),
                recipient_name='fictional'); db.add(row); await db.commit(); timeout_id = row.order_id
        before = await state(sessions)
        errors = []
        def capture(context): errors.append(getattr(context.original_exception, 'args', (None,))[0])
        event.listen(engine.sync_engine, 'handle_error', capture)
        try:
            async with sessions() as blocker:
                await blocker.execute(select(Orders).where(Orders.order_id == timeout_id).with_for_update())
                async with sessions() as db:
                    await db.execute(text('SET SESSION innodb_lock_wait_timeout=1'))
                    with pytest.raises(service.RecipientCleanupFailed):
                        await service.cleanup_recipients(db, request(), after_id=timeout_id-1,
                            through_id=timeout_id, dry_run=False, at=AT)
                await blocker.rollback()
            assert 1205 in errors and await state(sessions) == before
            async with sessions() as db:
                ballast = [Orders(total=1,status='待出貨',created_at=datetime(2025,1,1)) for _ in range(25)]
                db.add_all(ballast); await db.flush()
                due = [Orders(total=1,status='已完成',created_at=datetime(2025,1,1),
                    terminal_at=datetime(2026,1,1),recipient_name='fictional') for _ in range(2)]
                db.add_all(due); await db.commit()
                low, high = [row.order_id for row in due]
                ballast_ids = [row.order_id for row in ballast]
            before = await state(sessions)
            async with sessions() as blocker:
                # Heavier test-only transaction makes cleanup the InnoDB victim.
                for oid in ballast_ids:
                    await blocker.execute(text('UPDATE orders SET recipient_hold=1 WHERE order_id=:id'), {'id':oid})
                await blocker.execute(select(Orders).where(Orders.order_id == high).with_for_update())
                blocker_id = (await blocker.execute(text('SELECT CONNECTION_ID()'))).scalar_one()
                async def cycle_cleanup():
                    async with sessions() as db:
                        return await service.cleanup_recipients(db, request(), after_id=low-1,
                            through_id=high, dry_run=False, at=AT)
                task = asyncio.create_task(cycle_cleanup())
                await wait_blocker(blocker_id)
                await blocker.execute(select(Orders).where(Orders.order_id == low).with_for_update())
                await blocker.rollback()
                with pytest.raises(service.RecipientCleanupFailed):
                    await asyncio.wait_for(task, 10)
            assert 1213 in errors and await state(sessions) == before
        finally:
            event.remove(engine.sync_engine, 'handle_error', capture)
