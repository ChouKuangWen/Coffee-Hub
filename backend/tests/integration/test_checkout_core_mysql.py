"""Real InnoDB only: explicit isolated datadir, fresh unique databases, no drops."""
import asyncio
import importlib.util
import os
import re
from pathlib import Path
from uuid import uuid4
from decimal import Decimal
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import select, text, func, event
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.exc import IntegrityError
from tests.unit.test_account_permissions import isolated_app, csrf_client


async def database(prefix):
    url=make_url(os.environ['COFFEEHUB_TEST_MYSQL_URL'])
    expected=Path(os.environ['COFFEEHUB_TEST_MYSQL_DATADIR']).resolve()
    assert url.host in ('localhost','127.0.0.1') and url.port not in (None,3306,3307)
    assert expected.name.startswith('coffeehub-batch3-')
    name=prefix+uuid4().hex
    bootstrap=create_async_engine(url.set(database=None))
    try:
        async with bootstrap.begin() as conn:
            assert Path((await conn.execute(text('SELECT @@datadir'))).scalar_one()).resolve()==expected
            assert (await conn.execute(text('SELECT VERSION()'))).scalar_one().startswith('8.')
            await conn.execute(text(f'CREATE DATABASE `{name}` CHARACTER SET utf8mb4'))
    finally:await bootstrap.dispose()
    engine=create_async_engine(url.set(database=name))
    return engine,async_sessionmaker(engine,expire_on_commit=False)


