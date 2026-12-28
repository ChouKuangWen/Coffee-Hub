"""Actual InnoDB + TEMP Local restore. Physical-device probe is explicitly a
test double: this suite does NOT certify different physical storage devices.
No daily schemas, GCS, existing image directories, DROP or unencrypted dumps.
"""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
from uuid import uuid4
import pytest
from sqlalchemy import text
from tests.unit.test_account_permissions import isolated_app, csrf_client
from tests.integration.test_audit_retention_mysql import setup, login
from tests.integration.test_checkout_core_mysql import database
from tests.integration.test_recipient_cleanup_mysql import seed

pytestmark = pytest.mark.skipif(not os.getenv('COFFEEHUB_TEST_MYSQL_URL'), reason='No isolated MySQL configured')


def real_gate(env, monkeypatch):
    from app.services import maintenance_service as gate
    from app.core import maintenance_middleware as middleware
    monkeypatch.setattr(gate, 'admission', env.real_admission)
    monkeypatch.setattr(middleware, 'request_admission', env.real_request_admission)
    return gate


def test_maintenance_shared_leases_drain_restart_and_recovery_mysql(isolated_app, monkeypatch):
    asyncio.run(gate_scenario(isolated_app, monkeypatch))


async def gate_scenario(env, monkeypatch):
    gate = real_gate(env, monkeypatch)
    async with setup(env) as (_, sessions):
        entered, release, quiesced = asyncio.Event(), asyncio.Event(), asyncio.Event()
        async def writer():
            async with sessions() as db:
                async with gate.admission(db):
                    await db.execute(text("UPDATE users SET username='drained-writer' WHERE user_id=3"))
                    await db.commit()  # request lease outlives the business commit
                    entered.set()
                    await release.wait()
                    await db.execute(text("UPDATE users SET phone='final-write' WHERE user_id=3"))
                    await db.commit()
        async def controller():
            async with gate.quiesce(sessions):
                quiesced.set()
                async with sessions() as db:
                    assert (await db.execute(text('SELECT phone FROM users WHERE user_id=3'))).scalar_one() == 'final-write'
        task = asyncio.create_task(writer()); await entered.wait()
        control = asyncio.create_task(controller())
        for _ in range(100):
            async with sessions() as db:
                state = (await db.execute(text('SELECT state FROM maintenance_control WHERE id=1'))).scalar_one()
            if state == 'entering': break
            await asyncio.sleep(.01)
        assert state == 'entering' and not quiesced.is_set()
        async with csrf_client(env.app) as client:
            response = await client.post('/orders/', json={})
            assert response.status_code == 503 and response.json()['code'] == 'MAINTENANCE_MODE'
        with pytest.raises(gate.MaintenanceUnavailable):
            async with gate.quiesce(sessions): pass
        release.set(); await task; await control
        async with sessions() as db:
            async with gate.admission(db): pass
        owner = None
        with pytest.raises(RuntimeError):
            async with gate.quiesce(sessions) as owner:
                raise RuntimeError('simulated controller interruption')
        async with sessions() as db:
            state = (await db.execute(text('SELECT state,owner FROM maintenance_control WHERE id=1'))).one()
            assert state == ('recovery_required', owner)
            with pytest.raises(gate.MaintenanceUnavailable):
                async with gate.admission(db): pass
        # Fresh Sessions represent another Worker/restarted process. No local
        # state can reopen it; only the owned explicit recovery verifies it.
        async def verified(): return True
        with pytest.raises(gate.MaintenanceUnavailable):
            await gate.recover(sessions, str(uuid4()), verified)
        await gate.recover(sessions, owner, verified)
        async with sessions() as db:
            assert (await db.execute(text('SELECT @@session.innodb_lock_wait_timeout'))).scalar_one()==50
        async with csrf_client(env.app) as client:
            await login(client, 3)
            assert (await client.get('/cart')).status_code == 200


def test_maintenance_migration_rerun_preserves_closed_state_mysql(isolated_app):
    asyncio.run(migration_scenario())


