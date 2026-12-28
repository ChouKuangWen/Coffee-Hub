"""Phase 5 Audit tests: fresh unique schemas in an explicitly isolated MySQL8.

No database drops, legacy reclassification, production credentials or GCS calls.
Faults still run the real Service/Router and inspect committed InnoDB state.
"""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
import importlib.util
import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, text, func, event
from sqlalchemy.ext.asyncio import AsyncSession
from tests.unit.test_account_permissions import isolated_app, csrf_client
from tests.integration.test_checkout_core_mysql import database

pytestmark = pytest.mark.skipif(not os.getenv('COFFEEHUB_TEST_MYSQL_URL'), reason='No isolated MySQL configured')


@asynccontextmanager
async def setup(env):
    from app.models import Base, Roles, Users
    from app.core.security import hash_password
    engine, sessions = await database('coffeehub_audit_p5_')
    async def get_db():
        async with sessions() as db:
            yield db
    env.app.dependency_overrides[env.get_db] = get_db
    env.app.state.limiter.enabled = False
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add_all([Roles(role_id=i,name=n)for i,n in ((1,'Admin'),(2,'Seller'),(3,'Customer'))])
            await db.flush()
            for i,role in ((1,1),(2,2),(3,3),(4,1)):
                db.add(Users(user_id=i,username=f'audit{i}',email=f'audit{i}@example.com',
                    password_hash=hash_password('isolated-audit-password'),role_id=role,phone='0',address='fictional'))
            await db.commit()
        yield engine, sessions
    finally:
        env.app.dependency_overrides.clear();env.app.state.limiter.enabled = True
        await engine.dispose()


async def login(client, user=1):
    response = await client.post('/auth/admin/login' if user in (1,4) else '/auth/login',
        data={'username':f'audit{user}@example.com','password':'isolated-audit-password'})
    assert response.status_code == 200


async def snapshot(sessions):
    from app.models.audit_log import AuditLog
    async with sessions() as db:
        return (await db.execute(select(AuditLog.id,AuditLog.category,AuditLog.action,AuditLog.retention_class,
            AuditLog.created_at,AuditLog.expires_at,AuditLog.is_held,AuditLog.before_data,AuditLog.reason)
            .order_by(AuditLog.id))).all()


def test_audit_query_contract_and_fail_closed_mysql(isolated_app, monkeypatch):
    asyncio.run(read_scenario(isolated_app,monkeypatch))