def migration():
    spec=importlib.util.spec_from_file_location('checkout_migration','../database/migrations/007_checkout_core.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


@pytest.mark.skipif(not os.getenv('COFFEEHUB_TEST_MYSQL_URL'),reason='No isolated MySQL configured')
def test_checkout_migration_mysql(isolated_app):
    asyncio.run(migration_scenario())


async def migration_scenario():
    from app.models import Roles,Users,Products
    engine,_=await database('coffeehub_checkout_migration_')
    m=migration()
    try:
        async with engine.begin() as conn:
            for table in (Roles.__table__,Users.__table__,Products.__table__):await conn.run_sync(table.create)
            await conn.execute(text("""CREATE TABLE orders (
                order_id INT AUTO_INCREMENT PRIMARY KEY,user_id INT NULL,status VARCHAR(50) NOT NULL DEFAULT '待付款',
                total DECIMAL(10,2) NOT NULL,checkout_key VARCHAR(36) NULL,checkout_fingerprint VARCHAR(64) NULL,
                stock_deducted BOOLEAN NOT NULL DEFAULT 0,stock_returned_at DATETIME NULL,
                created_at DATETIME NULL,status_updated_at DATETIME NULL,
                UNIQUE KEY uq_orders_checkout(user_id,checkout_key),FOREIGN KEY(user_id) REFERENCES users(user_id)) ENGINE=InnoDB"""))
            await conn.execute(text("""CREATE TABLE order_items (
                order_item_id INT AUTO_INCREMENT PRIMARY KEY,order_id INT NOT NULL,product_id INT NULL,
                seller_id INT NULL,product_name VARCHAR(100) NULL,price DECIMAL(10,2) NOT NULL,quantity INT NOT NULL,
                shipped_at DATETIME NULL,FOREIGN KEY(order_id) REFERENCES orders(order_id),
                FOREIGN KEY(product_id) REFERENCES products(product_id),FOREIGN KEY(seller_id) REFERENCES users(user_id)) ENGINE=InnoDB"""))
            await conn.execute(text('CREATE TABLE schema_migrations(version VARCHAR(100) PRIMARY KEY)'))
            await conn.execute(text("INSERT INTO orders(total,checkout_key,checkout_fingerprint) VALUES(12.50,:key,:fp)"),{'key':str(uuid4()),'fp':'f'*64})
            await conn.execute(text('INSERT INTO order_items(order_id,price,quantity) VALUES(1,12.50,1)'))
            assert len((await m.migrate(conn))['missing_columns'])==10
            class InterruptedDDL:
                async def execute(self,sql,*args,**kwargs):
                    if str(sql).startswith('ALTER TABLE orders ADD COLUMN `buyer_username`'):
                        raise RuntimeError('injected DDL interruption')
                    return await conn.execute(sql,*args,**kwargs)
            with pytest.raises(RuntimeError,match='DDL interruption'):
                await m.migrate(InterruptedDDL(),apply=True)
            assert (await conn.execute(text("SELECT COUNT(*) FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='orders' AND COLUMN_NAME='seller_id'"))).scalar_one()==1
            assert (await conn.execute(text('SELECT COUNT(*) FROM schema_migrations WHERE version=:v'),{'v':m.VERSION})).scalar_one()==0
            await m.migrate(conn,apply=True)
            await m.migrate(conn,apply=True)
            assert (await conn.execute(text('SELECT total,buyer_username,seller_id,recipient_name,checkout_fingerprint_version FROM orders'))).one()==(Decimal('12.50'),None,None,None,None)
            assert (await conn.execute(text('SELECT COUNT(*) FROM stock_movements'))).scalar_one()==0
            assert (await conn.execute(text('SELECT checkout_fingerprint FROM orders'))).scalar_one()=='f'*64
            assert (await conn.execute(text('SELECT COUNT(*) FROM schema_migrations WHERE version=:v'),{'v':m.VERSION})).scalar_one()==1
        # Preflight must reject an unrelated/partial ledger before adding any
        # nullable order columns. No existing table is dropped to test this.
        invalid,_=await database('coffeehub_checkout_bad_schema_')
        try:
            async with invalid.begin() as conn:
                for table in (Roles.__table__,Users.__table__,Products.__table__):await conn.run_sync(table.create)
                await conn.execute(text('CREATE TABLE orders(order_id INT PRIMARY KEY,user_id INT,status VARCHAR(50),total DECIMAL(10,2),created_at DATETIME,status_updated_at DATETIME,checkout_key VARCHAR(36),checkout_fingerprint VARCHAR(64),stock_deducted BOOLEAN,stock_returned_at DATETIME)'))
                await conn.execute(text('CREATE TABLE order_items(order_item_id INT PRIMARY KEY,order_id INT,product_id INT,seller_id INT,product_name VARCHAR(100),price DECIMAL(10,2),quantity INT,shipped_at DATETIME)'))
                await conn.execute(text('CREATE TABLE schema_migrations(version VARCHAR(100) PRIMARY KEY)'))
                await conn.execute(text('CREATE TABLE stock_movements(movement_id INT PRIMARY KEY)'))
                with pytest.raises(ValueError,match='UNEXPECTED_STOCK_SCHEMA'):await m.migrate(conn,apply=True)
                assert (await conn.execute(text("SELECT COUNT(*) FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='orders' AND COLUMN_NAME='buyer_username'"))).scalar_one()==0
        finally:await invalid.dispose()
        # Compare the incremental result with only the relevant CREATE TABLE
        # statements from init.sql. Never execute its DROP DATABASE or USE.
        fresh,_=await database('coffeehub_checkout_fresh_')
        try:
            async with fresh.begin() as conn:
                script=Path('../database/init.sql').read_text(encoding='utf-8')
                script='\n'.join(line for line in script.splitlines()if not line.lstrip().startswith('--'))
                for statement in script.split(';'):
                    match=re.match(r'\s*CREATE TABLE\s+(?:IF NOT EXISTS\s+)?`?(\w+)',statement,re.I)
                    if match and match[1]in {'roles','users','products','orders','order_items','stock_movements'}:
                        await conn.execute(text(statement))
            columns=','.join("'"+name+"'"for name in m.COLUMNS)
            query=text('SELECT TABLE_NAME,COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,COLUMN_DEFAULT '
                "FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE() AND (TABLE_NAME='stock_movements' "
                f"OR (TABLE_NAME='orders' AND COLUMN_NAME IN ({columns}))) ORDER BY TABLE_NAME,COLUMN_NAME")
            async with engine.connect() as old,fresh.connect() as new:
                assert (await old.execute(query)).all()==(await new.execute(query)).all()
        finally:await fresh.dispose()
    finally:await engine.dispose()


@pytest.mark.skipif(not os.getenv('COFFEEHUB_TEST_MYSQL_URL'),reason='No isolated MySQL configured')
@pytest.mark.parametrize('variant,expected',[
    ('prefix','UNEXPECTED_CHECKOUT_INDEX'),
    ('identity','UNEXPECTED_STOCK_PRIMARY_KEY'),
    ('check','UNEXPECTED_STOCK_CHECKS'),
])
def test_checkout_migration_rejects_weakened_constraints_mysql(isolated_app,variant,expected):
    async def scenario():
        from app.models import Base
        engine,_=await database('coffeehub_review_migration_')
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
                await conn.execute(text('CREATE TABLE schema_migrations(version VARCHAR(100) PRIMARY KEY)'))
                if variant=='prefix':
                    await conn.execute(text('ALTER TABLE orders DROP INDEX uq_orders_checkout, ADD UNIQUE INDEX uq_orders_checkout(user_id,checkout_key(1))'))
                elif variant=='identity':
                    await conn.execute(text('ALTER TABLE stock_movements MODIFY movement_id BIGINT NOT NULL'))
                else:
                    await conn.execute(text('ALTER TABLE stock_movements ALTER CHECK ck_stock_quantity NOT ENFORCED'))
                # A rejected preflight must not begin even an additive DDL.
                await conn.execute(text('ALTER TABLE orders DROP COLUMN buyer_username'))
                with pytest.raises(ValueError,match=expected):await migration().migrate(conn,apply=True)
                assert (await conn.execute(text("SELECT COUNT(*) FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='orders' AND COLUMN_NAME='buyer_username'"))).scalar_one()==0
                assert (await conn.execute(text('SELECT COUNT(*) FROM schema_migrations'))).scalar_one()==0
        finally:await engine.dispose()
    asyncio.run(scenario())


@pytest.mark.skipif(not os.getenv('COFFEEHUB_TEST_MYSQL_URL'),reason='No isolated MySQL configured')
def test_checkout_core_mysql(isolated_app,monkeypatch):
    asyncio.run(checkout_scenario(isolated_app,monkeypatch))


async def checkout_scenario(env,monkeypatch):
    from app.models import Base,Users,Roles,Products,Orders,OrderItems,StockMovement,CartItem
    from app.models.audit_log import AuditLog
    from app.services import order_service as service,cart_service
    from app.core.security import hash_password
    engine,sessions=await database('coffeehub_checkout_core_')
    statements=[]
    def capture_sql(conn,cursor,statement,parameters,context,executemany):
        statements.append(statement)
    event.listen(engine.sync_engine,'before_cursor_execute',capture_sql)
    async def get_db():
        async with sessions() as db:yield db
    env.app.dependency_overrides[env.get_db]=get_db;env.app.state.limiter.enabled=False
    for name,value in {'APP_ENV':'test','ENABLE_SIMULATED_CHECKOUT':True,
        'CHECKOUT_HMAC_ACTIVE_VERSION':'canonical-v1:key-01',
        'CHECKOUT_HMAC_KEYS':{'canonical-v1:key-01':'isolated-test-only-hmac-key-material-12345'}}.items():
        monkeypatch.setattr(service.settings,name,value,raising=False)
    def check(r,status=200):
        assert r.status_code==status,(r.status_code,r.text)
        return r.json() if r.content else None
    async def snapshot():
        async with sessions() as db:
            return [(await db.execute(select(*columns).order_by(columns[0]))).all() for columns in (
                (Orders.order_id,Orders.total,Orders.buyer_username,Orders.recipient_name),
                (OrderItems.order_item_id,OrderItems.quantity,OrderItems.price),
                (StockMovement.movement_id,StockMovement.order_item_id,StockMovement.quantity),
                (Products.product_id,Products.stock),(CartItem.cart_item_id,CartItem.quantity),
                (AuditLog.id,AuditLog.action))]
    async def race(*operations):
        gate=asyncio.Event()
        async def run(op):await gate.wait();return await op()
        tasks=[asyncio.create_task(run(op))for op in operations];gate.set()
        return await asyncio.wait_for(asyncio.gather(*tasks),15)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.execute(text('CREATE TABLE schema_migrations(version VARCHAR(100) PRIMARY KEY)'))
            await migration().migrate(conn,apply=True)
        async with sessions() as db:
            db.add_all([Roles(role_id=i,name=n)for i,n in ((1,'Admin'),(2,'Seller'),(3,'Customer'))]);await db.flush()
            db.add_all([Users(user_id=i,username=n,email=n+'@example.com',phone='0',address='fictional profile',
                role_id=r,password_hash=hash_password('test-only-value'))for i,n,r in ((1,'admin',1),(2,'s1',2),(3,'s2',2),(4,'a',3),(5,'b',3))]);await db.commit()
        async with csrf_client(env.app) as admin,csrf_client(env.app) as s1,csrf_client(env.app) as s2,csrf_client(env.app) as a,csrf_client(env.app) as b:
            for client,name in ((admin,'admin'),(s1,'s1'),(s2,'s2'),(a,'a'),(b,'b')):
                check(await client.post('/auth/admin/login'if name=='admin'else'/auth/login',data={'username':name+'@example.com','password':'test-only-value'}))
            async def product(client=s1,stock=10):
                return check(await client.post('/products/',json={'name':'test bean','price':'0.10','stock':stock}),201)['product_id']
            async def add(client,pid,qty=1):return check(await client.post('/cart',json={'product_id':pid,'quantity':qty}),201)
            def body(*items):return {'checkout_key':str(uuid4()),'items':[{'cart_item_id':i['cart_item_id'],'quantity':i['quantity']}for i in items],
                'recipient':{'name':' Fictional Recipient ','phone':'00-123','address':' Test address '}}
            p1,p2=await product(),await product(s2)
            selected=await add(a,p1,2);other=await add(a,p2);unselected=await add(a,await product())
            mixed=body(selected,other);before=await snapshot()
            assert check(await a.post('/orders/',json=mixed),409)['code']=='MIXED_SELLER_CHECKOUT'
            assert await snapshot()==before
            request=body(selected)
            check(await admin.post('/orders/',json=request),403)
            # Exact same-key competition is serialized and one ledger is made.
            responses=await race(lambda:a.post('/orders/',json=request),lambda:a.post('/orders/',json=request))
            assert sorted(r.status_code for r in responses)==[200,201]
            data=[r.json()for r in responses];assert data[0]['order_id']==data[1]['order_id']
            locks=[sql.upper()for sql in statements if 'FOR UPDATE'in sql.upper()]
            assert locks and all(' JOIN 'not in sql for sql in locks),locks
            for table in ('USERS','REFRESH_TOKENS','CART_ITEMS','PRODUCTS','ORDERS'):
                assert any('FROM '+table in sql for sql in locks),table
            assert any('ORDER BY USERS.USER_ID' in sql for sql in locks)
            assert any('ORDER BY PRODUCTS.PRODUCT_ID' in sql for sql in locks)
            assert data[0]['created_at']==data[1]['created_at']
            oid=data[0]['order_id'];assert data[0]['total']=='0.20' and data[0]['buyer_username']=='a'
            assert data[0]['recipient']['name']=='Fictional Recipient'
            async with sessions() as db:
                assert (await db.get(Products,p1)).stock==8
                assert await db.get(CartItem,selected['cart_item_id'])is None
                assert await db.get(CartItem,other['cart_item_id'])is not None
                assert await db.get(CartItem,unselected['cart_item_id'])is not None
                rows=(await db.execute(select(StockMovement).where(StockMovement.order_id==oid))).scalars().all()
                assert len(rows)==1 and rows[0].quantity==2 and rows[0].kind=='DEDUCT'
                assert (await db.get(OrderItems,rows[0].order_item_id)).quantity==2
                assert (await db.execute(text('SELECT @@session.time_zone'))).scalar_one()=='+00:00'
            for field in ('phone','address'):
                conflict={**request,'recipient':{**request['recipient'],field:'different'}}
                assert check(await a.post('/orders/',json=conflict),409)['code']=='IDEMPOTENCY_CONFLICT'
            result=check(await a.get('/orders/checkout-result/'+request['checkout_key']))
            assert result['order']['order_id']==oid and 'recipient'not in str(result)
            check(await b.get('/orders/checkout-result/'+request['checkout_key']),404)
            check(await admin.get('/orders/checkout-result/'+request['checkout_key']),403)
            # Exercise the real UNIQUE fallback, bypassing only the initial
            # application lookup. Restored cart rows are test fixtures, not a retry.
            async with sessions() as db:
                db.add(CartItem(cart_item_id=selected['cart_item_id'],user_id=4,product_id=p1,quantity=2))
                await db.commit()
            initial_lookup=service._checkout_existing;skipped=False
            async def miss_once(db,user_id,key):
                nonlocal skipped
                if key==request['checkout_key'] and not skipped:
                    skipped=True;return None
                return await initial_lookup(db,user_id,key)
            before=await snapshot()
            with monkeypatch.context() as patch:
                patch.setattr(service,'_checkout_existing',miss_once)
                duplicate=check(await a.post('/orders/',json=request))
                assert skipped and duplicate['order_id']==oid and duplicate['replayed']
            assert await snapshot()==before
            check(await a.delete('/cart/'+str(selected['cart_item_id'])),204)
            # Same key, concurrently submitted with different recipient content.
            competition=body(await add(b,await product()))
            changed={**competition,'recipient':{**competition['recipient'],'name':'Other fictional recipient'}}
            replies=await race(lambda:b.post('/orders/',json=competition),lambda:b.post('/orders/',json=changed))
            assert sorted(r.status_code for r in replies)==[201,409]
            assert next(r for r in replies if r.status_code==409).json()['code']=='IDEMPOTENCY_CONFLICT'
            async with sessions() as db:
                assert (await db.execute(select(func.count()).select_from(Orders).where(Orders.checkout_key==competition['checkout_key']))).scalar_one()==1
            # Original keyed order remains readable after profile/price changes.
            check(await a.put('/users/4',json={'username':'renamed-buyer'}))
            check(await s1.patch(f'/products/{p1}',json={'price':'9.00'}))
            replay=check(await a.post('/orders/',json=request))
            assert replay['buyer_username']=='a' and replay['total']=='0.20'
            # Previously unknown state after Commit: actual Commit succeeds,
            # then client connection acknowledgement is lost. Fresh Tx recovers.
            original_commit=AsyncSession.commit;fired=False
            async def lost_commit(db):
                nonlocal fired
                has_order=any(isinstance(obj,Orders)for obj in db.identity_map.values())
                await original_commit(db)
                if has_order and not fired:fired=True;raise OSError('injected lost acknowledgement')
            recover_item=await add(b,p1);recovery=body(recover_item)
            with monkeypatch.context() as patch:
                patch.setattr(AsyncSession,'commit',lost_commit)
                recovered=check(await b.post('/orders/',json=recovery))
                assert recovered['replayed'] is True and fired
            assert check(await b.get('/orders/checkout-result/'+recovery['checkout_key']))['order']['order_id']==recovered['order_id']
            # Genuine connection loss before COMMIT acknowledgement: kill only
            # this request's connection in its newly created isolated database.
            lost_body=body(await add(b,await product()));before=await snapshot()
            disconnected=False
            async def disconnected_commit(db):
                nonlocal disconnected
                if not disconnected and any(isinstance(obj,Orders)for obj in db.identity_map.values()):
                    connection=await db.connection()
                    connection_id=(await connection.execute(text('SELECT CONNECTION_ID()'))).scalar_one()
                    async with engine.connect() as control:
                        owner=(await control.execute(text('SELECT DB FROM information_schema.processlist WHERE ID=:id'),{'id':connection_id})).scalar_one()
                        assert owner==engine.url.database and owner.startswith('coffeehub_checkout_core_')
                        await control.execute(text(f'KILL CONNECTION {int(connection_id)}'))
                    disconnected=True
                await original_commit(db)
            with monkeypatch.context() as patch:
                patch.setattr(AsyncSession,'commit',disconnected_commit)
                assert check(await b.post('/orders/',json=lost_body),503)['code']=='CHECKOUT_RESULT_UNKNOWN'
            assert disconnected and await snapshot()==before
            check(await b.get('/orders/checkout-result/'+lost_body['checkout_key']),404)
            # Failure after every SQL effect was flushed must remove everything.
            failure=body(await add(a,p1));before=await snapshot()
            async def fail_audit(db,*args,**kwargs):await db.flush();raise RuntimeError('audit unavailable')
            with monkeypatch.context() as patch:
                patch.setattr(service,'record_required_action',fail_audit)
                assert check(await a.post('/orders/',json=failure),500)['code']=='CHECKOUT_FAILED'
            assert await snapshot()==before
            # Fail the actual DEDUCT INSERT using an invalid FK. This must
            # roll back order/line inserts and any stock/cart writes too.
            ledger_failure=body(await add(a,p1));before=await snapshot()
            def bad_ledger(mapper,connection,target):target.product_id=-1
            event.listen(StockMovement,'before_insert',bad_ledger)
            try:
                assert check(await a.post('/orders/',json=ledger_failure),500)['code']=='CHECKOUT_FAILED'
            finally:event.remove(StockMovement,'before_insert',bad_ledger)
            assert await snapshot()==before
            async with sessions() as db:
                with pytest.raises(IntegrityError):
                    await db.execute(text('INSERT INTO stock_movements(order_id,order_item_id,product_id,kind,quantity,actor_id,created_at) '
                        'SELECT order_id,order_item_id,product_id,kind,quantity,actor_id,created_at FROM stock_movements WHERE order_id=:id'),{'id':oid})
                await db.rollback()
            # Two buyers race for the last unit; committed ledger matches stock.
            scarce=await product(stock=1);ca,cb=await add(a,scarce),await add(b,scarce)
            responses=await race(lambda:a.post('/orders/',json=body(ca)),lambda:b.post('/orders/',json=body(cb)))
            assert sorted(r.status_code for r in responses)==[201,409]
            async with sessions() as db:
                assert (await db.get(Products,scarce)).stock==0
                assert (await db.execute(select(func.count()).select_from(StockMovement).where(StockMovement.product_id==scarce))).scalar_one()==1
            # Force a genuine InnoDB lock timeout at the product row.
            locked_product=await product();timeout_body=body(await add(b,locked_product))
            async with sessions() as blocker:
                from sqlalchemy.orm import lazyload
                await blocker.execute(select(Products).options(lazyload('*')).where(Products.product_id==locked_product).with_for_update())
                original_actor=service._lock_checkout_actor
                async def short_timeout(db,*args):
                    await db.execute(text('SET SESSION innodb_lock_wait_timeout=1'))
                    return await original_actor(db,*args)
                with monkeypatch.context() as patch:
                    patch.setattr(service,'_lock_checkout_actor',short_timeout)
                    response=await asyncio.wait_for(b.post('/orders/',json=timeout_body),5)
                    assert check(response,503)['code']=='TRANSACTION_RETRY'
                await blocker.rollback()
            async with sessions() as db:
                assert (await db.get(Products,locked_product)).stock==10
                assert await db.get(CartItem,timeout_body['items'][0]['cart_item_id'])is not None
                assert (await db.execute(select(func.count()).select_from(Orders).where(Orders.checkout_key==timeout_body['checkout_key']))).scalar_one()==0
            # A real InnoDB deadlock: a heavier test transaction owns the
            # product, checkout owns the buyer, then the blocker asks for buyer.
            dead_product=await product();dead_body=body(await add(b,dead_product))
            async with engine.begin() as conn:
                await conn.execute(text('CREATE TABLE checkout_deadlock_probe(id INT PRIMARY KEY,n INT NOT NULL)'))
                await conn.execute(text('INSERT INTO checkout_deadlock_probe(id,n) VALUES '+','.join(f'({i},0)'for i in range(30))))
            async with sessions() as blocker:
                await blocker.execute(text('UPDATE checkout_deadlock_probe SET n=1'))
                await blocker.execute(select(Products).options(lazyload('*')).where(Products.product_id==dead_product).with_for_update())
                entered=asyncio.Event()
                async def notify_actor(db,*args):
                    actor=await original_actor(db,*args);entered.set();return actor
                with monkeypatch.context() as patch:
                    patch.setattr(service,'_lock_checkout_actor',notify_actor)
                    pending=asyncio.create_task(b.post('/orders/',json=dead_body))
                    try:
                        await asyncio.wait_for(entered.wait(),5)
                        await asyncio.sleep(0.1)
                        await asyncio.wait_for(blocker.execute(select(Users).where(Users.user_id==5).with_for_update()),5)
                        response=await asyncio.wait_for(pending,5)
                        assert check(response,503)['code']=='TRANSACTION_RETRY'
                    finally:
                        await blocker.rollback()
                        if not pending.done():pending.cancel()
                        await asyncio.gather(pending,return_exceptions=True)
            async with sessions() as db:
                assert (await db.get(Products,dead_product)).stock==10
                assert await db.get(CartItem,dead_body['items'][0]['cart_item_id'])is not None
                assert (await db.execute(select(func.count()).select_from(Orders).where(Orders.checkout_key==dead_body['checkout_key']))).scalar_one()==0
            # Product updates and checkout serialize on the same Seller lock.
            from app.services import product_service
            race_product=await product();race_body=body(await add(b,race_product,2))
            entered,release=asyncio.Event(),asyncio.Event()
            audit=product_service.record_required_action
            async def paused_audit(*args,**kwargs):
                await audit(*args,**kwargs);entered.set();await release.wait()
            with monkeypatch.context() as patch:
                patch.setattr(product_service,'record_required_action',paused_audit)
                update=asyncio.create_task(s1.patch(f'/products/{race_product}',json={'stock':2,'price':'0.20'}))
                pending=None
                try:
                    await asyncio.wait_for(entered.wait(),5)
                    pending=asyncio.create_task(b.post('/orders/',json=race_body))
                    done,_=await asyncio.wait([pending],timeout=0.1);assert not done
                finally:
                    release.set()
                    results=await asyncio.gather(update,*([pending]if pending else []))
                check(results[0]);assert check(results[1],201)['total']=='0.40'
            async with sessions() as db:
                assert (await db.get(Products,race_product)).stock==0
                assert await db.get(CartItem,race_body['items'][0]['cart_item_id'])is None
            # A committed downlisting/disable must win against a checkout that
            # passed authentication before waiting for the Seller lock.
            from app.services import account_service,auth_service
            for disable_seller in (False,True):
                pid=await product();blocked=body(await add(b,pid))
                entered,release=asyncio.Event(),asyncio.Event()
                module=account_service if disable_seller else product_service
                original_audit=module.record_required_action
                async def pause_management(*args,**kwargs):
                    await original_audit(*args,**kwargs);entered.set();await release.wait()
                with monkeypatch.context() as patch:
                    patch.setattr(module,'record_required_action',pause_management)
                    mutation=asyncio.create_task(admin.patch('/users/2/activation',json={'is_active':False})if disable_seller
                        else s1.delete(f'/products/{pid}'))
                    pending=None
                    try:
                        await asyncio.wait_for(entered.wait(),5)
                        pending=asyncio.create_task(b.post('/orders/',json=blocked))
                        done,_=await asyncio.wait([pending],timeout=0.1);assert not done
                    finally:
                        release.set()
                        outcomes=await asyncio.gather(mutation,*([pending]if pending else []))
                    check(outcomes[0],200 if disable_seller else 204)
                    assert check(outcomes[1],409)['code']=='CART_CHANGED'
                async with sessions() as db:
                    assert (await db.get(Products,pid)).stock==10
                    assert not (await db.get(Products,pid)).is_active
                    assert await db.get(CartItem,blocked['items'][0]['cart_item_id'])is not None
                    assert (await db.execute(select(func.count()).select_from(Orders).where(Orders.checkout_key==blocked['checkout_key']))).scalar_one()==0
            # Logout revokes the Session after initial auth but before checkout
            # obtains the buyer lock. The in-Transaction Session read must deny it.
            pid=await product(s2);revoked=body(await add(b,pid))
            entered,release=asyncio.Event(),asyncio.Event()
            original_logout_audit=auth_service.record_required_action
            async def pause_logout(*args,**kwargs):
                await original_logout_audit(*args,**kwargs);entered.set();await release.wait()
            with monkeypatch.context() as patch:
                patch.setattr(auth_service,'record_required_action',pause_logout)
                logout=asyncio.create_task(b.post('/auth/logout'))
                pending=None
                try:
                    await asyncio.wait_for(entered.wait(),5)
                    pending=asyncio.create_task(b.post('/orders/',json=revoked))
                    done,_=await asyncio.wait([pending],timeout=0.1);assert not done
                finally:
                    release.set()
                    outcomes=await asyncio.gather(logout,*([pending]if pending else []))
                check(outcomes[0]);assert check(outcomes[1],401)['code']=='AUTH_INVALID'
            async with sessions() as db:
                assert (await db.get(Products,pid)).stock==10
                assert await db.get(CartItem,revoked['items'][0]['cart_item_id'])is not None
                assert (await db.execute(select(func.count()).select_from(Orders).where(Orders.checkout_key==revoked['checkout_key']))).scalar_one()==0
            # Preserve explicit evidence against order/line/product hard deletes.
            async with sessions() as db:
                with pytest.raises(IntegrityError):await db.execute(text('DELETE FROM orders WHERE order_id=:id'),{'id':oid})
                await db.rollback()
            # Old keyed order must never become a newly HMAC-verified request.
            async with sessions() as db:
                legacy=Orders(user_id=4,total=Decimal('1.00'),checkout_key=str(uuid4()),checkout_fingerprint='f'*64)
                db.add(legacy);await db.commit();legacy_key=legacy.checkout_key
            assert check(await a.post('/orders/',json={**request,'checkout_key':legacy_key}),409)['code']=='IDEMPOTENCY_CONFLICT'
            # A trusted cleared/expired record must not be repopulated by replay.
            async with sessions() as db:
                row=await db.get(Orders,oid);row.recipient_name=row.recipient_phone=row.recipient_address=None
                from datetime import datetime
                row.recipient_cleared_at=datetime(2026,12,20);await db.commit()
            cleared=check(await a.post('/orders/',json=request));assert cleared['recipient_state']=='cleared' and cleared['recipient']is None
            print('PASS InnoDB checkout, ledger, concurrency, rollback, timeout, commit acknowledgement recovery, legacy and privacy')
    finally:
        env.app.dependency_overrides.clear();env.app.state.limiter.enabled=True;await engine.dispose()