async def migration_scenario():
    from app.models import Base
    from app.models.audit_log import AuditLog
    spec = importlib.util.spec_from_file_location('maintenance_migration', '../database/migrations/009_maintenance_control.py')
    migration = importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    engine, sessions = await database('coffeehub_maintenance_migration_')
    try:
        async with engine.begin() as conn:
            # Exclude gate to exercise its actual additive DDL, not ORM create.
            await conn.run_sync(lambda sync: Base.metadata.create_all(sync, tables=[t for t in Base.metadata.sorted_tables if t.name != 'maintenance_control']))
            await conn.execute(text('CREATE TABLE schema_migrations(version VARCHAR(100) PRIMARY KEY) ENGINE=InnoDB'))
            assert (await migration.migrate(conn))['missing']
            await migration.migrate(conn, apply=True)
            owner = str(uuid4())
            await conn.execute(text("UPDATE maintenance_control SET state='recovery_required',owner=:o WHERE id=1"), {'o': owner})
            await migration.migrate(conn, apply=True)
            assert (await conn.execute(text('SELECT state,owner FROM maintenance_control WHERE id=1'))).one() == ('recovery_required', owner)
            assert (await conn.execute(text('SELECT COUNT(*) FROM schema_migrations'))).scalar_one() == 1
    finally: await engine.dispose()


async def prepare(env, sessions, root, monkeypatch):
    from app.services import backup_service as backup
    from app.core.config import settings
    async with sessions() as db:
        await db.execute(text('CREATE TABLE schema_migrations(version VARCHAR(100) PRIMARY KEY) ENGINE=InnoDB'))
        for version in backup.REQUIRED_MIGRATIONS:
            await db.execute(text('INSERT INTO schema_migrations(version) VALUES(:v)'), {'v': version})
        await db.commit()
        actual = (await db.execute(text('SELECT DATABASE(),@@server_uuid,@@datadir'))).one()
    monkeypatch.setenv('APP_ENV', 'test')
    for name, value in dict(IMAGE_STORAGE_BACKEND='local', IMAGE_STORAGE_SCOPE='backup-accept', IMAGE_ROOT=str(root)).items():
        monkeypatch.setattr(settings, name, value, raising=False)
    container = 'coffeehub-p4-718afa43-mysql-1'
    info = json.loads(subprocess.run(['docker','inspect',container],capture_output=True,check=True).stdout)[0]
    mount = next(m for m in info['Mounts'] if PurePosixPath(actual[2]).is_relative_to(m['Destination']))
    db_host = str(PurePosixPath(mount['Source']) / PurePosixPath(actual[2]).relative_to(mount['Destination']))
    return dict(environment='test', database=actual[0], server_uuid=actual[1], datadir=actual[2],
        container=container, container_id=info['Id'], compose_project=info['Config']['Labels']['com.docker.compose.project'],
        connection_host=sessions.kw['bind'].url.host, connection_port=sessions.kw['bind'].url.port,
        db_host_root=db_host, image_root=str(root), image_directory_id=[root.stat().st_dev,root.stat().st_ino],
        storage_scope='backup-accept', source_id='isolated-phase5-accept')


def test_encrypted_logical_backup_restore_privacy_sessions_and_core_mysql(isolated_app, monkeypatch, tmp_path):
    asyncio.run(backup_scenario(isolated_app, monkeypatch, tmp_path))


