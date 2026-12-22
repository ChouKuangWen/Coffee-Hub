"""Real isolated MySQL read authorization, history and fail-closed auditing."""
import asyncio
import os
from datetime import datetime
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, func, event, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from tests.unit.test_account_permissions import isolated_app, csrf_client
from tests.integration.test_checkout_core_mysql import database


@pytest.mark.skipif(not os.getenv('COFFEEHUB_TEST_MYSQL_URL'), reason='No isolated MySQL configured')
def test_order_queries_mysql(isolated_app, monkeypatch):
    asyncio.run(scenario(isolated_app, monkeypatch))


async def scenario(env, monkeypatch):
    from app.models import Base, Roles, Users, Products, Orders, OrderItems
    from app.models.audit_log import AuditLog
    from app.models.order_cancellation import OrderCancellation
    from app.core.security import hash_password
    from app.services import order_query_service as service
    engine, sessions = await database('coffeehub_phase4_queries_')
    sql = []
    event.listen(engine.sync_engine, 'before_cursor_execute', lambda c, cur, statement, p, ctx, many: sql.append(statement))
    async def get_db():
        async with sessions() as db:
            yield db
    env.app.dependency_overrides[env.get_db] = get_db
    env.app.state.limiter.enabled = False
    def check(r, code=200):
        assert r.status_code == code, (r.status_code, r.text)
        return r.json() if r.content else None
    async def audit_count():
        async with sessions() as db:
            return (await db.execute(select(func.count()).select_from(AuditLog)
                .where(AuditLog.category == 'SENSITIVE_READ'))).scalar_one()
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add_all([Roles(role_id=i, name=n) for i, n in [(1, 'Admin'), (2, 'Seller'), (3, 'Customer')]])
            await db.flush()
            db.add_all([Users(user_id=i, username=n, email=n+'@example.com', role_id=r,
                password_hash=hash_password('fictional-test-only-password'), phone='0', address='Fictional')
                for i, n, r in [(1, 'admin', 1), (7, 'buyer', 3), (8, 'other', 3), (20, 's1', 2), (21, 's2', 2)]])
            await db.flush()
            db.add(Products(product_id=100, owner_id=20, name='Current renamed bean', price=Decimal('99'), stock=10))
            await db.flush()
            db.add_all([Orders(order_id=1, user_id=7, seller_id=20, buyer_username='saved buyer',
                status='待出貨', total=Decimal('12.50'), stock_deducted=True,
                checkout_fingerprint_version='canonical-v1:key-01', recipient_name='Fictional Recipient',
                recipient_phone='extension 1', recipient_address='Fictional receipt address'),
                Orders(order_id=2, user_id=7, seller_id=None, buyer_username=None,
                    status='待出貨', total=Decimal('42.50'), stock_deducted=True)])
            await db.flush()
            db.add_all([OrderItems(order_item_id=10, order_id=1, product_id=100,
                seller_id=20, product_name='Saved bean', price=Decimal('12.50'), quantity=1),
                OrderItems(order_item_id=20, order_id=2, seller_id=20, product_name=None,
                    price=Decimal('12.50'), quantity=1),
                OrderItems(order_item_id=21, order_id=2, seller_id=21, product_name='Other saved bean',
                    price=Decimal('30'), quantity=1)])
            await db.commit()
        async with csrf_client(env.app) as admin, csrf_client(env.app) as buyer, csrf_client(env.app) as other, csrf_client(env.app) as s1, csrf_client(env.app) as s2:
            for client, name in [(admin, 'admin'), (buyer, 'buyer'), (other, 'other'), (s1, 's1'), (s2, 's2')]:
                check(await client.post('/auth/admin/login' if name == 'admin' else '/auth/login',
                    data={'username':name+'@example.com', 'password':'fictional-test-only-password'}))
            sql.clear()
            page = check(await buyer.get('/orders/user/7?page=1&limit=1'))
            assert page['total'] == 2 and len(page['items']) == 1 and page['items'][0]['order_id'] == 2
            assert page['items'][0]['buyer_username'] is None
            assert all('recipient' not in str(row) for row in page['items'])
            order_selects = [x for x in sql if x.startswith('SELECT orders.')]
            assert order_selects and all('recipient_' not in x for x in order_selects)
            assert len(check(await buyer.get('/orders/user/7?page=2&limit=1'))['items']) == 1
            assert check(await buyer.get('/orders/user/7?page=3&limit=1'))['items'] == []
            for client, url, status in [(other, '/orders/user/7', 404), (admin, '/orders/user/7', 403),
                (buyer, '/orders/all', 403), (buyer, '/orders/seller', 403),
                (other, '/orders/1', 404), (s2, '/orders/1?sales=true', 404),
                (admin, '/orders/1?sales=true', 403)]:
                check(await client.get(url), status)
            assert check(await admin.get('/orders/all'))['total'] == 2
            sales = check(await s1.get('/orders/seller'))['items']
            legacy = next(x for x in sales if x['order_id'] == 2)
            assert legacy['seller_total'] == '12.50' and len(legacy['items']) == 1
            assert 'total' not in legacy and 'recipient' not in legacy
            detail = check(await buyer.get('/orders/1'))
            assert detail['buyer_username'] == 'saved buyer'
            assert detail['items'][0]['product_name'] == 'Saved bean' and detail['items'][0]['price'] == '12.50'
            assert 'replayed' not in detail and 'user' not in detail
            before = await audit_count()
            sql.clear()
            detail = check(await s1.get('/orders/1?sales=true'))
            assert detail['recipient']['phone'] == 'extension 1'
            assert await audit_count() == before+1
            assert not any('JOIN products' in x or 'JOIN users' in x for x in sql)
            async with sessions() as db:
                log = (await db.execute(select(AuditLog).where(AuditLog.category == 'SENSITIVE_READ')
                    .order_by(AuditLog.id.desc()).limit(1))).scalar_one()
                assert log.user_id == 20 and log.target_id == '1' and log.retention_class == 'SENSITIVE_READ'
                assert log.expires_at.year == log.created_at.year+1
                assert 'Fictional' not in str(log.after_data)
            for client, path in [(s1, '/orders/1?sales=true'), (admin, '/orders/1')]:
                for boundary in ('insert', 'flush', 'commit', 'connection'):
                    before = await audit_count()
                    with monkeypatch.context() as patch:
                        original = service.record_required_action
                        if boundary == 'commit':
                            patch.setattr(AsyncSession, 'commit', AsyncMock(side_effect=RuntimeError('private commit failure')))
                        else:
                            async def fail_audit(db, *args, **kwargs):
                                if boundary == 'insert':
                                    # Real MySQL NOT NULL violation, not a mocked INSERT.
                                    await db.execute(text("INSERT INTO audit_logs(category,action) VALUES(NULL,'READ')"))
                                await original(db, *args, **kwargs)
                                if boundary == 'connection':
                                    connection_id = (await db.execute(text('SELECT CONNECTION_ID()'))).scalar_one()
                                    assert (await db.execute(text('SELECT DATABASE()'))).scalar_one() == engine.url.database
                                    # Kill only this request's connection in the
                                    # already verified isolated datadir/database.
                                    async with sessions() as killer:
                                        await killer.execute(text(f'KILL CONNECTION {int(connection_id)}'))
                                    return
                                raise RuntimeError('private audit failure')
                            patch.setattr(service, 'record_required_action', fail_audit)
                        r = await client.get(path)
                        assert check(r, 503)['code'] == 'AUDIT_UNAVAILABLE'
                        assert 'Fictional' not in r.text and 'private' not in r.text
                    assert await audit_count() == before

            # Changing state after DTO preparation must wait for the locked
            # read/audit transaction; the next read sees the terminal mask.
            entered, release, updater_ready = asyncio.Event(), asyncio.Event(), asyncio.Event()
            connection_ids = {}
            original = service.record_required_action
            async def pause_audit(db, *args, **kwargs):
                connection_ids['reader'] = (await db.execute(text('SELECT CONNECTION_ID()'))).scalar_one()
                entered.set()
                await asyncio.wait_for(release.wait(), 10)
                await original(db, *args, **kwargs)
            async def complete_fixture():
                async with sessions() as db:
                    connection_ids['updater'] = (await db.execute(text('SELECT CONNECTION_ID()'))).scalar_one()
                    updater_ready.set()
                    await db.execute(update(Orders).where(Orders.order_id == 1).values(status='已完成'))
                    await db.commit()
            with monkeypatch.context() as patch:
                patch.setattr(service, 'record_required_action', pause_audit)
                read_task = asyncio.create_task(s1.get('/orders/1?sales=true'))
                update_task = None
                try:
                    await asyncio.wait_for(entered.wait(), 10)
                    update_task = asyncio.create_task(complete_fixture())
                    await asyncio.wait_for(updater_ready.wait(), 10)
                    for _ in range(100):
                        async with sessions() as observer:
                            blocked = (await observer.execute(text('''SELECT COUNT(*) FROM performance_schema.data_lock_waits w
                                JOIN information_schema.innodb_trx r ON r.trx_id=w.REQUESTING_ENGINE_TRANSACTION_ID
                                JOIN information_schema.innodb_trx b ON b.trx_id=w.BLOCKING_ENGINE_TRANSACTION_ID
                                WHERE r.trx_mysql_thread_id=:updater AND b.trx_mysql_thread_id=:reader'''), connection_ids)).scalar_one()
                        if blocked: break
                        await asyncio.sleep(.02)
                    assert blocked and not update_task.done()
                finally:
                    release.set()
                    read_response = await read_task
                    if update_task is not None: await update_task
                assert check(read_response)['recipient_masked'] is False
            assert check(await s1.get('/orders/1?sales=true'))['recipient_masked'] is True
            async with sessions() as db:
                await db.execute(update(Orders).where(Orders.order_id == 1).values(status='待出貨'))
                await db.commit()

            # Disable after initial Cookie authentication but before the service
            # actor lock. A cached authenticated ORM user must not authorize it.
            entered, release = asyncio.Event(), asyncio.Event()
            original_lock = service.lock_actor
            async def pause_actor(*args, **kwargs):
                entered.set()
                await asyncio.wait_for(release.wait(), 10)
                return await original_lock(*args, **kwargs)
            before = await audit_count()
            with monkeypatch.context() as patch:
                patch.setattr(service, 'lock_actor', pause_actor)
                pending_read = asyncio.create_task(s1.get('/orders/1?sales=true'))
                try:
                    await asyncio.wait_for(entered.wait(), 10)
                    check(await admin.patch('/users/20/activation', json={'is_active': False}))
                finally:
                    release.set()
                    denied = await pending_read
                check(denied, 401)
                assert 'Fictional' not in denied.text
            assert await audit_count() == before
            check(await admin.patch('/users/20/activation', json={'is_active': True}))
            check(await s1.get('/orders/1?sales=true'), 401)
            check(await s1.post('/auth/login', data={'username':'s1@example.com', 'password':'fictional-test-only-password'}))
            assert check(await s1.get('/orders/2?sales=true'))['seller_total'] == '12.50'
            assert check(await s2.get('/orders/2?sales=true'))['seller_total'] == '30.00'
            check(await s1.get('/order_items/21'), 404)
            assert len(check(await s1.get('/order_items/by_order/2?sales=true'))['items']) == 1
            assert check(await buyer.get('/order_items/10'))['product_name'] == 'Saved bean'
            check(await other.get('/order_items/10'), 404)
            check(await buyer.get('/order_items/'), 403)
            all_lines = check(await admin.get('/order_items/'))
            assert len(all_lines) == 3 and all('order_id' not in x and 'product' not in x for x in all_lines)
            for status in ('已完成', '已取消'):
                async with sessions() as db:
                    row = await db.get(Orders, 1); row.status = status; row.terminal_at = None
                    await db.commit()
                masked = check(await s1.get('/orders/1?sales=true'))
                assert masked['recipient_masked'] and masked['recipient']['phone'] == '***'
                assert masked['allowed_actions'] == []
            async with sessions() as db:
                row = await db.get(Orders, 1); row.terminal_at = datetime(2000, 1, 1)
                await db.commit()
            for client, url in [(buyer, '/orders/1'), (admin, '/orders/1'), (s1, '/orders/1?sales=true')]:
                expired = check(await client.get(url))
                assert expired['recipient_state'] == 'expired' and expired['recipient'] is None
            async with sessions() as db:
                row = await db.get(Orders, 1)
                assert row.recipient_phone == 'extension 1' and row.recipient_cleared_at is None
                row.recipient_cleared_at = datetime.now(); await db.commit()
            assert check(await buyer.get('/orders/1'))['recipient_state'] == 'cleared'
            assert check(await buyer.get('/orders/2'))['recipient_state'] == 'missing'
            for change in ('version', 'role', 'inactive'):
                # Each case starts with independently valid credentials; a
                # previous version failure must not mask the later role checks.
                async with sessions() as db:
                    actor = await db.get(Users, 8)
                    actor.token_version = 0; actor.role_id = 3; actor.is_active = True
                    await db.commit()
                check(await other.post('/auth/login', data={'username':'other@example.com',
                    'password':'fictional-test-only-password'}))
                async with sessions() as db:
                    actor = await db.get(Users, 8)
                    if change == 'version': actor.token_version += 1
                    elif change == 'role': actor.role_id = 2
                    else: actor.is_active = False
                    await db.commit()
                check(await other.get('/orders/user/8'), 401)
            await buyer.post('/auth/logout')
            check(await buyer.get('/orders/user/7'), 401)
            # Commit another order between COUNT and page retrieval. Both must
            # use one consistent read view, rather than mix snapshot/current reads.
            original_execute = AsyncSession.execute
            injected = False
            async def insert_after_count(db, statement, *args, **kwargs):
                nonlocal injected
                result = await original_execute(db, statement, *args, **kwargs)
                if not injected and str(statement).startswith('SELECT count(') and 'FROM orders' in str(statement):
                    injected = True
                    async with sessions() as concurrent:
                        concurrent.add(Orders(order_id=900, user_id=8, status='待出貨', total=Decimal('1.00')))
                        await concurrent.commit()
                return result
            with monkeypatch.context() as patch:
                patch.setattr(AsyncSession, 'execute', insert_after_count)
                page = check(await admin.get('/orders/all?limit=100'))
            assert injected
            assert page['total'] == len(page['items']) == 2
            assert 900 not in [x['order_id'] for x in page['items']]
    finally:
        env.app.dependency_overrides.clear()
        env.app.state.limiter.enabled = True
        await engine.dispose()