async def read_scenario(env, monkeypatch):
    from app.models.audit_log import AuditLog
    from app.services import audit_log_service as audit
    async with setup(env) as (engine,sessions):
        async with sessions() as db:
            db.add(AuditLog(category='ORDER',action='SPECIAL_CANCEL',target_type='ORDER',target_id='10',
                user_id=1,status='SUCCESS',created_at=datetime(2024,2,29),expires_at=datetime(2027,2,28),
                retention_class='HIGH_RISK',reason='controlled reason',request_id='00000000-0000-4000-8000-000000000009',
                before_data={'status':'待出貨','recipient':'private-recipient','password_hash':'private-hash'},
                after_data={'status':'已取消','cookie':'private-cookie'},error_message='private SQL'))
            db.add_all([AuditLog(category='PRODUCT',action='UPDATE',target_id=str(i),status='SUCCESS',
                retention_class='BUSINESS',created_at=datetime(2024,1,1),expires_at=datetime(2025,1,1))for i in (11,12)])
            await db.commit()
        async with csrf_client(env.app) as admin, csrf_client(env.app) as customer:
            assert (await admin.get('/audit-logs')).status_code==401
            await login(admin);await login(customer,3)
            assert (await customer.get('/audit-logs')).json()['code']=='ROLE_FORBIDDEN'
            before=await snapshot(sessions)
            response=await admin.get('/audit-logs',params={'category':'ORDER','action':'SPECIAL_CANCEL','user_id':1,
                'target_type':'ORDER','target_id':'10','status':'SUCCESS',
                'request_id':'00000000-0000-4000-8000-000000000009','since':'2024-02-29T08:00:00+08:00','until':'2024-02-29T00:00:00Z','limit':1})
            assert response.status_code==200,response.text
            out=response.json();assert out['total']==1 and out['page']==1 and out['limit']==1
            assert out['items'][0]['reason']=='controlled reason'
            assert out['items'][0]['created_at']=='2024-02-29T00:00:00Z'
            assert 'private'not in response.text and response.headers['cache-control']=='no-store'
            after=await snapshot(sessions);assert len(after)==len(before)+1
            assert after[-1][1:4]==('SENSITIVE_READ','ADMIN_AUDIT_READ','SENSITIVE_READ')
            assert after[-1][5].year==after[-1][4].year+1
            first=(await admin.get('/audit-logs',params={'category':'PRODUCT','page':1,'limit':1})).json()
            second=(await admin.get('/audit-logs',params={'category':'PRODUCT','page':2,'limit':1})).json()
            assert first['total']==second['total']==2
            assert first['items'][0]['id']>second['items'][0]['id']
            for key,value in {'category':'MISSING','action':'MISSING','user_id':4,'target_type':'MISSING',
                    'target_id':'99999','status':'MISSING','request_id':'missing-request',
                    'since':'2040-01-01T00:00:00Z','until':'2000-01-01T00:00:00Z'}.items():
                filtered=(await admin.get('/audit-logs',params={key:value})).json()
                assert filtered['total']==0 and filtered['items']==[]
            # The query response does not reread its newly committed Audit.
            before_count=len(await snapshot(sessions));out=(await admin.get('/audit-logs',params={'page':100,'limit':1})).json()
            assert out['items']==[] and out['total']==before_count
            out=(await admin.get('/audit-logs',params={'category':"' OR 1=1 --"})).json()
            assert out['total']==0 and out['items']==[]
            for params in ({'page':0},{'limit':101},{'unknown':'private'},{'since':'2024-01-01'},
                    {'since':'2025-01-01T00:00:00Z','until':'2024-01-01T00:00:00Z'}):
                r=await admin.get('/audit-logs',params=params);assert r.status_code==422 and r.json()['code']=='INVALID_INPUT'
            assert (await admin.request('GET','/audit-logs',json={})).status_code==422
            # Real INSERT constraints and actual flush/Commit/rollback failures.
            original=audit.record_required_action
            for fault in ('insert','flush','commit','rollback'):
                before=await snapshot(sessions)
                with monkeypatch.context() as patch:
                    if fault=='insert':
                        async def invalid_insert(db,*args,**kwargs):
                            db.add(AuditLog(category=None,action='ADMIN_AUDIT_READ'))
                            await db.flush()
                        patch.setattr(audit,'record_required_action',invalid_insert)
                    elif fault=='flush':
                        flush=AsyncSession.flush
                        async def fail_flush(db,*args,**kwargs):
                            if any(isinstance(row,AuditLog)and row.action=='ADMIN_AUDIT_READ'for row in db.new):
                                raise RuntimeError('private flush failure')
                            return await flush(db,*args,**kwargs)
                        patch.setattr(AsyncSession,'flush',fail_flush)
                    else:
                        async def mark(db,*args,**kwargs):
                            await original(db,*args,**kwargs);db.info['audit_fail']=True
                        patch.setattr(audit,'record_required_action',mark)
                        commit=AsyncSession.commit
                        async def fail_commit(db):
                            if db.info.get('audit_fail'):raise RuntimeError('private commit failure')
                            return await commit(db)
                        patch.setattr(AsyncSession,'commit',fail_commit)
                        if fault=='rollback':
                            rollback=AsyncSession.rollback
                            async def fail_rollback(db):
                                if db.info.get('audit_fail'):raise RuntimeError('private rollback failure')
                                return await rollback(db)
                            patch.setattr(AsyncSession,'rollback',fail_rollback)
                    r=await admin.get('/audit-logs',params={'category':'ORDER'})
                    assert r.status_code==503 and r.json()['code']=='AUDIT_UNAVAILABLE'
                    assert 'controlled reason'not in r.text and 'private'not in r.text
                assert await snapshot(sessions)==before