async def backup_scenario(env, monkeypatch, tmp):
    gate = real_gate(env, monkeypatch)
    from app.services import backup_service as backup
    from app.core.backup_storage import verify_destination, read_artifact, decrypt_package, BackupError
    from app.core.local_image_storage import LocalImageStorage
    from cryptography.fernet import Fernet
    from app.models import ImageAsset, Products
    from app.models.refresh_token import RefreshToken
    from sqlalchemy import select
    source, dest, restored = (tmp / name for name in ('source', 'encrypted', 'restored'))
    for path in (source,dest,restored): path.mkdir(mode=0o700)
    async with setup(env) as (_, sessions):
        ids = await seed(sessions, count=3)
        async with sessions() as db:
            # Not yet due at the real backup point; due at the controlled
            # restore clock two days later. No mtime or fabricated terminal.
            await db.execute(text('UPDATE orders SET terminal_at=:at WHERE order_id=:id'),
                {'at':datetime.now(timezone.utc).replace(tzinfo=None)-timedelta(days=89),'id':ids[0]})
            await db.execute(text("UPDATE orders SET recipient_hold=1,recipient_hold_ref='approved-retention-hold' WHERE order_id=:id"),{'id':ids[1]})
            await db.commit()
        async with csrf_client(env.app) as client:
            await login(client,3)  # real old session must be revoked on restore
            old_cookies=list(client.cookies.jar)
        scope = await prepare(env,sessions,source,monkeypatch)
        key = f'coffeehub-managed/test/backup-accept/10/{uuid4()}.png'
        data = b'fictional image bytes for storage consistency'
        import hashlib
        LocalImageStorage(source).upload_bytes(key,data)
        async with sessions() as db:
            db.add(ImageAsset(image_id=str(uuid4()),product_id=10,uploaded_by=2,environment='test',
                storage_backend='local',storage_scope='backup-accept',object_name=key,public_url='/media/'+key,
                content_sha256=hashlib.sha256(data).hexdigest(),content_type='image/png',size_bytes=len(data),
                width=1,height=1,state='ready'))
            await db.execute(text('UPDATE products SET main_image=:url WHERE product_id=10'),{'url':'/media/'+key})
            await db.commit()
        # This injected hardware probe is deliberately NOT a physical-device
        # acceptance result; all SQL, Docker identity, images and IO are real.
        def probe(path): return {'device':'test-destination' if Path(path)==dest else 'test-source','mount':'test-mount'}
        destination = {'root':str(dest),'device':probe(dest),'directory_id':[dest.stat().st_dev,dest.stat().st_ino]}
        def verify(*args,**kwargs): return verify_destination(*args,**kwargs,device_probe=probe)
        events=[]
        async def report(event): events.append(event)
        encryption_key=Fernet.generate_key()
        manifest=await backup.backup(sessions,scope,destination,encryption_key,retry_delay=0,report=report,destination_verifier=verify)
        assert manifest['backup_status']=='verified' and events[-1]['status']=='verified'
        encrypted=read_artifact(dest,manifest['backup_id']+'.chbackup')
        assert b'fictional' not in encrypted and b'CREATE TABLE' not in encrypted
        package=decrypt_package(encrypted,encryption_key)
        # An independent, fresh DB on the approved isolated InnoDB server.
        engine2,sessions2=await database('coffeehub_restore_p5_')
        target=dict(scope, image_root=str(restored), isolated=True)
        async def target_check(actual_sessions, approved_target, original):
            assert actual_sessions is sessions2 and approved_target['isolated']
            assert sessions2.kw['bind'].url.database!=scope['database']
        async def core(s):
            previous=env.app.dependency_overrides.copy()
            env.app.dependency_overrides.clear()
            try:
                return await backup.validate_core_apis(s,[dict(role_id=r,email=f'audit{i}@example.com',password='isolated-audit-password') for i,r in ((1,1),(2,2),(3,3))])
            finally: env.app.dependency_overrides.update(previous)
        restored_at=datetime.now(timezone.utc)+timedelta(days=2)
        policy={'approval_ref':'isolated-approved-current-policy','valid_on':restored_at.date().isoformat(),
            'holds':{str(ids[1]):'approved-retention-hold'},'cleared':{str(ids[2]):datetime.now(timezone.utc).isoformat()}}
        try:
            with monkeypatch.context() as clock:
                clock.setattr(backup,'now',lambda:restored_at)
                result=await backup.restore(sessions2,package,target,policy,target_verifier=target_check,functional_check=core)
            assert result['status']=='verified'
            async with sessions2() as db:
                rows=(await db.execute(text('SELECT recipient_name,recipient_phone,recipient_address,recipient_cleared_at,total,status_updated_at FROM orders ORDER BY order_id'))).all()
                order=rows[0]
                assert order[:3]==(None,None,None) and order[3] is not None and order[4]==10
                assert rows[1][0]=='fictional name' and rows[1][3] is None
                assert rows[2][:3]==(None,None,None) and rows[2][3] is not None
                assert all(row[5]==datetime(2026,1,1) for row in rows)
                assert (await db.execute(text('SELECT COUNT(*) FROM stock_movements'))).scalar_one()==6
                assert (await db.execute(text('SELECT stock FROM products WHERE product_id=10'))).scalar_one()==8
                assert (await db.execute(text('SELECT COUNT(*) FROM refresh_tokens WHERE is_revoked=0'))).scalar_one()==0
                assert (await db.execute(text('SELECT MIN(token_version) FROM users'))).scalar_one()>=1
                assert (await db.execute(text('SELECT state FROM maintenance_control WHERE id=1'))).scalar_one()=='normal'
            assert LocalImageStorage(restored).inspect_object(key)==hashlib.sha256(data).hexdigest()
            previous=env.app.dependency_overrides.copy()
            async def restored_db():
                async with sessions2() as db: yield db
            env.app.dependency_overrides[env.get_db]=restored_db
            try:
                async with csrf_client(env.app) as old_client:
                    for cookie in old_cookies: old_client.cookies.jar.set_cookie(cookie)
                    assert (await old_client.get('/auth/me')).status_code==401
                    assert (await old_client.post('/auth/refresh-token')).status_code==401
                # Model a version number reused after restoring an older DB.
                # Validly signed test credentials with the CURRENT version must
                # still fail because their original sid is revoked.
                async with sessions2() as db:
                    current_version=(await db.execute(text('SELECT token_version FROM users WHERE user_id=3'))).scalar_one()
                old_access=next(c.value for c in old_cookies if c.name=='access_token')
                payload=env.token.decode_token(old_access,'access')
                collision,_=env.token.create_access_token({'user_id':3,'role_id':3,
                    'session_id':payload['sid'],'token_version':current_version})
                async with csrf_client(env.app) as collision_client:
                    collision_client.cookies.set('access_token',collision)
                    assert (await collision_client.get('/auth/me')).status_code==401
            finally:
                env.app.dependency_overrides.clear();env.app.dependency_overrides.update(previous)
        finally: await engine2.dispose()
        # Wrong device never falls back, at most three fully checked attempts.
        events.clear()
        destination['device']={'device':'wrong','mount':'test-mount'}
        with pytest.raises(BackupError,match='DESTINATION_IDENTITY'):
            await backup.backup(sessions,scope,destination,encryption_key,retry_delay=0,report=report,destination_verifier=verify)
        assert len(events)==3 and all(e['alert'] for e in events)
        assert len(list(dest.glob('*.chbackup')))==1
        async with sessions() as db:
            assert (await db.execute(text('SELECT state FROM maintenance_control WHERE id=1'))).scalar_one()=='normal'


