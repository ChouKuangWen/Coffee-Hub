"""商品 Batch 1：只在顯式指定的獨立 loopback MySQL 執行，不載入 .env。"""
import asyncio
import os
from pathlib import Path
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, text, func
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from tests.unit.test_account_permissions import isolated_app, csrf_client


@pytest.mark.skipif(not os.getenv('COFFEEHUB_TEST_MYSQL_URL'), reason='未指定獨立測試 MySQL')
def test_products_phase2_mysql(isolated_app, monkeypatch):
    asyncio.run(scenario(isolated_app, monkeypatch))


async def scenario(env, monkeypatch):
    from app.models.base import Base
    from app.models.users import Users
    from app.models.roles import Roles
    from app.models.products import Products
    from app.models.audit_log import AuditLog
    from app.models.orders import Orders
    from app.models.order_items import OrderItems
    from app.core.security import hash_password
    from app.services import product_service

    url = make_url(os.environ['COFFEEHUB_TEST_MYSQL_URL'])
    assert url.host in ('127.0.0.1', 'localhost') and url.port not in (None, 3306, 3307)
    expected = Path(os.environ['COFFEEHUB_TEST_MYSQL_DATADIR']).resolve()
    assert expected.name.startswith(('coffeehub-batch2-', 'coffeehub-batch3-'))
    database = 'coffeehub_products_phase2_' + uuid4().hex
    bootstrap = create_async_engine(url.set(database=None))
    try:
        async with bootstrap.begin() as conn:
            assert Path((await conn.execute(text('SELECT @@datadir'))).scalar_one()).resolve() == expected
            await conn.execute(text(f'CREATE DATABASE `{database}` CHARACTER SET utf8mb4'))
    finally:
        await bootstrap.dispose()
    engine = create_async_engine(url.set(database=database))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async def get_db():
        async with sessions() as session:
            yield session
    env.app.dependency_overrides[env.get_db] = get_db
    env.app.state.limiter.enabled = False
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add_all([Roles(role_id=i, name=n) for i, n in [(1, 'Admin'), (2, 'Seller'), (3, 'Customer')]])
            await db.flush()
            db.add_all([Users(user_id=i, username=name, email=f'{name}@example.com', phone='0', address='fictional',
                role_id=role, password_hash=hash_password('test-only-value'))
                for i, name, role in [(1, 'admin', 1), (2, 'seller', 2), (3, 'other', 2), (4, 'buyer', 3)]])
            await db.commit()
        def check(response, status=200):
            assert response.status_code == status, (response.status_code, response.text)
            return response.json() if status != 204 else None
        async with csrf_client(env.app) as admin, csrf_client(env.app) as seller, csrf_client(env.app) as other, csrf_client(env.app) as buyer, csrf_client(env.app) as visitor:
            for c, name in [(admin, 'admin'), (seller, 'seller'), (other, 'other'), (buyer, 'buyer')]:
                check(await c.post('/auth/admin/login' if name == 'admin' else '/auth/login',
                    data={'username': f'{name}@example.com', 'password': 'test-only-value'}))
            payload = {'name': 'test bean', 'price': '12.50', 'stock': 8, 'country': 'test'}
            check(await admin.post('/products/', json=payload), 403)
            check(await buyer.post('/products/', json=payload), 403)
            check(await seller.post('/products/', json={**payload, 'owner_id': 3}), 422)
            created = check(await seller.post('/products/', json=payload), 201)
            pid = created['product_id']
            assert created['owner_id'] == 2 and created['price'] == '12.50'
            assert 'owner_email' not in created
            check(await other.patch(f'/products/{pid}', json={'price': '20.00'}), 403)
            check(await buyer.get('/products/dashboard'), 403)
            assert check(await other.get('/products/dashboard'))['total'] == 0
            assert check(await seller.get('/products/dashboard'))['items'][0]['product_id'] == pid
            for field, value in [('price', '20.00'), ('name', 'forbidden'), ('stock', 20), ('description', 'forbidden')]:
                denied = check(await admin.patch(f'/products/{pid}', json={field: value}), 403)
                assert denied['code'] == 'PRODUCT_FIELD_FORBIDDEN'
            for bad in [{'stock': -1}, {'stock': True}, {'price': '1.001'}, {'country': 'x' * 101}]:
                check(await seller.patch(f'/products/{pid}', json=bad), 422)
            check(await seller.patch(f'/products/{pid}', json={'name': 'updated bean', 'price': '13.50', 'stock': 9}))
            # Simulate an intervening stock deduction; a name-only PATCH must retain it.
            async with sessions() as db:
                row = await db.get(Products, pid)
                row.stock = 8
                await db.commit()
            renamed = check(await seller.patch(f'/products/{pid}', json={'name': 'updated bean'}))
            assert renamed['stock'] == 8
            async with sessions() as db:
                assert (await db.get(Products, pid)).stock == 8
            check(await seller.patch(f'/products/{pid}', json={'stock': 9}))
            async with sessions() as db:
                db.add(Orders(order_id=1, user_id=4, total='13.50'))
                await db.flush()
                db.add(OrderItems(order_id=1, product_id=pid, product_name='historical bean', seller_id=2, price='12.50', quantity=1))
                await db.commit()
                before_events = (await db.execute(select(func.count()).select_from(AuditLog).where(AuditLog.category == 'PRODUCT'))).scalar_one()
            with monkeypatch.context() as patch:
                patch.setattr(product_service, 'record_required_action', AsyncMock(side_effect=RuntimeError('audit unavailable')))
                check(await seller.patch(f'/products/{pid}', json={'price': '99.00', 'stock': 100}), 500)
                check(await seller.post('/products/', json={**payload, 'name': 'must rollback'}), 500)
                check(await seller.delete(f'/products/{pid}'), 500)
            async with sessions() as db:
                row = await db.get(Products, pid)
                assert str(row.price) == '13.50' and row.stock == 9 and row.is_active
                assert (await db.execute(select(func.count()).select_from(Products))).scalar_one() == 1
                assert (await db.execute(select(func.count()).select_from(AuditLog).where(AuditLog.category == 'PRODUCT'))).scalar_one() == before_events
            listing = check(await visitor.get('/products'))
            assert listing['total'] == 1 and listing['limit'] == 25
            assert listing['items'][0]['name'] == 'updated bean'
            assert not {'owner_email', 'owner', 'sales_count'} & listing['items'][0].keys()
            check(await admin.patch(f'/products/{pid}', json={'is_active': False}))
            for c in [visitor, seller, admin]:
                check(await c.get(f'/products/{pid}'), 404)
            assert check(await visitor.get('/products'))['total'] == 0
            dashboard = check(await admin.get('/products/dashboard'))
            assert dashboard['items'][0]['is_active'] is False
            check(await seller.patch(f'/products/{pid}', json={'is_active': True}))
            check(await seller.delete(f'/products/{pid}'), 204)
            async with sessions() as db:
                history = (await db.execute(select(OrderItems).where(OrderItems.product_id == pid))).scalars().one()
                assert str(history.price) == '12.50' and history.product_name == 'historical bean'
                assert await db.get(Orders, 1) is not None
                assert await db.get(Products, pid) is not None
            check(await admin.patch('/users/2/activation', json={'is_active': False}))
            check(await other.patch(f'/products/{pid}', json={'is_active': True}), 403)
            check(await admin.patch(f'/products/{pid}', json={'is_active': True}), 409)
            check(await seller.patch(f'/products/{pid}', json={'stock': 2}), 401)
            async with sessions() as db:
                assert not (await db.get(Products, pid)).is_active
            check(await admin.patch('/users/2/activation', json={'is_active': True}))
            async with sessions() as db:
                assert not (await db.get(Products, pid)).is_active
            # Re-enable never restores the old Session.
            check(await seller.get('/products/dashboard'), 401)
            # MySQL can reorder equal timestamps depending on LIMIT; ties must use the PK.
            from datetime import datetime
            async with sessions() as db:
                ties = [Products(name=f'tie {i}', owner_id=3, price='10.00', stock=1,
                    country='ties', is_active=True, sales_count=5, created_at=datetime(2026, 1, 1)) for i in range(4)]
                db.add_all(ties)
                await db.commit()
                expected_ids = sorted([p.product_id for p in ties], reverse=True)
            for sales in [False, True]:
                ids = []
                for page_number in [1, 2]:
                    data = check(await visitor.get('/products', params={
                        'country': 'ties', 'page': page_number, 'limit': 2, 'sort_by_sales': sales}))
                    assert data['total'] == 4 and data['page'] == page_number
                    ids.extend(p['product_id'] for p in data['items'])
                assert ids == expected_ids
            management_ids = []
            for page_number in [1, 2]:
                data = check(await other.get('/products/dashboard', params={'page': page_number, 'limit': 2}))
                assert data['total'] == 4
                management_ids.extend(p['product_id'] for p in data['items'])
            assert management_ids == expected_ids
    finally:
        env.app.dependency_overrides.clear()
        env.app.state.limiter.enabled = True
        await engine.dispose()
