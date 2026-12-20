"""Real isolated MySQL + real temporary local files; no cloud or existing directories."""
import asyncio
import importlib.util
import os
from pathlib import Path
from datetime import datetime, timedelta, timezone
from io import BytesIO
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from PIL import Image
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from tests.unit.test_account_permissions import isolated_app, csrf_client


@pytest.mark.skipif(not os.getenv('COFFEEHUB_TEST_MYSQL_URL'), reason='No isolated MySQL configured')
def test_local_images_mysql(isolated_app, monkeypatch, tmp_path):
    asyncio.run(scenario(isolated_app, monkeypatch, tmp_path))


async def scenario(env, monkeypatch, root):
    from app.models.base import Base
    from app.models.users import Users
    from app.models.roles import Roles
    from app.models.products import Products
    from app.models.image_asset import ImageAsset
    from app.models.audit_log import AuditLog
    from app.core.security import hash_password
    from app.services import image_service, audit_log_service
    from app.core.local_image_storage import LocalImageStorage

    url = make_url(os.environ['COFFEEHUB_TEST_MYSQL_URL'])
    expected = Path(os.environ['COFFEEHUB_TEST_MYSQL_DATADIR']).resolve()
    assert url.host in ('localhost', '127.0.0.1') and url.port not in (None, 3306, 3307)
    assert expected.name.startswith('coffeehub-batch3-')
    bootstrap = create_async_engine(url.set(database=None))
    database = 'coffeehub_local_images_' + uuid4().hex
    try:
        async with bootstrap.begin() as conn:
            assert Path((await conn.execute(text('SELECT @@datadir'))).scalar_one()).resolve() == expected
            await conn.execute(text(f'CREATE DATABASE `{database}` CHARACTER SET utf8mb4'))
    finally:
        await bootstrap.dispose()
    engine = create_async_engine(url.set(database=database))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async def get_db():
        async with sessions() as db:
            yield db
    env.app.dependency_overrides[env.get_db] = get_db
    env.app.state.limiter.enabled = False
    now = [datetime.now(timezone.utc).replace(tzinfo=None)]
    monkeypatch.setattr(image_service, '_now', lambda: now[0])
    monkeypatch.setattr(audit_log_service, 'now', lambda: now[0])
    for name, value in {'APP_ENV': 'test', 'IMAGE_STORAGE_ENABLED': True, 'IMAGE_STORAGE_BACKEND': 'local',
                        'IMAGE_STORAGE_SCOPE': 'isolated-images', 'IMAGE_ROOT': str(root),
                        'IMAGE_DELETE_ENABLED': False}.items():
        monkeypatch.setattr(image_service.settings, name, value, raising=False)
    def check(response, status=200):
        assert response.status_code == status, (response.status_code, response.text)
        return response.json() if status != 204 else None
    async def asset(image_id):
        async with sessions() as db:
            return await db.get(ImageAsset, image_id)
    async def upload(client, pid, fmt='PNG'):
        contents = BytesIO()
        Image.new('RGB', (20, 12), 'red').save(contents, format=fmt)
        return await client.post('/upload/', data={'product_id': str(pid)},
            files={'file': ('untrusted-name.' + image_service.FORMATS[fmt][1], contents.getvalue(), image_service.FORMATS[fmt][0])})
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add_all([Roles(role_id=i, name=n) for i,n in [(1,'Admin'), (2,'Seller'), (3,'Customer')]])
            await db.flush()
            db.add_all([Users(user_id=i, username=n, email=f'{n}@example.com', phone='0', address='test',
                role_id=r, password_hash=hash_password('test-only-value'))
                for i,n,r in [(1,'admin',1), (2,'seller',2), (3,'other',2), (4,'buyer',3)]])
            await db.commit()
        async with csrf_client(env.app) as admin, csrf_client(env.app) as seller, csrf_client(env.app) as other, csrf_client(env.app) as buyer:
            for c,n in [(admin,'admin'), (seller,'seller'), (other,'other'), (buyer,'buyer')]:
                check(await c.post('/auth/admin/login' if n == 'admin' else '/auth/login',
                    data={'username':f'{n}@example.com', 'password':'test-only-value'}))
            pid = check(await seller.post('/products/',json={'name':'local', 'price':'10.00', 'stock':5}),201)['product_id']
            check(await upload(other,pid),403)
            check(await upload(buyer,pid),403)
            check(await seller.post('/upload/cleanup',json={}),403)
            check(await admin.post('/upload/cleanup',json={'dry_run':False}),403)
            check(await admin.post('/upload/cleanup',json={'limit':21}),422)
            check(await admin.post('/upload/cleanup?limit=1',json={}),422)
            contents = BytesIO()
            Image.new('RGB',(4,4)).save(contents,format='PNG')
            invalid = await seller.post('/upload/',data={'product_id':str(pid)},
                files={'file':('fake.jpg',contents.getvalue(),'image/png')})
            assert check(invalid,415)['code'] == 'IMAGE_FORMAT_INVALID'
            check(await seller.post('/upload/?owner_id=2',data={'product_id':str(pid)},
                files={'file':('ok.png',contents.getvalue(),'image/png')}),422)
            check(await seller.post('/upload/',data={'product_id':str(pid),'owner_id':'2'},
                files={'file':('ok.png',contents.getvalue(),'image/png')}),422)
            images = [check(await upload(seller,pid,fmt)) for fmt in ('PNG','JPEG','WEBP')]
            for item in images:
                row = await asset(item['image_id'])
                assert row.storage_backend == 'local' and row.storage_scope == 'isolated-images'
                assert row.bucket is None and row.generation is None and row.cleanup_after is None
                assert item['image_url'] == '/media/' + row.object_name
                assert LocalImageStorage(root).inspect_object(row.object_name) == row.content_sha256
            old,new,orphan = images
            path = f'/products/{pid}'
            check(await seller.patch(path,json={'main_image':old['image_url']}))
            with monkeypatch.context() as patch:
                patch.setattr(image_service,'_audit',AsyncMock(side_effect=RuntimeError('audit unavailable')))
                check(await seller.patch(path,json={'main_image':new['image_url']}),500)
            assert check(await seller.get(path))['main_image'] == old['image_url']
            assert (await asset(old['image_id'])).cleanup_after is None
            check(await seller.patch(path,json={'main_image':new['image_url']}))
            deadline = (await asset(old['image_id'])).cleanup_after
            assert deadline >= now[0] + timedelta(days=30)
            monkeypatch.setattr(image_service.settings,'IMAGE_DELETE_ENABLED',True)
            now[0] += timedelta(days=29)
            assert check(await admin.post('/upload/cleanup',json={'dry_run':False}))['deleted'] == 0
            check(await seller.patch(path,json={'main_image':old['image_url']}))
            assert (await asset(old['image_id'])).cleanup_after is None
            now[0] += timedelta(days=2)
            check(await seller.patch(path,json={'main_image':new['image_url']}))
            assert (await asset(old['image_id'])).cleanup_after >= now[0] + timedelta(days=30)
            # Interrupted storage publication leaves a traceable intent, never a false ready.
            with monkeypatch.context() as patch:
                def fail(*args):
                    raise OSError('rename unavailable')
                patch.setattr(LocalImageStorage,'upload_bytes',fail)
                failed = check(await upload(seller,pid),503)
                assert failed['code'] == 'STORAGE_UNAVAILABLE'
            async with sessions() as db:
                failed_asset = (await db.execute(select(ImageAsset).where(ImageAsset.state=='uploading'))).scalar_one()
                assert failed_asset.cleanup_after is None and failed_asset.last_error == 'UPLOAD_UNCONFIRMED'
            # Independent Sessions race association against due cleanup. Either winner is safe.
            now[0] += timedelta(days=31)
            cleanup, association = await asyncio.gather(
                admin.post('/upload/cleanup',json={'dry_run':False}),
                seller.patch(path,json={'main_image':old['image_url']}))
            check(cleanup)
            assert association.status_code in (200,409)
            row = await asset(old['image_id'])
            product = check(await seller.get(path))
            if association.status_code == 200:
                assert row.state == 'ready' and row.cleanup_after is None
                assert LocalImageStorage(root).inspect_object(row.object_name)
            else:
                assert row.state in ('deleting','deleted') and product['main_image'] != old['image_url']
            assert (await asset(orphan['image_id'])).state == 'ready'
            assert (await asset(orphan['image_id'])).cleanup_after is None
            # A different scope cannot claim or delete local files.
            with monkeypatch.context() as patch:
                patch.setattr(image_service.settings,'IMAGE_STORAGE_SCOPE','other-images')
                assert check(await admin.post('/upload/cleanup',json={'dry_run':False}))['candidates'] == 0
                response = await seller.patch(path,json={'sub_images':[orphan['image_url']]})
                assert check(response,409)['code'] == 'IMAGE_REFERENCE_INVALID'
            check(await seller.patch(path,json={'main_image':new['image_url'],'sub_images':[orphan['image_url']]}))
            with monkeypatch.context() as patch:
                patch.setattr(image_service.settings,'IMAGE_STORAGE_SCOPE','other-images')
                swapped = await seller.patch(path,json={'main_image':orphan['image_url'],'sub_images':[new['image_url']]})
                assert check(swapped,409)['code'] == 'IMAGE_REFERENCE_INVALID'
            check(await seller.patch(path,json={'sub_images':[]}))
            # Physical delete succeeded but audit finalization failed: retry accepts only same missing object.
            check(await seller.patch(path,json={'main_image':orphan['image_url']}))
            check(await seller.patch(path,json={'main_image':new['image_url']}))
            now[0] += timedelta(days=31)
            original_audit = image_service._audit
            async def fail_complete(db, request, actor_id, action, *args, **kwargs):
                if action == 'IMAGE_DELETE_COMPLETE':
                    raise RuntimeError('completion unavailable')
                await original_audit(db,request,actor_id,action,*args,**kwargs)
            with monkeypatch.context() as patch:
                patch.setattr(image_service,'_audit',fail_complete)
                assert check(await admin.post('/upload/cleanup',json={'dry_run':False}))['failed'] >= 1
            row = await asset(orphan['image_id'])
            assert row.state == 'deleting' and LocalImageStorage(root).inspect_object(row.object_name) is None
            now[0] += timedelta(hours=25)
            check(await admin.post('/upload/cleanup',json={'dry_run':False}))
            assert (await asset(orphan['image_id'])).state == 'deleted'
            # A hold committed precisely after DELETE_INTENT must win before
            # touching storage. This reproduces the formerly unlocked window.
            held = check(await upload(seller,pid))
            check(await seller.patch(path,json={'main_image':held['image_url']}))
            check(await seller.patch(path,json={'main_image':new['image_url']}))
            now[0] += timedelta(days=31)
            from sqlalchemy.ext.asyncio import AsyncSession
            original_commit = AsyncSession.commit
            fired = []
            async def hold_after_intent(db):
                applies = not fired and any(isinstance(row,ImageAsset) and row.image_id==held['image_id']
                    and row.state=='deleting' for row in db.identity_map.values())
                await original_commit(db)
                if applies:
                    fired.append(True)
                    async with sessions() as external:
                        row = await external.get(ImageAsset,held['image_id'])
                        row.is_held = True
                        await original_commit(external)
            with monkeypatch.context() as patch:
                patch.setattr(AsyncSession,'commit',hold_after_intent)
                assert check(await admin.post('/upload/cleanup',json={'dry_run':False}))['skipped'] >= 1
            assert fired
            row = await asset(held['image_id'])
            assert row.is_held and row.state=='deleting'
            assert LocalImageStorage(root).inspect_object(row.object_name) == row.content_sha256
            # A deleting asset remains unavailable for new references.
            check(await seller.patch(path,json={'main_image':new['image_url'],'sub_images':[held['image_url']]}),409)
            # Admin revocation in the same window must also prevent physical deletion.
            async with sessions() as db:
                row = await db.get(ImageAsset,held['image_id'])
                row.is_held = False
                row.cleanup_after = now[0] - timedelta(seconds=1)
                await db.commit()
            fired.clear()
            async def revoke_after_intent(db):
                applies = not fired and any(isinstance(row,ImageAsset) and row.image_id==held['image_id']
                    and row.state=='deleting' for row in db.identity_map.values())
                await original_commit(db)
                if applies:
                    fired.append(True)
                    async with sessions() as external:
                        account = await external.get(Users,1)
                        account.token_version += 1
                        await original_commit(external)
            with monkeypatch.context() as patch:
                patch.setattr(AsyncSession,'commit',revoke_after_intent)
                check(await admin.post('/upload/cleanup',json={'dry_run':False}),401)
            assert fired and LocalImageStorage(root).inspect_object(row.object_name) == row.content_sha256
            # Migration read-only inspection accepts already-scoped local rows without inventing buckets.
            spec = importlib.util.spec_from_file_location('image_migration_local','../database/migrations/006_image_storage.py')
            migration = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(migration)
            async with engine.connect() as conn:
                assert (await migration.migrate(conn))['unresolved'] == []
                await conn.execute(text("CREATE TABLE IF NOT EXISTS schema_migrations "
                                        "(version VARCHAR(100) PRIMARY KEY, applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"))
                await conn.execute(text("ALTER TABLE image_assets MODIFY storage_backend VARCHAR(10) NULL, "
                    "MODIFY storage_scope VARCHAR(100) NULL, DROP INDEX uq_image_asset_object, "
                    "ADD UNIQUE KEY uq_image_asset_object(bucket,object_name)"))
                legacy_id = new['image_id']
                legacy_key = f'coffeehub-managed/test/{pid}/{legacy_id}.webp'
                legacy_url = f'https://storage.googleapis.com/approved-old-bucket/{legacy_key}'
                await conn.execute(text("UPDATE image_assets SET storage_backend=NULL,storage_scope=NULL,"
                    "bucket='approved-old-bucket',object_name=:key,public_url=:url,generation=42 WHERE image_id=:id"),
                    {'key':legacy_key,'url':legacy_url,'id':legacy_id})
                await conn.commit()
                report = await migration.migrate(conn)
                assert report['unresolved'] == [legacy_id]
                with pytest.raises(ValueError,match='UNRESOLVED_IMAGE_SOURCES'):
                    await migration.migrate(conn,apply=True)
                await conn.rollback()
                assert (await conn.execute(text('SELECT public_url FROM image_assets WHERE image_id=:id'),
                    {'id':legacy_id})).scalar_one() == legacy_url
                await migration.migrate(conn,approved_buckets=['approved-old-bucket'],apply=True)
                await migration.migrate(conn,apply=True)
                result = (await conn.execute(text("SELECT storage_backend,storage_scope,bucket,generation,public_url "
                    "FROM image_assets WHERE image_id=:id"),{'id':legacy_id})).one()
                assert tuple(result) == ('gcs','approved-old-bucket','approved-old-bucket',42,legacy_url)
                # A same-name non-unique index cannot be mistaken for UNIQUE.
                await conn.execute(text("ALTER TABLE image_assets DROP INDEX uq_image_asset_object, "
                    "ADD INDEX uq_image_asset_object(storage_backend,environment,storage_scope,object_name)"))
                with pytest.raises(ValueError,match='UNEXPECTED_IMAGE_IDENTITY_INDEX'):
                    await migration.migrate(conn,apply=True)
                await conn.rollback()
                # Reject an already-scoped but untrusted URL before changing nullable columns.
                await conn.execute(text("ALTER TABLE image_assets DROP INDEX uq_image_asset_object, "
                    "ADD UNIQUE KEY uq_image_asset_object(storage_backend,environment,storage_scope,object_name), "
                    "MODIFY storage_scope VARCHAR(100) NULL"))
                await conn.execute(text("UPDATE image_assets SET public_url='https://untrusted.invalid/image.png' "
                    "WHERE image_id=:id"),{'id':legacy_id})
                await conn.commit()
                with pytest.raises(ValueError,match='UNRESOLVED_IMAGE_SOURCES'):
                    await migration.migrate(conn,apply=True)
                await conn.rollback()
                nullable = (await conn.execute(text("SELECT IS_NULLABLE FROM information_schema.columns "
                    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='image_assets' AND COLUMN_NAME='storage_scope'"))).scalar_one()
                assert nullable == 'YES'
                await conn.execute(text("UPDATE image_assets SET public_url=:url WHERE image_id=:id"),
                    {'url':legacy_url,'id':legacy_id})
                await conn.commit()
                await migration.migrate(conn,apply=True)
                # Simulate an old NULL-bucket index permitting duplicate Local identities.
                await conn.execute(text("ALTER TABLE image_assets DROP INDEX uq_image_asset_object, "
                    "ADD UNIQUE KEY uq_image_asset_object(bucket,object_name)"))
                duplicate = str(uuid4())
                await conn.execute(text("INSERT INTO image_assets "
                    "(image_id,product_id,uploaded_by,environment,storage_backend,storage_scope,bucket,object_name,public_url,"
                    "content_sha256,generation,content_type,size_bytes,width,height,state,cleanup_attempts,is_held) "
                    "SELECT :id,product_id,uploaded_by,environment,storage_backend,storage_scope,bucket,object_name,"
                    "CONCAT('/media/duplicate-',:id),content_sha256,generation,content_type,size_bytes,width,height,"
                    "state,cleanup_attempts,is_held FROM image_assets WHERE image_id=:original"),
                    {'id':duplicate,'original':orphan['image_id']})
                await conn.commit()
                with pytest.raises(ValueError,match='DUPLICATE_STORAGE_IDENTITY'):
                    await migration.migrate(conn,apply=True)
                await conn.rollback()
                assert (await conn.execute(text('SELECT COUNT(*) FROM image_assets WHERE image_id=:id'),
                    {'id':duplicate})).scalar_one() == 1
            print('PASS real Local storage / MySQL state / permissions / 30-day reset / race / failed finalization retry')
    finally:
        env.app.dependency_overrides.clear()
        env.app.state.limiter.enabled = True
        await engine.dispose()