def test_audit_cleanup_boundaries_and_inventory_mysql(isolated_app,monkeypatch):
    asyncio.run(cleanup_scenario(isolated_app,monkeypatch))


async def cleanup_scenario(env,monkeypatch):
    from app.models.audit_log import AuditLog
    from app.services import audit_log_service as audit
    from app.services.audit_retention import retention
    from app.core.config import settings
    at=datetime(2025,2,28,12);monkeypatch.setattr(audit,'now',lambda:at)
    monkeypatch.setattr(settings,'AUDIT_DELETE_ENABLED',False,raising=False)
    async with setup(env) as (engine,sessions):
        async with csrf_client(env.app) as admin, csrf_client(env.app) as customer:
            await login(admin);await login(customer,3)
            fixture_ids={}
            async with sessions() as db:
                for name,category,action,created in [('year','SENSITIVE_READ','READ',datetime(2024,2,29,12)),
                        ('three','ORDER','SPECIAL_CANCEL',datetime(2022,2,28,12)),
                        ('security','AUTH','LOGIN_FAILED',at-timedelta(days=90)),
                        ('future','AUTH','LOGIN_FAILED',at-timedelta(days=90)+timedelta(seconds=1)),
                        ('held','SENSITIVE_READ','READ',datetime(2024,2,29,12)),
                        ('unknown','UNRECOGNIZED','UNRECOGNIZED',datetime(2020,1,1)),
                        ('old','SENSITIVE_READ','READ',datetime(2020,1,1)),
                        ('null_time','AUTH','LOGIN_FAILED',None)]:
                    label,expiry=retention(category,action,created)
                    row=AuditLog(category=category,action=action,created_at=created or at,expires_at=expiry,
                        retention_class=label,is_held=name=='held')
                    if name=='unknown':row.retention_class='SECURITY';row.expires_at=at-timedelta(days=1)
                    if name=='old':row.retention_class='HIGH_RISK';row.expires_at=datetime(2023,1,1)
                    db.add(row);await db.flush();fixture_ids[name]=row.id
                await db.commit()
            async with engine.begin() as conn:
                await conn.execute(text('UPDATE audit_logs SET created_at=NULL,expires_at=:at WHERE id=:id'),{'at':at,'id':fixture_ids['null_time']})
            assert (await customer.post('/audit-logs/cleanup',json={})).status_code==403
            import httpx
            async with httpx.AsyncClient(transport=httpx.ASGITransport(env.app),base_url='https://testserver',cookies=admin.cookies)as unsigned:
                response=await unsigned.post('/audit-logs/cleanup',json={})
                assert response.status_code==403 and response.json()['code']=='CSRF_REJECTED'
            r=await admin.post('/audit-logs/cleanup',json={'dry_run':False})
            assert r.status_code==403 and r.json()['code']=='CLEANUP_NOT_ENABLED'
            for body in ({'limit':0},{'limit':101},{'dry_run':'false'},{'AUDIT_DELETE_ENABLED':True}):
                r=await admin.post('/audit-logs/cleanup',json=body);assert r.status_code==422 and r.json()['code']=='INVALID_INPUT'
            assert (await admin.post('/audit-logs/cleanup?limit=1',json={})).status_code==422
            before=await snapshot(sessions)
            monkeypatch.setattr(audit,'now',lambda:at-timedelta(microseconds=1))
            r=await admin.post('/audit-logs/cleanup',json={})
            assert r.json()=={'dry_run':True,'candidates':0,'deleted':0},r.text
            monkeypatch.setattr(audit,'now',lambda:at)
            r=await admin.post('/audit-logs/cleanup',json={});assert r.status_code==200,r.text
            assert r.json()=={'dry_run':True,'candidates':3,'deleted':0}
            after=await snapshot(sessions);assert all(row in after for row in before)
            # Inventory is DB-enforced read-only and contains no raw business JSON.
            spec=importlib.util.spec_from_file_location('audit_inventory',Path('scripts/audit_retention_inventory.py'))
            inventory=importlib.util.module_from_spec(spec);spec.loader.exec_module(inventory)
            before=await snapshot(sessions)
            from types import SimpleNamespace
            with monkeypatch.context() as patch:
                patch.setenv('APP_ENV','test')
                patch.setenv('AUDIT_INVENTORY_DATABASE_URL',engine.url.render_as_string(hide_password=False))
                cli_report=await inventory.run(SimpleNamespace(environment='test',database=engine.url.database,after_id=0,limit=100))
            assert cli_report['dry_run'] and cli_report['requires_manual_approval']
            async with engine.connect() as conn:
                report=await inventory.inspect_rows(conn)
                assert report['dry_run'] and all(r['requires_manual_approval']for r in report['items'])
                legacy=next(r for r in report['items']if r['id']==fixture_ids['old'])
                assert legacy['retention_class']=='HIGH_RISK' and legacy['suggested_retention_class']=='SENSITIVE_READ'
                from sqlalchemy.exc import DBAPIError
                with pytest.raises(DBAPIError):await conn.execute(text('UPDATE audit_logs SET is_held=0'))
                await conn.rollback()
                # This is only the inventory connection; return it to read/write
                # before pooling. The CLI disposes its engine instead.
                await conn.execute(text('SET SESSION TRANSACTION READ WRITE'));await conn.rollback()
            assert await snapshot(sessions)==before
            monkeypatch.setattr(settings,'AUDIT_DELETE_ENABLED',True,raising=False)
            assert (await admin.post('/audit-logs/cleanup',json={'limit':1})).json()=={'dry_run':True,'candidates':1,'deleted':0}
            before=await snapshot(sessions)
            with monkeypatch.context() as patch:
                patch.setattr(audit,'record_required_action',AsyncMock(side_effect=RuntimeError('private cleanup Audit failure')))
                r=await admin.post('/audit-logs/cleanup',json={'dry_run':False})
                assert r.status_code==503 and r.json()['code']=='AUDIT_UNAVAILABLE'
            assert await snapshot(sessions)==before
            for fault in ('commit','rollback'):
                with monkeypatch.context() as patch:
                    original=audit.record_required_action
                    async def marked(db,*args,**kwargs):
                        await original(db,*args,**kwargs);db.info['cleanup_fail']=True
                    patch.setattr(audit,'record_required_action',marked)
                    commit=AsyncSession.commit
                    async def fail_commit(db):
                        if db.info.get('cleanup_fail'):raise RuntimeError('controlled cleanup commit failure')
                        return await commit(db)
                    patch.setattr(AsyncSession,'commit',fail_commit)
                    if fault=='rollback':
                        rollback=AsyncSession.rollback
                        async def fail_rollback(db):
                            if db.info.get('cleanup_fail'):raise RuntimeError('controlled cleanup rollback failure')
                            return await rollback(db)
                        patch.setattr(AsyncSession,'rollback',fail_rollback)
                    r=await admin.post('/audit-logs/cleanup',json={'dry_run':False})
                    assert r.status_code==503 and r.json()['code']=='AUDIT_UNAVAILABLE'
                assert await snapshot(sessions)==before
            r=await admin.post('/audit-logs/cleanup',json={'dry_run':False,'limit':100})
            assert r.json()=={'dry_run':False,'candidates':3,'deleted':3},r.text
            remaining={row[0]for row in await snapshot(sessions)}
            assert all(fixture_ids[name]not in remaining for name in ('year','three','security'))
            assert all(fixture_ids[name]in remaining for name in ('held','future','unknown','old','null_time'))
            assert (await admin.post('/audit-logs/cleanup',json={'dry_run':False})).json()['deleted']==0