@pytest.mark.parametrize('fault',['terminal','core','hold','image','cleanup_audit','root_changed'])
def test_restore_unknown_terminal_and_failed_core_stay_blocked_mysql(isolated_app, monkeypatch, tmp_path,fault):
    asyncio.run(blocked_scenario(isolated_app,monkeypatch,tmp_path,fault))


async def blocked_scenario(env,monkeypatch,tmp,fault):
    real_gate(env,monkeypatch)
    from app.services import backup_service as backup
    source=tmp/'source';source.mkdir(mode=0o700)
    async with setup(env) as (_,sessions):
        await seed(sessions)
        await prepare(env,sessions,source,monkeypatch)
        async with sessions() as db:
            if fault=='terminal': await db.execute(text('UPDATE orders SET terminal_at=NULL'))
            if fault=='hold': await db.execute(text("UPDATE orders SET recipient_hold=1,recipient_hold_ref='previous-approved-hold'"))
            await db.commit()
            tables,versions=await backup.capture_database(db)
        created=datetime.now(timezone.utc).isoformat()
        package={'manifest':{'format':backup.FORMAT,'backup_status':'verified','migrations':versions,'backup_id':str(uuid4()),
            'created_at':created,'data_point':created,'source_id':'isolated-test','source_identity':'0'*64,'image_identity':'1'*64,
            'destination_device':{'device':'test','mount':'test'},'file_count':0,'image_bytes':0,
            'logical_bytes':sum(len(backup.canonical(t))for t in tables.values()),'encryption':'Fernet',
            'verification':'schema_rows_images','failure_code':None},'tables':tables,'images':{}}
        engine2,sessions2=await database('coffeehub_restore_blocked_')
        images=tmp/'blocked';images.mkdir(mode=0o700)
        identity=images.stat().st_ino
        async def approve(*args):
            if images.stat().st_ino!=identity:raise backup.BackupError('RESTORE_IMAGE_IDENTITY_MISMATCH')
        async def must_not_run(*args):
            if fault=='core': return False
            if fault=='root_changed':
                images.rename(tmp/'previous-restore-root');images.mkdir(mode=0o700)
                return True
            raise AssertionError('core validation before privacy')
        policy={'approval_ref':'test-only','valid_on':datetime.now(timezone.utc).date().isoformat(),'holds':{},'cleared':{}}
        try:
            from app.services import recipient_cleanup_service as cleanup
            if fault=='cleanup_audit':
                from unittest.mock import AsyncMock
                monkeypatch.setattr(cleanup,'record_required_action',AsyncMock(side_effect=RuntimeError('injected cleanup audit failure')))
            if fault=='image': package['images']['missing-image']= 'dGVzdA=='
            match={'terminal':'TERMINAL_TIME','core':'CORE_VALIDATION','hold':'HOLD_REVIEW','image':'MANIFEST_OR_SCHEMA','cleanup_audit':'RECIPIENT_CLEANUP_FAILED','root_changed':'IMAGE_IDENTITY_MISMATCH'}[fault]
            with pytest.raises((backup.BackupError,cleanup.RecipientCleanupFailed),match=match):
                await backup.restore(sessions2,package,{'image_root':str(images),'storage_scope':'backup-accept','environment':'test'},policy,target_verifier=approve,functional_check=must_not_run)
            async with sessions2() as db:
                if fault=='image':
                    assert (await db.execute(text('SELECT COUNT(*) FROM information_schema.tables WHERE TABLE_SCHEMA=DATABASE()'))).scalar_one()==0
                    return
                assert (await db.execute(text('SELECT state FROM maintenance_control WHERE id=1'))).scalar_one()=='restore_blocked'
                if fault=='cleanup_audit':
                    assert (await db.execute(text('SELECT recipient_name FROM orders'))).scalar_one()=='fictional name'
                    assert (await db.execute(text('SELECT COUNT(*) FROM stock_movements'))).scalar_one()==2
                from app.services.maintenance_service import admission,MaintenanceUnavailable
                with pytest.raises(MaintenanceUnavailable):
                    async with admission(db): pass
        finally: await engine2.dispose()


