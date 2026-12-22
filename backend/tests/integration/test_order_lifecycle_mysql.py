"""Batch 4 必要整合：專用 loopback MySQL、獨立新 schema，不讀正式設定。"""
import asyncio
import os
import re
from pathlib import Path
from uuid import uuid4
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from tests.unit.test_account_permissions import isolated_app, csrf_client


@pytest.mark.skipif(not os.getenv("COFFEEHUB_TEST_MYSQL_URL"), reason="未指定獨立測試 MySQL")
def test_order_lifecycle_predecessor_migration_mysql(isolated_app, monkeypatch):
    # Current lifecycle contracts are exercised in test_cancellation_mysql.py.
    # Preserve the historical migration 003 compatibility assertions here.
    asyncio.run(_scenario(isolated_app, monkeypatch))


async def _scenario(env, monkeypatch):
    from app.models.users import Users
    from app.models.roles import Roles
    from app.models.products import Products
    from app.models.orders import Orders
    from app.models.order_items import OrderItems
    from app.models.order_cancellation import OrderCancellation
    from app.models.audit_log import AuditLog
    from app.core.security import hash_password
    from app.services import order_service

    url = make_url(os.environ['COFFEEHUB_TEST_MYSQL_URL'])
    expected = Path(os.environ['COFFEEHUB_TEST_MYSQL_DATADIR'])
    assert url.host in ('localhost', '127.0.0.1') and url.port not in (None, 3306, 3307)
    assert expected.name.startswith(('coffeehub-batch3-', 'coffeehub-batch4-'))
    name = 'coffeehub_batch4_' + uuid4().hex
    bootstrap = create_async_engine(url.set(database=None))
    try:
        async with bootstrap.begin() as conn:
            assert Path((await conn.execute(text('SELECT @@datadir'))).scalar_one()).resolve() == expected.resolve()
            await conn.execute(text(f'CREATE DATABASE `{name}` CHARACTER SET utf8mb4'))
            await conn.execute(text(f'CREATE DATABASE `{name}_fresh` CHARACTER SET utf8mb4'))
    finally:
        await bootstrap.dispose()
    engine = create_async_engine(url.set(database=name))
    fresh = create_async_engine(url.set(database=name + '_fresh'))
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def get_db():
        async with sessions() as db:
            yield db

    env.app.dependency_overrides[env.get_db] = get_db
    env.app.state.limiter.enabled = False
    monkeypatch.setattr(order_service.settings, 'APP_ENV', 'test', raising=False)
    monkeypatch.setattr(order_service.settings, 'ENABLE_SIMULATED_CHECKOUT', True, raising=False)
    monkeypatch.setattr(order_service.settings, 'CHECKOUT_HMAC_KEYS', {'canonical-v1:key-01':'isolated-checkout-test-key-32-bytes-long'}, raising=False)
    monkeypatch.setattr(order_service.settings, 'CHECKOUT_HMAC_ACTIVE_VERSION', 'canonical-v1:key-01', raising=False)
    try:
        async with engine.begin() as conn:
            for table in (Roles.__table__, Users.__table__, Products.__table__, AuditLog.__table__):
                await conn.run_sync(table.create)
            init = Path('../database/init.sql').read_text(encoding='utf-8')
            sql = '\n'.join(line for line in init.splitlines() if not line.lstrip().startswith('--'))
            # 重建的是本次全新空 schema 的舊版表結構，不執行 DROP DATABASE／USE。
            for statement in sql.split(';'):
                match = re.match(r'\s*CREATE TABLE\s+(?:IF NOT EXISTS\s+)?`?(\w+)', statement, re.I)
                if match and match[1] in {'orders', 'order_items'}:
                    old = re.sub(r'^\s*(?:stock_deducted|stock_returned_at|shipped_at)\s+[^\n]+\n', '\n', statement, flags=re.M)
                    await conn.execute(text(old))
        async with sessions() as db:
            db.add_all([Roles(role_id=i, name=n) for i, n in [(1, 'Admin'), (2, 'Seller'), (3, 'Customer')]])
            await db.flush()
            for i, n, role in [(1,'admin',1),(2,'s1',2),(3,'s2',2),(4,'a',3),(5,'b',3),(6,'admin2',1)]:
                db.add(Users(user_id=i, username=n, email=f'{n}@example.com', phone='0', address='test',
                             role_id=role, password_hash=hash_password('test-only-value')))
            await db.flush()
            db.add(Products(product_id=1, name='migration bean', price=10, stock=10, owner_id=2))
            await db.commit()
        async with engine.begin() as conn:
            await conn.execute(text("INSERT INTO orders(order_id,user_id,total,checkout_key,checkout_fingerprint) VALUES(1,4,10,NULL,NULL),(2,4,10,:k,:f),(3,4,10,:k2,:f)"),
                               {'k': str(uuid4()), 'k2': str(uuid4()), 'f': 'f' * 64})
            await conn.execute(text("INSERT INTO order_items(order_id,product_id,quantity,price,product_name,seller_id) VALUES(1,1,1,10,NULL,NULL),(2,1,1,10,'migration bean',2),(3,1,1,10,'migration bean',2)"))
            await conn.execute(text("INSERT INTO audit_logs(user_id,category,action,target_type,target_id,status) VALUES(4,'ORDER','SIMULATED_CREATE','ORDER','2','SUCCESS')"))
            for filename in ('001_account_lifecycle.sql', '002_simulated_checkout.sql', '003_order_lifecycle.sql'):
                script = Path('../database/migrations', filename).read_text(encoding='utf-8')
                script = '\n'.join(line for line in script.splitlines() if not line.lstrip().startswith('--'))
                for statement in script.split(';'):
                    if statement.strip():
                        await conn.execute(text(statement))
            assert (await conn.execute(text('SELECT stock_deducted FROM orders ORDER BY order_id'))).scalars().all() == [0, 1, 0]
            await conn.execute(text("UPDATE orders SET status='已取消',stock_returned_at='2026-01-01 00:00:00' WHERE order_id=2"))
            script = Path('../database/migrations/003_order_lifecycle.sql').read_text(encoding='utf-8')
            script = '\n'.join(line for line in script.splitlines() if not line.lstrip().startswith('--'))
            for statement in script.split(';'):
                if statement.strip():
                    await conn.execute(text(statement))
            assert str((await conn.execute(text('SELECT stock_returned_at FROM orders WHERE order_id=2'))).scalar_one()) == '2026-01-01 00:00:00'
            assert tuple((await conn.execute(text('SELECT product_name,seller_id,shipped_at FROM order_items WHERE order_id=1'))).one()) == (None, None, None)
            assert (await conn.execute(text("SELECT COUNT(*) FROM schema_migrations WHERE version='003_order_lifecycle'"))).scalar_one() == 1
            await conn.run_sync(Users.metadata.create_all)
        async with fresh.begin() as conn:
            for statement in sql.split(';'):
                match = re.match(r'\s*CREATE TABLE\s+(?:IF NOT EXISTS\s+)?`?(\w+)', statement, re.I)
                if match and match[1] in {'roles','users','products','orders','order_items','order_cancellations'}:
                    await conn.execute(text(statement))
        query = text("""SELECT TABLE_NAME,COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,COLUMN_DEFAULT,EXTRA
            FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE() AND
            ((TABLE_NAME='order_cancellations' AND COLUMN_NAME NOT IN ('closed_by','closed_at','closure_reason','pending_order_id')) OR (TABLE_NAME='orders' AND COLUMN_NAME IN ('stock_deducted','stock_returned_at'))
             OR (TABLE_NAME='order_items' AND COLUMN_NAME='shipped_at')) ORDER BY TABLE_NAME,COLUMN_NAME""")
        async with engine.connect() as old, fresh.connect() as new:
            assert (await old.execute(query)).all() == (await new.execute(query)).all()
        print('PASS migration 003 / trusted Batch 3 evidence / unknown history preserved / rerun / fresh-upgrade schema')

    finally:
        env.app.dependency_overrides.clear()
        env.app.state.limiter.enabled = True
        await fresh.dispose()
        await engine.dispose()