def test_audit_hold_and_admin_revocation_races_mysql(isolated_app,monkeypatch):
    asyncio.run(race_scenario(isolated_app,monkeypatch))


async def race_scenario(env,monkeypatch):
    from app.models.audit_log import AuditLog
    from app.models.users import Users
    from app.models.refresh_token import RefreshToken
    from app.services import audit_log_service as audit
    from app.core.config import settings
    at=datetime(2026,1,1);monkeypatch.setattr(audit,'now',lambda:at)
    monkeypatch.setattr(settings,'AUDIT_DELETE_ENABLED',True,raising=False)
    async with setup(env) as (engine,sessions):
        async with csrf_client(env.app) as admin:
            await login(admin)
            async with sessions() as db:
                row=AuditLog(category='AUTH',action='LOGIN_FAILED',retention_class='SECURITY',
                    created_at=at-timedelta(days=90),expires_at=at,is_held=False)
                db.add(row);await db.commit();rid=row.id
            # Hold is committed while the cleanup waits for that exact row lock.
            original=audit.lock_admin;ready=asyncio.Event()
            async def locked(*args,**kwargs):
                await original(*args,**kwargs);ready.set()
            with monkeypatch.context() as patch:
                patch.setattr(audit,'lock_admin',locked)
                async with sessions() as blocker:
                    blocker_id=(await blocker.execute(text('SELECT CONNECTION_ID()'))).scalar_one()
                    await blocker.execute(select(AuditLog).where(AuditLog.id==rid).with_for_update())
                    task=asyncio.create_task(admin.post('/audit-logs/cleanup',json={'dry_run':False}))
                    await asyncio.wait_for(ready.wait(),10)
                    waiting=False
                    for _ in range(100):
                        async with sessions() as observer:
                            waiting=bool((await observer.execute(text('SELECT COUNT(*) FROM performance_schema.data_lock_waits w '
                                'JOIN performance_schema.threads t ON t.THREAD_ID=w.BLOCKING_THREAD_ID '
                                'WHERE t.PROCESSLIST_ID=:id'),{'id':blocker_id})).scalar_one())
                        if waiting:break
                        await asyncio.sleep(.01)
                    assert waiting,'Expected a real InnoDB cleanup/hold lock wait'
                    await blocker.execute(text('UPDATE audit_logs SET is_held=1 WHERE id=:id'),{'id':rid})
                    await blocker.commit();r=await asyncio.wait_for(task,10)
            assert r.status_code==200 and r.json()['deleted']==0,r.text
            async with sessions() as db:assert (await db.get(AuditLog,rid)).is_held
            # An uncommitted release must not be interpreted as permission to
            # delete. A later request may use the committed release after its
            # own current-read revalidation.
            async with sessions() as releaser:
                await releaser.execute(text('UPDATE audit_logs SET is_held=0 WHERE id=:id'), {'id': rid})
                r = await asyncio.wait_for(admin.post('/audit-logs/cleanup', json={'dry_run': False}), 10)
                assert r.status_code == 200 and r.json()['deleted'] == 0
                await releaser.commit()
            r = await admin.post('/audit-logs/cleanup', json={'dry_run': False})
            assert r.status_code == 200 and r.json()['deleted'] == 1
            # Pause after dependency auth but before the locked Admin recheck.
            ready=asyncio.Event();proceed=asyncio.Event()
            async def paused(*args,**kwargs):
                ready.set();await proceed.wait();return await original(*args,**kwargs)
            with monkeypatch.context() as patch:
                patch.setattr(audit,'lock_admin',paused)
                task=asyncio.create_task(admin.get('/audit-logs'))
                await asyncio.wait_for(ready.wait(),10)
                async with sessions() as db:
                    await db.execute(text('UPDATE users SET is_active=0 WHERE user_id=1'));await db.commit()
                proceed.set();r=await asyncio.wait_for(task,10)
            assert r.status_code==403 and 'items'not in r.json()
            async with sessions() as db:
                await db.execute(text('UPDATE users SET is_active=1 WHERE user_id=1'));await db.commit()
            # Revocation without a version change must also be seen after locks.
            ready=asyncio.Event();proceed=asyncio.Event()
            with monkeypatch.context() as patch:
                patch.setattr(audit,'lock_admin',paused)
                task=asyncio.create_task(admin.get('/audit-logs'))
                await asyncio.wait_for(ready.wait(),10)
                async with sessions() as db:
                    await db.execute(text('UPDATE refresh_tokens SET is_revoked=1 WHERE user_id=1'));await db.commit()
                proceed.set();r=await asyncio.wait_for(task,10)
            assert r.status_code==401 and 'items'not in r.json()