def test_real_upload_two_transactions_are_drained_before_backup_mysql(isolated_app,monkeypatch,tmp_path):
    asyncio.run(upload_drain_scenario(isolated_app,monkeypatch,tmp_path))


async def upload_drain_scenario(env,monkeypatch,root):
    from app.models import Products
    from app.core.local_image_storage import LocalImageStorage
    from app.services import image_service as images
    from io import BytesIO
    from PIL import Image
    import threading
    gate=real_gate(env,monkeypatch)
    for k,v in dict(APP_ENV='test',IMAGE_STORAGE_ENABLED=True,IMAGE_STORAGE_BACKEND='local',
                    IMAGE_ROOT=str(root),IMAGE_STORAGE_SCOPE='drain-test').items():
        monkeypatch.setattr(images.settings,k,v,raising=False)
    started,release=threading.Event(),threading.Event()
    original=LocalImageStorage.upload_bytes
    def delayed(store,key,data):
        started.set()
        if not release.wait(15): raise RuntimeError('test storage wait expired')
        original(store,key,data)
    monkeypatch.setattr(LocalImageStorage,'upload_bytes',delayed)
    async with setup(env) as (_,sessions):
        async with sessions() as db:
            db.add(Products(product_id=10,owner_id=2,name='fictional',price=10,stock=1));await db.commit()
        async with csrf_client(env.app) as seller:
            await login(seller,2)
            data=BytesIO();Image.new('RGB',(2,2),'red').save(data,format='PNG')
            upload=asyncio.create_task(seller.post('/upload/',data={'product_id':10},files={'file':('test.png',data.getvalue(),'image/png')}))
            done=asyncio.Event()
            async def controller():
                async with gate.quiesce(sessions):
                    async with sessions() as db:
                        await gate.assert_drained(db)
                        assert (await db.execute(text('SELECT state FROM image_assets'))).scalar_one()=='ready'
                    done.set()
            try:
                assert await asyncio.to_thread(started.wait,10)
                async with sessions() as db:
                    assert (await db.execute(text('SELECT state FROM image_assets'))).scalar_one()=='uploading'
                control=asyncio.create_task(controller())
                for _ in range(100):
                    async with sessions() as db:
                        state=(await db.execute(text('SELECT state FROM maintenance_control WHERE id=1'))).scalar_one()
                    if state=='entering':break
                    await asyncio.sleep(.01)
                assert state=='entering' and not done.is_set()
                release.set()
                assert (await upload).status_code==200
                await control
                assert done.is_set()
            finally:
                release.set()
                await upload


