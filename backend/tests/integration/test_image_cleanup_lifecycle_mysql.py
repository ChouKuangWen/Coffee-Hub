"""Real isolated MySQL and fresh Local files; never access real GCS."""
import asyncio
from datetime import datetime, timedelta
from io import BytesIO
import os
from PIL import Image
import pytest
from sqlalchemy import select, text
from tests.unit.test_account_permissions import isolated_app, csrf_client
from tests.integration.test_audit_retention_mysql import setup, login

pytestmark = pytest.mark.skipif(not os.getenv('COFFEEHUB_TEST_MYSQL_URL'), reason='No isolated MySQL configured')


def test_image_exact_deadline_missing_object_and_unproven_intent_mysql(isolated_app, monkeypatch, tmp_path):
    asyncio.run(scenario(isolated_app, monkeypatch, tmp_path))


async def scenario(env, monkeypatch, root):
    from app.models import Products
    from app.models.image_asset import ImageAsset
    from app.models.audit_log import AuditLog
    from app.services import image_service as images, audit_log_service as audit
    from app.core.local_image_storage import LocalImageStorage
    clock = [datetime(2026,1,1)]
    monkeypatch.setattr(images, '_now', lambda: clock[0])
    monkeypatch.setattr(audit, 'now', lambda: clock[0])
    for key, value in dict(APP_ENV='test', IMAGE_STORAGE_ENABLED=True, IMAGE_STORAGE_BACKEND='local',
            IMAGE_STORAGE_SCOPE='batch2-test', IMAGE_ROOT=str(root), IMAGE_DELETE_ENABLED=True).items():
        monkeypatch.setattr(images.settings, key, value, raising=False)
    store = LocalImageStorage(root)
    async with setup(env) as (engine, sessions):
        async with sessions() as db:
            db.add(Products(product_id=10, owner_id=2, name='fictional bean', price=10, stock=10))
            await db.commit()
        async with csrf_client(env.app) as admin, csrf_client(env.app) as seller:
            await login(admin); await login(seller, 2)
            async def detached():
                data = BytesIO(); Image.new('RGB', (8,8), 'red').save(data, format='PNG')
                r = await seller.post('/upload/', data={'product_id':10}, files={'file':('test.png',data.getvalue(),'image/png')})
                assert r.status_code == 200, r.text
                obj = r.json()
                for main in (obj['image_url'], None):
                    r = await seller.patch('/products/10', json={'main_image':main})
                    assert r.status_code == 200, r.text
                async with sessions() as db:
                    return await db.get(ImageAsset, obj['image_id'])
            row = await detached()
            assert row.cleanup_after == clock[0] + timedelta(days=30)
            clock[0] = row.cleanup_after - timedelta(microseconds=1)
            r = await admin.post('/upload/cleanup', json={'dry_run':False})
            assert r.status_code == 200 and r.json()['deleted'] == 0
            assert store.inspect_object(row.object_name) == row.content_sha256
            clock[0] = row.cleanup_after
            async with csrf_client(env.app) as other_admin:
                await login(other_admin, 4)
                results = await asyncio.gather(admin.post('/upload/cleanup', json={'dry_run':False}),
                    other_admin.post('/upload/cleanup', json={'dry_run':False}))
            assert all(r.status_code == 200 for r in results), [r.text for r in results]
            assert sum(r.json()['deleted'] for r in results) == 1
            assert store.inspect_object(row.object_name) is None
            # Missing before any delete intent: preserve ready, report failure;
            # do not invent a successful deletion merely from NotFound.
            missing = await detached()
            store.delete_object(missing.object_name, missing.content_sha256)
            clock[0] = missing.cleanup_after
            r = await admin.post('/upload/cleanup', json={'dry_run':False})
            assert r.status_code == 200 and r.json()['failed'] == 1, r.text
            async with sessions() as db:
                current = await db.get(ImageAsset, missing.image_id)
                assert current.state == 'ready' and current.last_error == 'CLEANUP_RETRY_REQUIRED'
                intent = (await db.execute(select(AuditLog.id).where(AuditLog.action=='IMAGE_DELETE_INTENT',
                    text("JSON_UNQUOTE(JSON_EXTRACT(after_data,'$.image_id'))=:image")).params(image=missing.image_id))).first()
                assert intent is None
                current.state = 'deleting'
                current.cleanup_after = clock[0]
                await db.commit()
            r = await admin.post('/upload/cleanup', json={'dry_run':False})
            assert r.status_code == 200 and r.json()['failed'] == 1, r.text
            async with sessions() as db:
                assert (await db.get(ImageAsset, missing.image_id)).state == 'deleting'