def test_cleanup_legacy_prefix_parallel_batches_and_connection_failure_mysql(isolated_app, monkeypatch):
    asyncio.run(cleanup_review_scenario(isolated_app, monkeypatch))


async def cleanup_review_scenario(env, monkeypatch):
    from app.models.audit_log import AuditLog
    from app.services import audit_log_service as audit
    from app.core.config import settings
    at = datetime(2026, 1, 1)
    monkeypatch.setattr(audit, 'now', lambda: at)
    monkeypatch.setattr(settings, 'AUDIT_DELETE_ENABLED', True, raising=False)
    async with setup(env) as (engine, sessions):
        async with csrf_client(env.app) as admin, csrf_client(env.app) as other:
            await login(admin)
            await login(other, 4)
            async with sessions() as db:
                # More than one scan page of plausible but untrusted legacy
                # deadlines must neither authorize deletion nor starve later rows.
                legacy = [AuditLog(category='UNKNOWN', action='UNKNOWN', retention_class='SECURITY',
                    created_at=at-timedelta(days=100), expires_at=at-timedelta(days=1)) for _ in range(101)]
                db.add_all(legacy)
                valid = [AuditLog(category='AUTH', action='LOGIN_FAILED', retention_class='SECURITY',
                    created_at=at-timedelta(days=90), expires_at=at) for _ in range(3)]
                db.add_all(valid)
                await db.commit()
                legacy_ids = {r.id for r in legacy}
                valid_ids = {r.id for r in valid}
            before = await snapshot(sessions)
            r = await admin.post('/audit-logs/cleanup', json={'limit': 1})
            assert r.json() == {'dry_run': True, 'candidates': 1, 'deleted': 0}, r.text
            after = await snapshot(sessions)
            assert all(row in after for row in before)
            # Different Admin Users locks, shared Audit rows: actual concurrent
            # requests must recheck current rows and never double-count deletion.
            responses = await asyncio.gather(
                admin.post('/audit-logs/cleanup', json={'dry_run': False, 'limit': 2}),
                other.post('/audit-logs/cleanup', json={'dry_run': False, 'limit': 2}),
                other.get('/audit-logs', params={'category': 'UNKNOWN'}))
            assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
            assert sum(r.json()['deleted'] for r in responses[:2]) == 3
            assert responses[2].json()['total'] == 101
            assert len(responses[2].json()['items']) == 25
            remaining = {row[0] for row in await snapshot(sessions)}
            assert legacy_ids <= remaining and not valid_ids & remaining
            # A previously held row becomes eligible only after a committed
            # release; a real lock timeout must roll back the cleanup Audit too.
            async with sessions() as db:
                row = AuditLog(category='AUTH', action='LOGIN_FAILED', retention_class='SECURITY',
                    created_at=at-timedelta(days=90), expires_at=at, is_held=True)
                db.add(row)
                await db.commit()
                rid = row.id
            original = audit.lock_admin
            async def timeout_session(db, *args, **kwargs):
                await original(db, *args, **kwargs)
                await db.execute(text('SET SESSION innodb_lock_wait_timeout=1'))
            async with sessions() as blocker:
                await blocker.execute(text('UPDATE audit_logs SET is_held=0 WHERE id=:id'), {'id': rid})
                await blocker.commit()
                await blocker.execute(select(AuditLog).where(AuditLog.id == rid).with_for_update())
                before = await snapshot(sessions)
                with monkeypatch.context() as patch:
                    patch.setattr(audit, 'lock_admin', timeout_session)
                    r = await admin.post('/audit-logs/cleanup', json={'dry_run': False})
                assert r.status_code == 503 and r.json()['code'] == 'AUDIT_UNAVAILABLE', r.text
                assert await snapshot(sessions) == before
                await blocker.rollback()
            assert (await admin.post('/audit-logs/cleanup', json={'dry_run': False})).json()['deleted'] == 1
            # Build a real InnoDB cycle: cleanup owns the lower Audit row and
            # waits for the upper one; a heavier blocker then requests the lower
            # row. InnoDB rolls back the smaller cleanup transaction (1213).
            async with sessions() as db:
                cycle = [AuditLog(category='AUTH', action='LOGIN_FAILED', retention_class='SECURITY',
                    created_at=at-timedelta(days=90), expires_at=at) for _ in range(2)]
                db.add_all(cycle)
                await db.commit()
                low, high = [row.id for row in cycle]
            before = await snapshot(sessions)
            errors = []
            def db_error(context):
                errors.append(getattr(context.original_exception, 'args', (None,))[0])
            event.listen(engine.sync_engine, 'handle_error', db_error)
            try:
                async with sessions() as blocker:
                    # Exact PK locks avoid next-key gaps covering the lower
                    # cycle row before cleanup can acquire it.
                    for legacy_id in sorted(legacy_ids):
                        await blocker.execute(text('UPDATE audit_logs SET status=\'FAIL\' WHERE id=:id'),
                            {'id': legacy_id})
                    await blocker.execute(select(AuditLog).where(AuditLog.id == high).with_for_update())
                    blocker_id = (await blocker.execute(text('SELECT CONNECTION_ID()'))).scalar_one()
                    task = asyncio.create_task(admin.post('/audit-logs/cleanup', json={'dry_run': False}))
                    waiting = False
                    for _ in range(200):
                        async with sessions() as observer:
                            waiting = bool((await observer.execute(text(
                                'SELECT COUNT(*) FROM performance_schema.data_lock_waits w '
                                'JOIN performance_schema.threads t ON t.THREAD_ID=w.BLOCKING_THREAD_ID '
                                'WHERE t.PROCESSLIST_ID=:id'), {'id': blocker_id})).scalar_one())
                        if waiting:
                            break
                        await asyncio.sleep(.01)
                    assert waiting, 'Expected cleanup to wait on the upper Audit row'
                    await blocker.execute(select(AuditLog).where(AuditLog.id == low).with_for_update())
                    await blocker.rollback()
                    r = await asyncio.wait_for(task, 10)
                assert 1213 in errors and r.status_code == 503, (errors, r.text)
                assert r.json()['code'] == 'AUDIT_UNAVAILABLE' and await snapshot(sessions) == before
            finally:
                event.remove(engine.sync_engine, 'handle_error', db_error)
            # Kill the actual connection after the required Audit was flushed.
            # No mocked Commit substitutes for the database connection failure.
            write = audit.record_required_action
            async def disconnected(db, *args, **kwargs):
                await write(db, *args, **kwargs)
                if kwargs.get('action') == 'ADMIN_AUDIT_READ':
                    connection = (await db.execute(text('SELECT CONNECTION_ID()'))).scalar_one()
                    async with engine.connect() as killer:
                        await killer.execute(text(f'KILL CONNECTION {int(connection)}'))
            before = await snapshot(sessions)
            with monkeypatch.context() as patch:
                patch.setattr(audit, 'record_required_action', disconnected)
                r = await admin.get('/audit-logs')
            assert r.status_code == 503 and r.json()['code'] == 'AUDIT_UNAVAILABLE'
            assert 'items' not in r.json() and await snapshot(sessions) == before
