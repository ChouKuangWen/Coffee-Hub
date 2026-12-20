"""Real MySQL cart isolation/concurrency; creates only fresh isolated databases."""
import asyncio
import os
from pathlib import Path
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select,text,func
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker,AsyncSession
from tests.unit.test_account_permissions import isolated_app,csrf_client


@pytest.mark.skipif(not os.getenv('COFFEEHUB_TEST_MYSQL_URL'),reason='No isolated MySQL configured')
def test_cart_phase2_mysql(isolated_app,monkeypatch):
    asyncio.run(scenario(isolated_app,monkeypatch))


async def scenario(env,monkeypatch):
    from app.models.base import Base
    from app.models.users import Users
    from app.models.roles import Roles
    from app.models.products import Products
    from app.models.cart_item import CartItem
    from app.models.orders import Orders
    from app.core.security import hash_password
    from app.services import cart_service
    url=make_url(os.environ['COFFEEHUB_TEST_MYSQL_URL'])
    expected=Path(os.environ['COFFEEHUB_TEST_MYSQL_DATADIR']).resolve()
    assert url.host in ('127.0.0.1','localhost') and url.port not in (None,3306,3307)
    assert expected.name.startswith('coffeehub-batch3-')
    bootstrap=create_async_engine(url.set(database=None))
    name='coffeehub_cart_phase2_'+uuid4().hex
    try:
        async with bootstrap.begin() as conn:
            assert Path((await conn.execute(text('SELECT @@datadir'))).scalar_one()).resolve()==expected
            await conn.execute(text(f'CREATE DATABASE `{name}` CHARACTER SET utf8mb4'))
    finally:
        await bootstrap.dispose()
    engine=create_async_engine(url.set(database=name))
    sessions=async_sessionmaker(engine,expire_on_commit=False)
    async def get_db():
        async with sessions() as db:
            yield db
    env.app.dependency_overrides[env.get_db]=get_db
    env.app.state.limiter.enabled=False
    def check(response,status=200):
        assert response.status_code==status,(response.status_code,response.text)
        return response.json() if status!=204 else None
    async def quantity(user,pid):
        async with sessions() as db:
            return (await db.execute(select(CartItem.quantity).where(CartItem.user_id==user,CartItem.product_id==pid))).scalar_one()
    async def race(*operations):
        start=asyncio.Event()
        async def run(operation):
            await start.wait()
            return await operation()
        tasks=[asyncio.create_task(run(operation)) for operation in operations]
        start.set()
        return await asyncio.gather(*tasks)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            unique_columns=(await conn.execute(text("SELECT COLUMN_NAME FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='cart_items' "
                "AND INDEX_NAME='unique_user_product' AND NON_UNIQUE=0 ORDER BY SEQ_IN_INDEX"))).scalars().all()
            assert unique_columns==['user_id','product_id']
        async with sessions() as db:
            db.add_all([Roles(role_id=i,name=n) for i,n in [(1,'Admin'),(2,'Seller'),(3,'Customer')]])
            await db.flush()
            db.add_all([Users(user_id=i,username=n,email=f'{n}@example.com',phone='0',address='fictional',
                role_id=r,password_hash=hash_password('test-only-value'))
                for i,n,r in [(1,'admin',1),(2,'seller',2),(3,'other',2),(4,'buyer',3),(5,'buyer2',3)]])
            await db.commit()
        async with csrf_client(env.app) as admin,csrf_client(env.app) as seller,csrf_client(env.app) as other,csrf_client(env.app) as a,csrf_client(env.app) as b:
            for c,n in [(admin,'admin'),(seller,'seller'),(other,'other'),(a,'buyer'),(b,'buyer2')]:
                check(await c.post('/auth/admin/login' if n=='admin' else '/auth/login',
                    data={'username':f'{n}@example.com','password':'test-only-value'}))
            p1=check(await seller.post('/products/',json={'name':'one','price':'12.50','stock':100}),201)['product_id']
            p2=check(await other.post('/products/',json={'name':'two','price':'20.00','stock':200}),201)['product_id']
            assert check(await seller.post('/cart',json={'product_id':p1}),403)['code']=='SELF_PURCHASE_FORBIDDEN'
            check(await seller.post('/cart',json={'product_id':p2}),201)
            check(await admin.get('/cart'),403)
            check(await a.get('/cart?user_id=5'),422)
            first=check(await a.post('/cart',json={'product_id':p1,'quantity':1}),201)
            second=check(await b.post('/cart',json={'product_id':p1,'quantity':9}),201)
            aid,bid=first['cart_item_id'],second['cart_item_id']
            assert [item['cart_item_id'] for item in check(await a.get('/cart'))['items']]==[aid]
            check(await a.patch(f'/cart/{bid}',json={'quantity':1}),404)
            check(await a.delete(f'/cart/{bid}'),404)
            check(await a.post('/cart',json={'product_id':p1,'quantity':101}),409)
            assert await quantity(4,p1)==1 and await quantity(5,p1)==9
            results=await race(lambda:a.post('/cart',json={'product_id':p1,'quantity':2}),
                               lambda:a.post('/cart',json={'product_id':p1,'quantity':3}))
            for response in results:check(response,201)
            assert await quantity(4,p1)==6
            # Also race insertion of a previously absent (user,product) pair.
            results=await race(lambda:a.post('/cart',json={'product_id':p2,'quantity':1}),
                               lambda:a.post('/cart',json={'product_id':p2,'quantity':2}))
            for response in results:check(response,201)
            assert await quantity(4,p2)==3
            results=await race(lambda:a.patch(f'/cart/{aid}',json={'quantity':4}),
                               lambda:a.post('/cart',json={'product_id':p1,'quantity':2}))
            check(results[0]);check(results[1],201)
            assert await quantity(4,p1) in (4,6)
            # PATCH and DELETE serialize on the buyer row. A deleted item may
            # not be recreated by PATCH, regardless of which operation wins.
            results=await race(lambda:b.patch(f'/cart/{bid}',json={'quantity':4}),
                               lambda:b.delete(f'/cart/{bid}'))
            assert results[0].status_code in (200,404)
            check(results[1],204)
            async with sessions() as db:
                assert (await db.execute(select(func.count()).select_from(CartItem).where(
                    CartItem.user_id==5,CartItem.product_id==p1))).scalar_one()==0
            # Authentication establishes a repeatable-read snapshot before the
            # Service takes its buyer lock. A later GET must still read current
            # cart quantities and must not expose a newly downlisted image.
            entered,proceed=asyncio.Event(),asyncio.Event()
            original_lock=cart_service._lock_buyer
            async def paused_read_lock(db,request,user):
                if request.method == 'GET':
                    entered.set()
                    await proceed.wait()
                return await original_lock(db,request,user)
            with monkeypatch.context() as patch:
                patch.setattr(cart_service,'_lock_buyer',paused_read_lock)
                pending=asyncio.create_task(a.get('/cart'))
                await asyncio.wait_for(entered.wait(),5)
                check(await a.patch(f'/cart/{aid}',json={'quantity':7}))
                check(await seller.patch(f'/products/{p1}',json={'is_active':False}))
                proceed.set()
                current=next(row for row in check(await asyncio.wait_for(pending,5))['items'] if row['product_id']==p1)
                assert current['quantity']==7
                assert current['checkout_eligible'] is False
                assert current['product']['is_active'] is False and current['product']['main_image'] is None
            # Downlisting races both add and final-quantity update; successful
            # writes may linearize before downlisting, never after its lock.
            for operation in (lambda:a.post('/cart',json={'product_id':p1,'quantity':1}),
                              lambda:a.patch(f'/cart/{aid}',json={'quantity':1})):
                check(await seller.patch(f'/products/{p1}',json={'is_active':True}))
                results=await race(operation,lambda:seller.patch(f'/products/{p1}',json={'is_active':False}))
                assert results[0].status_code in (200,201,404)
                check(results[1])
                check(await a.post('/cart',json={'product_id':p1}),404)
                check(await a.patch(f'/cart/{aid}',json={'quantity':1}),404)
            data=check(await a.get('/cart'))
            hidden=next(item for item in data['items'] if item['product_id']==p1)
            assert hidden['checkout_eligible'] is False and hidden['product']['main_image'] is None
            assert data['total']==2
            check(await a.delete(f'/cart/{aid}'),204)
            assert [item['product_id'] for item in check(await a.get('/cart'))['items']]==[p2]
            # GET preserves a legacy self item; DELETE can remove it without
            # requiring the product to become active or eligible first.
            async with sessions() as db:
                legacy=CartItem(user_id=2,product_id=p1,quantity=1)
                db.add(legacy);await db.commit();legacy_id=legacy.cart_item_id
            data=check(await seller.get('/cart'))
            assert next(row for row in data['items'] if row['cart_item_id']==legacy_id)['checkout_eligible'] is False
            check(await seller.delete(f'/cart/{legacy_id}'),204)
            remaining=check(await a.get('/cart'))['items'][0]
            # Flush succeeded but DTO production fails: quantity is rolled back.
            with monkeypatch.context() as patch:
                patch.setattr(cart_service,'_view',lambda *args: (_ for _ in ()).throw(RuntimeError('injected failure')))
                check(await a.patch(f"/cart/{remaining['cart_item_id']}",json={'quantity':7}),503)
            assert await quantity(4,p2)==3
            # Stock is changed by the Seller after authentication but before
            # the cart's product lock. Both POST and PATCH must see that value.
            original_product=cart_service._product
            for method in ('POST','PATCH'):
                check(await other.patch(f'/products/{p2}',json={'stock':200}))
                entered,proceed=asyncio.Event(),asyncio.Event()
                async def paused_product(*args):
                    entered.set()
                    await proceed.wait()
                    return await original_product(*args)
                with monkeypatch.context() as patch:
                    patch.setattr(cart_service,'_product',paused_product)
                    operation=(a.post('/cart',json={'product_id':p2,'quantity':1}) if method=='POST'
                               else a.patch(f"/cart/{remaining['cart_item_id']}",json={'quantity':4}))
                    pending=asyncio.create_task(operation)
                    await asyncio.wait_for(entered.wait(),5)
                    check(await other.patch(f'/products/{p2}',json={'stock':2}))
                    proceed.set()
                    assert check(await asyncio.wait_for(pending,5),409)['code']=='INSUFFICIENT_STOCK'
                assert await quantity(4,p2)==3
            check(await other.patch(f'/products/{p2}',json={'stock':200}))
            # Logout after dependency authorization must still prevent the
            # waiting cart write; role approval must do the same on a new sid.
            for revoke in ('logout','role'):
                if revoke=='role':
                    check(await b.post('/auth/login',data={'username':'buyer2@example.com','password':'test-only-value'}))
                    application=check(await b.post('/users/seller-applications'),201)
                entered,proceed=asyncio.Event(),asyncio.Event()
                async def paused_buyer(db,request,user):
                    entered.set()
                    await proceed.wait()
                    return await original_lock(db,request,user)
                with monkeypatch.context() as patch:
                    patch.setattr(cart_service,'_lock_buyer',paused_buyer)
                    pending=asyncio.create_task(b.post('/cart',json={'product_id':p2,'quantity':1}))
                    await asyncio.wait_for(entered.wait(),5)
                    if revoke=='logout':
                        check(await b.post('/auth/logout'))
                    else:
                        check(await admin.patch(f"/users/seller-applications/{application['application_id']}",json={'decision':'approved'}))
                    proceed.set()
                    check(await asyncio.wait_for(pending,5),401)
                async with sessions() as db:
                    assert (await db.execute(select(func.count()).select_from(CartItem).where(
                        CartItem.user_id==5))).scalar_one()==0
            # Commit is unavailable: both update and deletion must remain absent.
            with monkeypatch.context() as patch:
                patch.setattr(AsyncSession,'commit',AsyncMock(side_effect=RuntimeError('commit unavailable')))
                check(await a.patch(f"/cart/{remaining['cart_item_id']}",json={'quantity':8}),503)
                check(await a.delete(f"/cart/{remaining['cart_item_id']}"),503)
            assert await quantity(4,p2)==3
            # The Cookie passed dependency checks, then deactivation commits
            # before the Service obtains its buyer lock. It must revalidate.
            entered,proceed=asyncio.Event(),asyncio.Event()
            original_lock=cart_service._lock_buyer
            async def paused_lock(db,request,user):
                entered.set()
                await proceed.wait()
                return await original_lock(db,request,user)
            with monkeypatch.context() as patch:
                patch.setattr(cart_service,'_lock_buyer',paused_lock)
                pending=asyncio.create_task(a.post('/cart',json={'product_id':p2,'quantity':1}))
                await asyncio.wait_for(entered.wait(),5)
                check(await admin.patch('/users/4/activation',json={'is_active':False}))
                proceed.set()
                check(await asyncio.wait_for(pending,5),401)
            assert await quantity(4,p2)==3
            check(await a.get('/cart'),401)
            check(await a.post('/cart',json={'product_id':p2}),401)
            check(await admin.patch('/users/4/activation',json={'is_active':True}))
            check(await a.get('/cart'),401)
            async with sessions() as db:
                assert (await db.get(Products,p1)).stock==100
                assert (await db.get(Products,p2)).stock==200
                assert (await db.execute(select(func.count()).select_from(Orders))).scalar_one()==0
                duplicates=(await db.execute(text('SELECT user_id,product_id,COUNT(*) FROM cart_items '
                    'GROUP BY user_id,product_id HAVING COUNT(*)>1'))).all()
                assert duplicates==[]
            print('PASS cart isolation / concurrent insert-add-update / downlisting race / rollback / no stock or order changes')
    finally:
        env.app.dependency_overrides.clear()
        env.app.state.limiter.enabled=True
        await engine.dispose()
