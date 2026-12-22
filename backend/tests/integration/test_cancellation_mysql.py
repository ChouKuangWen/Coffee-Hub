"""Current lifecycle contract: fresh isolated InnoDB, independent request Sessions.

Replaces the old Admin-review/mixed-order partial-shipping expectations, not
their safety assertions. Every race inspects persisted order, ledger and stock.
"""
import asyncio
import importlib.util
import os
from pathlib import Path
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, text, event
from tests.unit.test_account_permissions import isolated_app, csrf_client
from tests.integration.test_checkout_core_mysql import database

pytestmark = pytest.mark.skipif(not os.getenv('COFFEEHUB_TEST_MYSQL_URL'), reason='No isolated MySQL configured')


def migration():
    spec = importlib.util.spec_from_file_location('cancel_migration', '../database/migrations/008_order_cancellation.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cancellation_migration_mysql(isolated_app):
    asyncio.run(migration_scenario())


async def migration_scenario():
    from app.models import Base
    m = migration()
    engine, sessions = await database('coffeehub_cancel_migration_')
    try:
        async with engine.begin() as conn:
            # New empty schema only: emulate pre-008 by extracting CREATE TABLE,
            # never execute init.sql DROP/USE or alter an existing user database.
            await conn.run_sync(Base.metadata.create_all)
            await conn.execute(text('CREATE TABLE schema_migrations(version VARCHAR(100) PRIMARY KEY) ENGINE=InnoDB'))
            await m.migrate(conn, apply=True)
            await m.migrate(conn, apply=True)
            assert (await conn.execute(text('SELECT COUNT(*) FROM schema_migrations'))).scalar_one() == 1
        old, _ = await database('coffeehub_cancel_upgrade_')
        try:
            import re
            async with old.begin() as conn:
                init = Path('../database/init.sql').read_text(encoding='utf-8')
                init = '\n'.join(line for line in init.splitlines() if not line.lstrip().startswith('--'))
                required = {'roles','users','products','orders','order_items','stock_movements','audit_logs','order_cancellations','schema_migrations'}
                for statement in init.split(';'):
                    match = re.match(r'\s*CREATE TABLE\s+(?:IF NOT EXISTS\s+)?`?(\w+)',statement,re.I)
                    if not match or match[1] not in required:
                        continue
                    if match[1] == 'order_cancellations':
                        statement = '\n'.join(line for line in statement.splitlines() if not any(
                            token in line for token in ('closed_by','closed_at','closure_reason','pending_order_id','uq_cancellation_pending')))
                    elif match[1] == 'audit_logs':
                        statement = statement.replace('    reason VARCHAR(500) NULL,','')
                    await conn.execute(text(statement))
                await conn.execute(text("INSERT INTO roles(role_id,name) VALUES(3,'Customer')"))
                await conn.execute(text("INSERT INTO users(user_id,username,email,password_hash,role_id,phone,address) VALUES(1,'legacy','legacy@example.com','not-a-credential',3,'0','fictional')"))
                await conn.execute(text("INSERT INTO orders(order_id,user_id,total) VALUES(1,1,10)"))
                await conn.execute(text("INSERT INTO order_cancellations(order_id,requested_by,reason,status) VALUES(1,1,'historical reason','pending'),(1,1,'second reason','pending')"))
                with pytest.raises(ValueError, match='DUPLICATE_PENDING'):
                    await m.migrate(conn, apply=True)
                assert not (await conn.execute(text("SELECT 1 FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='order_cancellations' AND COLUMN_NAME='closed_by'"))).first()
                # Manual test-fixture decision, outside migration; production
                # duplicates require their own approved reconciliation.
                await conn.execute(text("UPDATE order_cancellations SET status='rejected' WHERE cancellation_id=2"))
                assert len((await m.migrate(conn))['missing_columns']) == 4
                class Interrupted:
                    async def execute(self, sql, *args, **kwargs):
                        if str(sql).startswith('ALTER TABLE order_cancellations ADD COLUMN `closed_at`'):
                            raise RuntimeError('injected DDL interruption')
                        return await conn.execute(sql,*args,**kwargs)
                with pytest.raises(RuntimeError, match='interruption'):
                    await m.migrate(Interrupted(), apply=True)
                assert not (await conn.execute(text('SELECT 1 FROM schema_migrations WHERE version=:v'),{'v':m.VERSION})).first()
                await m.migrate(conn, apply=True)
                await m.migrate(conn, apply=True)
                assert (await conn.execute(text('SELECT reason,status,closed_by,closed_at,closure_reason FROM order_cancellations ORDER BY cancellation_id'))).all() == [
                    ('historical reason','pending',None,None,None),('second reason','rejected',None,None,None)]
                assert (await conn.execute(text('SELECT COUNT(*) FROM stock_movements'))).scalar_one() == 0
                comparison = text("""SELECT TABLE_NAME,COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,COLUMN_DEFAULT,EXTRA,GENERATION_EXPRESSION
                    FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE() AND
                    ((TABLE_NAME='order_cancellations' AND COLUMN_NAME IN ('closed_by','closed_at','closure_reason','pending_order_id'))
                     OR (TABLE_NAME='audit_logs' AND COLUMN_NAME='reason')) ORDER BY TABLE_NAME,COLUMN_NAME""")
                async with engine.connect() as fresh:
                    assert (await conn.execute(comparison)).all() == (await fresh.execute(comparison)).all()
                from sqlalchemy.exc import IntegrityError
                with pytest.raises(IntegrityError):
                    await conn.execute(text("INSERT INTO order_cancellations(order_id,requested_by,reason,status) VALUES(1,1,'duplicate','pending')"))
        finally:
            await old.dispose()
    finally:
        await engine.dispose()


@pytest.mark.parametrize('fault', ['generated_reason','closure_default','pending_expression','pending_unique','closure_fk'])
def test_cancellation_migration_rejects_incompatible_schema_mysql(isolated_app, fault):
    asyncio.run(incompatible_schema(fault))


async def incompatible_schema(fault):
    from app.models import Base
    from sqlalchemy.schema import CreateTable, CreateIndex
    engine, _ = await database('coffeehub_cancel_bad_schema_')
    try:
        async with engine.begin() as conn:
            for table in Base.metadata.sorted_tables:
                ddl = str(CreateTable(table).compile(dialect=engine.dialect))
                if table.name=='audit_logs' and fault=='generated_reason':
                    ddl = ddl.replace('reason VARCHAR(500)',"reason VARCHAR(500) GENERATED ALWAYS AS ('unrelated value') STORED")
                if table.name=='order_cancellations':
                    if fault=='closure_default': ddl=ddl.replace('closed_at DATETIME(6)','closed_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6)')
                    if fault=='pending_expression': ddl=ddl.replace("status = 'pending'","status = 'approved'")
                    if fault=='pending_unique': ddl=ddl.replace('UNIQUE (pending_order_id)','UNIQUE (pending_order_id, order_id)')
                    if fault=='closure_fk': ddl=ddl.replace('FOREIGN KEY(closed_by) REFERENCES users (user_id)','FOREIGN KEY(closed_by) REFERENCES orders (order_id)')
                await conn.execute(text(ddl))
                for index in table.indexes:
                    await conn.execute(CreateIndex(index))
            await conn.execute(text('CREATE TABLE schema_migrations(version VARCHAR(100) PRIMARY KEY) ENGINE=InnoDB'))
            before = (await conn.execute(text('SELECT TABLE_NAME,COLUMN_NAME,COLUMN_TYPE,EXTRA FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME,ORDINAL_POSITION'))).all()
            with pytest.raises(ValueError,match='UNEXPECTED_'):
                await migration().migrate(conn,apply=True)
            assert (await conn.execute(text('SELECT COUNT(*) FROM schema_migrations'))).scalar_one()==0
            assert (await conn.execute(text('SELECT TABLE_NAME,COLUMN_NAME,COLUMN_TYPE,EXTRA FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME,ORDINAL_POSITION'))).all()==before
    finally:
        await engine.dispose()


def test_cancellation_lifecycle_mysql(isolated_app, monkeypatch):
    asyncio.run(scenario(isolated_app, monkeypatch))


async def scenario(env, monkeypatch):
    from app.models import Base, Roles, Users, Products, Orders, OrderItems
    from app.models.order_cancellation import OrderCancellation
    from app.models.stock_movement import StockMovement
    from app.models.audit_log import AuditLog
    from app.models.refresh_token import RefreshToken
    from app.core.security import hash_password
    from app.services import order_service as service
    engine, sessions = await database('coffeehub_cancel_')
    locked_sql = []
    def capture_locks(conn, cursor, statement, parameters, context, many):
        if 'FOR UPDATE' in statement.upper():
            locked_sql.append(statement.upper())
    event.listen(engine.sync_engine,'before_cursor_execute',capture_locks)
    async def get_db():
        async with sessions() as db:
            yield db
    env.app.dependency_overrides[env.get_db] = get_db
    env.app.state.limiter.enabled = False
    monkeypatch.setattr(service.settings,'APP_ENV','test',raising=False)
    monkeypatch.setattr(service.settings,'ENABLE_SIMULATED_CHECKOUT',True,raising=False)
    monkeypatch.setattr(service.settings,'CHECKOUT_HMAC_KEYS',{'canonical-v1:key-01':'isolated-checkout-test-key-32-bytes-long'},raising=False)
    monkeypatch.setattr(service.settings,'CHECKOUT_HMAC_ACTIVE_VERSION','canonical-v1:key-01',raising=False)
    def check(r, status=200):
        assert r.status_code == status, (r.status_code,r.text)
        return r.json() if r.content else None
    async def race(*operations):
        barrier = asyncio.Event()
        async def run(op):
            await barrier.wait()
            return await op()
        tasks = [asyncio.create_task(run(op)) for op in operations]
        barrier.set()
        return await asyncio.wait_for(asyncio.gather(*tasks),30)
    async def snapshot(oid):
        async with sessions() as db:
            return [(await db.execute(statement)).all() for statement in (
                select(Orders.status,Orders.stock_returned_at,Orders.terminal_at).where(Orders.order_id==oid),
                select(OrderItems.order_item_id,OrderItems.product_id,OrderItems.seller_id,OrderItems.quantity,OrderItems.price,OrderItems.shipped_at).where(OrderItems.order_id==oid).order_by(OrderItems.order_item_id),
                select(OrderCancellation.cancellation_id,OrderCancellation.status,OrderCancellation.reason,OrderCancellation.reviewed_by,OrderCancellation.review_note,OrderCancellation.closed_by,OrderCancellation.closed_at,OrderCancellation.closure_reason).where(OrderCancellation.order_id==oid).order_by(OrderCancellation.cancellation_id),
                select(StockMovement.kind,StockMovement.quantity,StockMovement.product_id).where(StockMovement.order_id==oid).order_by(StockMovement.movement_id),
                select(Products.product_id,Products.stock).order_by(Products.product_id),
                select(AuditLog.action,AuditLog.status,AuditLog.reason).where(AuditLog.target_id==str(oid),AuditLog.category=='ORDER',AuditLog.status=='SUCCESS').order_by(AuditLog.id))]
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add_all([Roles(role_id=i,name=n) for i,n in [(1,'Admin'),(2,'Seller'),(3,'Customer')]])
            await db.flush()
            db.add_all([Users(user_id=i,username=n,email=n+'@example.com',phone='0',address='fictional',
                role_id=role,password_hash=hash_password('test-only-value')) for i,n,role in
                [(1,'admin',1),(2,'seller',2),(3,'seller2',2),(4,'buyer',3),(5,'other',3)]])
            await db.commit()
        async with csrf_client(env.app) as admin, csrf_client(env.app) as seller, csrf_client(env.app) as seller2, csrf_client(env.app) as buyer, csrf_client(env.app) as other:
            for client,name in [(admin,'admin'),(seller,'seller'),(seller2,'seller2'),(buyer,'buyer'),(other,'other')]:
                check(await client.post('/auth/admin/login' if name=='admin' else '/auth/login',data={'username':name+'@example.com','password':'test-only-value'}))
            async def new_order(client=buyer, owner=seller):
                product = check(await owner.post('/products/',json={'name':'Fictional bean','price':'12.50','stock':10}),201)
                cart = check(await client.post('/cart',json={'product_id':product['product_id'],'quantity':2}),201)
                body = {'checkout_key':str(uuid4()),'items':[{'cart_item_id':cart['cart_item_id'],'quantity':2}],
                    'recipient':{'name':'Fictional','phone':'000','address':'Fictional address'}}
                response = check(await client.post('/orders/',json=body),201)
                assert check(await client.get('/orders/checkout-result/'+body['checkout_key']))['order']['order_id'] == response['order_id']
                return response['order_id'],product['product_id']
            async def request(oid, client=buyer):
                return check(await client.post(f'/orders/{oid}/cancellation-requests',json={'reason':' original reason '}),201)['cancellation_id']
            async def review(cid, decision='approved', client=seller):
                return await client.patch(f'/orders/cancellation-requests/{cid}',json={'decision':decision,**({'review_note':' declined '} if decision=='rejected' else {})})
            async def special(oid):
                return await admin.post(f'/orders/{oid}/special-cancel',json={'reason':'controlled reason'})
            async def ship(oid):
                return await seller.patch(f'/orders/{oid}/status',json={'status':'已出貨'})
            oid,pid = await new_order()
            before = await snapshot(oid)
            cid = await request(oid)
            after = await snapshot(oid)
            assert after[:2] == before[:2] and after[3:5] == before[3:5]
            check(await ship(oid),409)
            check(await review(cid,client=buyer),403)
            check(await review(cid,client=admin),403)
            check(await review(cid,client=other),403)
            check(await request_response(buyer,oid),409)
            check(await review(cid,'rejected'))
            assert (await snapshot(oid))[3:5] == before[3:5]
            cid = await request(oid, seller)
            check(await review(cid,client=buyer))
            state = await snapshot(oid)
            # The existing stock_returned_at DATETIME rounds to seconds;
            # terminal_at retains microseconds. Both must identify this event.
            assert state[0][0][0] == '已取消' and abs((state[0][0][1]-state[0][0][2]).total_seconds()) < 1
            assert state[3] == [('DEDUCT',2,pid),('RETURN',2,pid)]
            assert dict(state[4])[pid] == 10
            assert check(await buyer.get(f'/orders/{oid}/cancellation-requests'))[0]['reason'] == 'original reason'
            assert len(check(await seller.get(f'/orders/{oid}/cancellation-requests'))) == 2
            assert len(check(await admin.get(f'/orders/{oid}/cancellation-requests'))) == 2
            check(await other.get(f'/orders/{oid}/cancellation-requests'),403)
            with monkeypatch.context() as patch:
                patch.setattr(service,'record_required_action',AsyncMock(side_effect=RuntimeError('injected read audit failure')))
                response = await admin.get(f'/orders/{oid}/cancellation-requests')
                check(response,503)
                assert 'original reason' not in response.text
            check(await review(cid,client=buyer))
            assert await snapshot(oid) == state
            check(await review(cid,'rejected',buyer),409)
            check(await special(oid),409)
            # Both parties request concurrently: one pending, one conflict.
            oid,pid = await new_order()
            responses = await race(lambda:request_response(buyer,oid),lambda:request_response(seller,oid))
            assert sorted(r.status_code for r in responses) == [201,409]
            app = check(await buyer.get(f'/orders/{oid}/cancellation-requests'))[0]
            assert len((await snapshot(oid))[2]) == 1
            reviewer = seller if app['requested_by']==4 else buyer
            responses = await race(lambda:review(app['cancellation_id'],client=reviewer),lambda:review(app['cancellation_id'],'rejected',reviewer))
            assert sorted(r.status_code for r in responses) == [200,409]
            state = await snapshot(oid)
            assert len([x for x in state[3] if x[0]=='RETURN']) in (0,1)
            # Duplicate approval, approval/special, special/shipping.
            for kind in ('duplicate','special','shipping','special_shipping','special_duplicate'):
                oid,pid = await new_order()
                cid = await request(oid) if kind not in ('special_shipping','special_duplicate') else None
                if kind == 'duplicate':
                    operations = (lambda:review(cid),lambda:review(cid))
                elif kind == 'special':
                    operations = (lambda:review(cid),lambda:special(oid))
                elif kind == 'shipping':
                    operations = (lambda:review(cid),lambda:ship(oid))
                elif kind == 'special_shipping':
                    operations = (lambda:special(oid),lambda:ship(oid))
                else:
                    operations = (lambda:special(oid),lambda:special(oid))
                responses = await race(*operations)
                assert sorted(r.status_code for r in responses) == ([200,200] if kind=='duplicate' else [200,409])
                state = await snapshot(oid)
                returns = [x for x in state[3] if x[0]=='RETURN']
                if state[0][0][0] == '已取消':
                    assert returns == [('RETURN',2,pid)] and dict(state[4])[pid]==10
                    assert all(row[-1] is None for row in state[1])
                else:
                    assert state[0][0][0] == '已出貨' and not returns and dict(state[4])[pid]==8
                    assert all(row[-1] is not None for row in state[1])
                if state[2] and state[2][0][1]=='closed_by_admin':
                    assert state[2][0][2]=='original reason' and state[2][0][5]==1
            # Special cancellation records cause even when no application exists.
            oid,pid = await new_order()
            assert check(await special(oid))['cancellation'] is None
            assert (await snapshot(oid))[5][-1] == ('SPECIAL_CANCEL','SUCCESS','controlled reason')
            # Shipping and completion return only the summary, with terminal time.
            oid,pid = await new_order()
            check(await admin.patch(f'/orders/{oid}/status',json={'status':'已出貨'}),403)
            check(await seller2.patch(f'/orders/{oid}/status',json={'status':'已出貨'}),403)
            before = await snapshot(oid)
            with monkeypatch.context() as patch:
                patch.setattr(service,'record_required_action',AsyncMock(side_effect=RuntimeError('injected audit failure')))
                check(await ship(oid),503)
            assert await snapshot(oid)==before
            data = check(await ship(oid))
            assert 'recipient' not in data and 'items' not in data
            check(await seller.patch(f'/orders/{oid}/status',json={'status':'已完成'}),403)
            before = await snapshot(oid)
            with monkeypatch.context() as patch:
                patch.setattr(service,'record_required_action',AsyncMock(side_effect=RuntimeError('injected audit failure')))
                check(await admin.patch(f'/orders/{oid}/status',json={'status':'已完成'}),503)
            assert await snapshot(oid)==before
            check(await admin.patch(f'/orders/{oid}/status',json={'status':'已完成'}))
            state = await snapshot(oid)
            assert state[0][0][2] and dict(state[4])[pid]==8
            check(await request_response(buyer,oid),409)
            # Request/rejection audit failures preserve both original history
            # and inventory; no invisible pending or decided application.
            oid,pid = await new_order()
            before = await snapshot(oid)
            with monkeypatch.context() as patch:
                patch.setattr(service,'record_required_action',AsyncMock(side_effect=RuntimeError('injected audit failure')))
                check(await request_response(buyer,oid),503)
            assert await snapshot(oid)==before
            cid = await request(oid)
            before = await snapshot(oid)
            with monkeypatch.context() as patch:
                patch.setattr(service,'record_required_action',AsyncMock(side_effect=RuntimeError('injected audit failure')))
                check(await review(cid,'rejected'),503)
            assert await snapshot(oid)==before
            oid,pid = await new_order()
            await request(oid)
            before = await snapshot(oid)
            with monkeypatch.context() as patch:
                patch.setattr(service,'record_required_action',AsyncMock(side_effect=RuntimeError('injected special audit failure')))
                check(await special(oid),503)
            assert await snapshot(oid)==before
            # Ledger evidence and legacy restrictions, with no partial changes.
            for fault in ('missing','quantity','product','order','return','overflow','legacy','missing_seller','missing_product','invalid_quantity'):
                oid,pid = await new_order()
                cid = await request(oid)
                async with sessions() as db:
                    row = (await db.execute(select(StockMovement).where(StockMovement.order_id==oid))).scalar_one()
                    if fault=='missing': await db.delete(row)
                    elif fault=='quantity': row.quantity=1
                    elif fault=='product': row.product_id=1 if pid!=1 else 2
                    elif fault=='order': row.order_id=1
                    elif fault=='return': db.add(StockMovement(order_id=oid,order_item_id=row.order_item_id,product_id=pid,kind='RETURN',quantity=2,actor_id=1,created_at=service._now()))
                    elif fault=='overflow': (await db.get(Products,pid)).stock=2147483647
                    elif fault=='legacy': (await db.get(Orders,oid)).seller_id=None
                    else:
                        line = (await db.execute(select(OrderItems).where(OrderItems.order_id==oid))).scalar_one()
                        if fault=='missing_seller': line.seller_id=None
                        elif fault=='missing_product': line.product_id=None
                        else: line.quantity=0
                    await db.commit()
                before = await snapshot(oid)
                r = await special(oid) if fault in ('legacy','missing_seller') else await review(cid)
                assert check(r,409)['code']=='STOCK_EVIDENCE_REQUIRED'
                assert await snapshot(oid)==before
            # Inject actual FK/UNIQUE errors on RETURN and faults after stock
            # flush, required Audit and Commit. No business success can survive.
            for fault in ('fk','unique','midway','audit','audit_flush','commit'):
                oid,pid = await new_order()
                cid = await request(oid)
                before = await snapshot(oid)
                original_return, original_audit = service.return_order_stock, service.record_required_action
                with monkeypatch.context() as patch:
                    if fault in ('fk','unique','midway'):
                        async def broken(db,actor,order,items):
                            if fault == 'fk':
                                from types import SimpleNamespace
                                from sqlalchemy.exc import IntegrityError
                                with pytest.raises(IntegrityError) as error:
                                    await original_return(db,SimpleNamespace(user_id=99999),order,items)
                                assert error.value.orig.args[0] == 1452
                                raise error.value
                            await original_return(db,actor,order,items)
                            if fault=='midway': raise RuntimeError('injected middle failure')
                            db.add(StockMovement(order_id=order.order_id,order_item_id=items[0].order_item_id,
                                product_id=pid,kind='RETURN',quantity=2,actor_id=actor.user_id,created_at=service._now()))
                            from sqlalchemy.exc import IntegrityError
                            with pytest.raises(IntegrityError) as error:
                                await db.flush()
                            assert error.value.orig.args[0] == 1062
                            raise error.value
                        patch.setattr(service,'return_order_stock',broken)
                    elif fault=='audit':
                        patch.setattr(service,'record_required_action',AsyncMock(side_effect=RuntimeError('injected audit failure')))
                    elif fault=='audit_flush':
                        async def invalid_audit(db,*args,**kwargs):
                            await original_audit(db,*args,**kwargs)
                            db.add(AuditLog(category=None,action='CANCELLATION_REVIEW',status='SUCCESS'))
                            from sqlalchemy.exc import IntegrityError
                            with pytest.raises(IntegrityError) as error:
                                await db.flush()
                            assert error.value.orig.args[0]==1048
                            raise error.value
                        patch.setattr(service,'record_required_action',invalid_audit)
                    else:
                        from sqlalchemy.ext.asyncio import AsyncSession
                        original_commit = AsyncSession.commit
                        async def failed_commit(db):
                            if db.info.get('fail_commit'):
                                raise RuntimeError('injected commit failure')
                            return await original_commit(db)
                        async def mark(db,*args,**kwargs):
                            await original_audit(db,*args,**kwargs)
                            db.info['fail_commit']=True
                        patch.setattr(service,'record_required_action',mark)
                        patch.setattr(AsyncSession,'commit',failed_commit)
                    check(await review(cid),503)
                assert await snapshot(oid)==before
            # Real InnoDB lock errors, not injected SQLAlchemy exceptions.
            # The blocker is rolled back in every path, including assertions.
            for kind, expected_error in (('timeout',1205),('deadlock',1213)):
                oid,pid = await new_order()
                cid = await request(oid)
                before = await snapshot(oid)
                ready, connection_ids, observed = asyncio.Event(), {}, []
                original_return = service.return_order_stock
                async def waiting_return(db,actor,order,items):
                    await db.execute(text('SET SESSION innodb_lock_wait_timeout=1' if kind=='timeout'
                        else 'SET SESSION innodb_lock_wait_timeout=10'))
                    connection_ids['reviewer'] = (await db.execute(text('SELECT CONNECTION_ID()'))).scalar_one()
                    ready.set()
                    try:
                        await original_return(db,actor,order,items)
                    except Exception as error:
                        if getattr(error,'orig',None) is not None:
                            observed.append(error.orig.args[0])
                        raise
                with monkeypatch.context() as patch:
                    patch.setattr(service,'return_order_stock',waiting_return)
                    async with sessions() as blocker:
                        connection_ids['blocker'] = (await blocker.execute(text('SELECT CONNECTION_ID()'))).scalar_one()
                        if kind=='timeout':
                            await blocker.execute(select(Products.product_id).where(Products.product_id==pid).with_for_update())
                        else:
                            # Give the blocking transaction more undo work so
                            # InnoDB selects the read-only reviewer as victim.
                            await blocker.execute(text('UPDATE products SET stock=stock+1 WHERE stock<2147483647'))
                        task = asyncio.create_task(review(cid))
                        try:
                            await asyncio.wait_for(ready.wait(),10)
                            if kind=='deadlock':
                                blocked = False
                                for _ in range(100):
                                    async with sessions() as observer:
                                        blocked = bool((await observer.execute(text('''SELECT COUNT(*)
                                            FROM performance_schema.data_lock_waits w
                                            JOIN information_schema.innodb_trx r ON r.trx_id=w.REQUESTING_ENGINE_TRANSACTION_ID
                                            JOIN information_schema.innodb_trx b ON b.trx_id=w.BLOCKING_ENGINE_TRANSACTION_ID
                                            WHERE r.trx_mysql_thread_id=:reviewer AND b.trx_mysql_thread_id=:blocker'''),connection_ids)).scalar_one())
                                    if blocked: break
                                    await asyncio.sleep(.02)
                                assert blocked, 'Reviewer must actually wait on blocker before creating the cycle'
                                await asyncio.wait_for(blocker.execute(select(Orders.order_id).where(Orders.order_id==oid).with_for_update()),15)
                            assert check(await asyncio.wait_for(task,20),503)['code']=='TRANSACTION_RETRY'
                            assert observed == [expected_error], observed
                            await blocker.rollback()
                            # Even a lock timeout must release earlier order
                            # locks by rolling back the entire transaction.
                            async with sessions() as observer:
                                await observer.execute(select(Orders.order_id).where(Orders.order_id==oid).with_for_update(nowait=True))
                                await observer.rollback()
                        finally:
                            await blocker.rollback()
                            if not task.done():
                                await asyncio.wait_for(task,15)
                assert await snapshot(oid)==before
                async with sessions() as db:
                    assert (await db.execute(select(AuditLog.id).where(AuditLog.target_id==str(oid),
                        AuditLog.action=='LIFECYCLE_FAILED',AuditLog.status=='FAIL'))).first()
            # Drop a success response after the real server transaction committed.
            # This is transport fault injection, not a real network/device test.
            import httpx
            for kind in ('ordinary','special'):
                oid,pid = await new_order()
                cid = await request(oid) if kind=='ordinary' else None
                client = seller if kind=='ordinary' else admin
                original_transport = client._transport
                class LoseSuccess(httpx.AsyncBaseTransport):
                    async def handle_async_request(self, request):
                        response = await original_transport.handle_async_request(request)
                        assert response.status_code==200
                        await response.aclose()
                        raise httpx.ReadError('injected response loss',request=request)
                with monkeypatch.context() as patch:
                    patch.setattr(client,'_transport',LoseSuccess())
                    with pytest.raises(httpx.ReadError):
                        await (review(cid) if kind=='ordinary' else special(oid))
                committed = await snapshot(oid)
                assert committed[0][0][0]=='已取消' and dict(committed[4])[pid]==10
                check(await (review(cid) if kind=='ordinary' else special(oid)),200 if kind=='ordinary' else 409)
                assert await snapshot(oid)==committed
            # Product updates serialize with returns rather than losing a write.
            oid,pid = await new_order()
            cid = await request(oid)
            responses = await race(lambda:review(cid),lambda:seller.patch(f'/products/{pid}',json={'stock':20}))
            assert all(r.status_code==200 for r in responses)
            assert dict((await snapshot(oid))[4])[pid] in (20,22)
            # Historical mixed orders never enter general cancellation. Admin
            # returns the whole order only with genuine per-line evidence.
            oid,pid = await new_order()
            other_order,other_pid = await new_order(owner=seller2)
            async with sessions() as db:
                order = await db.get(Orders,oid)
                order.seller_id=None
                other_line = (await db.execute(select(OrderItems).where(OrderItems.order_id==other_order))).scalar_one()
                other_movement = (await db.execute(select(StockMovement).where(StockMovement.order_id==other_order))).scalar_one()
                other_line.order_id=oid
                other_movement.order_id=oid
                await db.commit()
            check(await request_response(buyer,oid),409)
            assert check(await request_response(seller,oid),409)['code']=='LEGACY_ORDER_RESTRICTED'
            before = await snapshot(oid)
            assert check(await special(oid),409)['code']=='STOCK_EVIDENCE_REQUIRED'
            assert await snapshot(oid)==before
            # Separately confirmed historical fixture, never a Migration or
            # client-supplied evidence string. Preserve it on each RETURN.
            async with sessions() as db:
                deductions = (await db.execute(select(StockMovement).where(StockMovement.order_id==oid))).scalars().all()
                for deduction in deductions:
                    deduction.evidence_ref='approved-fixture-reconciliation'
                await db.commit()
            check(await special(oid))
            state = await snapshot(oid)
            assert len([r for r in state[3] if r[0]=='RETURN'])==2
            assert dict(state[4])[pid]==dict(state[4])[other_pid]==10
            assert all(row[5] is None for row in state[1])
            async with sessions() as db:
                assert (await db.execute(select(StockMovement.evidence_ref).where(
                    StockMovement.order_id==oid,StockMovement.kind=='RETURN'))).scalars().all() == ['approved-fixture-reconciliation']*2
            # Session revocation alone (no role/active/version change) is also
            # checked under lock before a mutation, including special cancel.
            oid,pid = await new_order()
            before = await snapshot(oid)
            async with sessions() as db:
                token = (await db.execute(select(RefreshToken).where(RefreshToken.user_id==1))).scalar_one()
                token.is_revoked=True
                await db.commit()
            check(await special(oid),401)
            assert await snapshot(oid)==before
            check(await admin.post('/auth/admin/login',data={'username':'admin@example.com','password':'test-only-value'}))
            # Revoke only the Session after initial authentication, before the
            # locked revalidation; no role/active/version change masks this case.
            oid,pid = await new_order()
            cid = await request(oid)
            before = await snapshot(oid)
            entered, release = asyncio.Event(),asyncio.Event()
            original_lock = service.lock_actor
            async def pause_actor(*args,**kwargs):
                entered.set()
                await asyncio.wait_for(release.wait(),10)
                return await original_lock(*args,**kwargs)
            with monkeypatch.context() as patch:
                patch.setattr(service,'lock_actor',pause_actor)
                task = asyncio.create_task(review(cid))
                try:
                    await asyncio.wait_for(entered.wait(),10)
                    async with sessions() as db:
                        token = (await db.execute(select(RefreshToken).where(RefreshToken.user_id==2,
                            RefreshToken.is_revoked.is_(False)))).scalar_one()
                        token.is_revoked=True
                        await db.commit()
                finally:
                    release.set()
                    response = await task
                check(response,401)
            assert await snapshot(oid)==before
            check(await seller.post('/auth/login',data={'username':'seller@example.com','password':'test-only-value'}))
            # Backend invalidation checked again after dependencies: hold User
            # lock, queue approval, revoke Session, then release the lock.
            oid,pid = await new_order()
            cid = await request(oid)
            before = await snapshot(oid)
            entered = asyncio.Event()
            async def signal_actor(*args,**kwargs):
                entered.set()
                return await original_lock(*args,**kwargs)
            async with sessions() as blocker:
                user = (await blocker.execute(select(Users).where(Users.user_id==2).with_for_update())).scalar_one()
                with monkeypatch.context() as patch:
                    patch.setattr(service,'lock_actor',signal_actor)
                    task = asyncio.create_task(review(cid))
                    await asyncio.wait_for(entered.wait(),10)
                    user.is_active=False
                    tokens = (await blocker.execute(select(RefreshToken).where(RefreshToken.user_id==2).with_for_update())).scalars().all()
                    for token in tokens: token.is_revoked=True
                    user.token_version += 1
                    await blocker.commit()
                    response = await task
            check(response,401)
            assert await snapshot(oid)==before
            # Environment gate remains in force.
            monkeypatch.setattr(service.settings,'APP_ENV','production')
            check(await special(oid),403)
            assert locked_sql and all(' JOIN ' not in sql for sql in locked_sql)
            for table in ('USERS','REFRESH_TOKENS','ORDERS','ORDER_CANCELLATIONS','ORDER_ITEMS','STOCK_MOVEMENTS','PRODUCTS'):
                assert any('FROM '+table in sql for sql in locked_sql), table
            assert any('ORDER BY PRODUCTS.PRODUCT_ID' in sql for sql in locked_sql)
    finally:
        env.app.dependency_overrides.clear()
        env.app.state.limiter.enabled=True
        await engine.dispose()


async def request_response(client, oid):
    return await client.post(f'/orders/{oid}/cancellation-requests',json={'reason':'original reason'})