@pytest.mark.parametrize('state',['uploading','deleting'])
def test_persisted_image_intents_block_backup_after_restart_mysql(isolated_app,monkeypatch,tmp_path,state):
    asyncio.run(intent_scenario(isolated_app,monkeypatch,tmp_path,state))


async def intent_scenario(env,monkeypatch,root,state):
    gate=real_gate(env,monkeypatch)
    from app.models import Products,ImageAsset
    async with setup(env) as (_,sessions):
        async with sessions() as db:
            db.add(Products(product_id=10,owner_id=2,name='fictional',price=10,stock=1));await db.flush()
            db.add(ImageAsset(image_id=str(uuid4()),product_id=10,uploaded_by=2,environment='test',storage_backend='local',
                storage_scope='test',object_name='pending',public_url='pending',content_sha256='0'*64,
                content_type='image/png',size_bytes=1,width=1,height=1,state=state));await db.commit()
        with pytest.raises(gate.MaintenanceUnavailable,match='INTENT_RECONCILIATION'):
            async with gate.quiesce(sessions):
                async with sessions() as db: await gate.assert_drained(db)
        async with sessions() as db:
            assert (await db.execute(text('SELECT state FROM maintenance_control WHERE id=1'))).scalar_one()=='recovery_required'
            assert (await db.execute(text('SELECT state FROM image_assets'))).scalar_one()==state


@pytest.mark.parametrize('fault',['wrong_source','encryption','report','publish'])
def test_backup_failure_retry_bound_and_no_false_success_mysql(isolated_app,monkeypatch,tmp_path,fault):
    asyncio.run(backup_fault_scenario(isolated_app,monkeypatch,tmp_path,fault))


async def backup_fault_scenario(env,monkeypatch,tmp,fault):
    real_gate(env,monkeypatch)
    from app.services import backup_service as backup
    from app.core.backup_storage import verify_destination
    from cryptography.fernet import Fernet
    if fault=='publish':
        original=backup.publish
        def published_then_failed(*args):
            original(*args)
            raise OSError('injected failure after final name publication')
        monkeypatch.setattr(backup,'publish',published_then_failed)
    root,dest=tmp/'images',tmp/'encrypted'
    for p in (root,dest): p.mkdir(mode=0o700)
    async with setup(env) as (_,sessions):
        await seed(sessions)
        scope=await prepare(env,sessions,root,monkeypatch)
        if fault=='wrong_source':scope['server_uuid']=str(uuid4())
        def probe(path):return {'device':'target' if Path(path)==dest else 'source','mount':'test'}
        destination={'root':str(dest),'device':probe(dest),'directory_id':[dest.stat().st_dev,dest.stat().st_ino]}
        def verify(*a,**kw):return verify_destination(*a,**kw,device_probe=probe)
        events=[]
        async def report(event):
            if fault=='report' and event['status']=='verified': raise OSError('test report unavailable')
            events.append(event)
        with pytest.raises(backup.BackupError):
            await backup.backup(sessions,scope,destination,b'invalid-test-format' if fault=='encryption' else Fernet.generate_key(),
                retry_delay=0,report=report,destination_verifier=verify)
        assert len(events)==3 and [e['attempt']for e in events]==[1,2,3]
        assert all(e['status']=='failed' and e['alert'] for e in events)
        assert len(list(dest.glob('*.chbackup')))==0
        if fault in ('report','publish'): assert len(list(dest.glob('.failed-*.partial')))==3
        async with sessions() as db:
            assert (await db.execute(text('SELECT state FROM maintenance_control WHERE id=1'))).scalar_one()==('normal' if fault=='wrong_source' else 'recovery_required')
            assert (await db.execute(text('SELECT stock FROM products WHERE product_id=10'))).scalar_one()==8


def test_host_command_durable_safe_reports_and_real_device_refusal_mysql(isolated_app,monkeypatch,tmp_path):
    asyncio.run(command_scenario(isolated_app,monkeypatch,tmp_path))


async def command_scenario(env,monkeypatch,tmp):
    from types import SimpleNamespace
    from cryptography.fernet import Fernet
    from app.core.backup_storage import BackupError
    real_gate(env,monkeypatch)
    images,dest,reports=(tmp/name for name in ('images','backups','reports'))
    for root in (images,dest,reports):root.mkdir(mode=0o700)
    async with setup(env) as (_,sessions):
        scope=await prepare(env,sessions,images,monkeypatch)
        approved={'source':scope,'report_root':str(reports),'retry_delay':0,
            'destinations':[{'root':str(dest),'directory_id':[dest.stat().st_dev,dest.stat().st_ino],
                'device':{'device':'unapproved-test-disk','mount':'unapproved-test-mount'}}]}
        monkeypatch.setenv('COFFEEHUB_BACKUP_APPROVED_SCOPE',json.dumps(approved))
        monkeypatch.setenv('COFFEEHUB_BACKUP_DATABASE_URL',sessions.kw['bind'].url.render_as_string(hide_password=False))
        monkeypatch.setenv('COFFEEHUB_BACKUP_ENABLED','true')
        monkeypatch.setenv('COFFEEHUB_BACKUP_KEY',Fernet.generate_key().decode())
        spec=importlib.util.spec_from_file_location('backup_command','scripts/backup_restore.py')
        command=importlib.util.module_from_spec(spec);spec.loader.exec_module(command)
        args=SimpleNamespace(command='status',apply=False)
        assert (await command.run(args))['state']=='normal'
        args.command='backup';args.apply=True
        with pytest.raises(BackupError):await command.run(args)
        approved['restore']={'isolated':True,'database':'coffeehub_not_created_'+uuid4().hex}
        monkeypatch.setenv('COFFEEHUB_BACKUP_APPROVED_SCOPE',json.dumps(approved))
        monkeypatch.setenv('COFFEEHUB_RESTORE_ENABLED','true')
        args.command='restore';args.confirm_database=approved['restore']['database'];args.artifact=str(uuid4())+'.chbackup'
        with pytest.raises(BackupError,match='VERIFICATION_UNAVAILABLE|DESTINATION_IDENTITY'):
            await command.run(args)
        events=[json.loads(p.read_text(encoding='utf8'))for p in reports.iterdir()]
        failures=[e for e in events if e.get('attempt')]
        assert len(failures)==3 and all(e['status']=='failed' and e['alert'] for e in failures)
        assert list(dest.iterdir())==[]
        serialized=json.dumps(events)
        assert str(images) not in serialized and os.environ['COFFEEHUB_BACKUP_KEY'] not in serialized
        async with sessions() as db:
            assert (await db.execute(text('SELECT state FROM maintenance_control WHERE id=1'))).scalar_one()=='normal'
