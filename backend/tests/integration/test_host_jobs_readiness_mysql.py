"""Real isolated MySQL readiness and Host preflight; no production scheduling."""
import asyncio
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path
import pytest
from sqlalchemy import text
from tests.unit.test_account_permissions import isolated_app, csrf_client
from tests.integration.test_audit_retention_mysql import setup
from tests.integration.test_maintenance_backup_mysql import prepare, real_gate

pytestmark=pytest.mark.skipif(not os.getenv('COFFEEHUB_TEST_MYSQL_URL'),reason='No isolated MySQL configured')


def test_ready_real_mysql_states_and_no_business_writes(isolated_app,tmp_path,monkeypatch):
    asyncio.run(ready_scenario(isolated_app,tmp_path,monkeypatch))


async def ready_scenario(env,tmp,monkeypatch):
    from app.core.config import settings
    real_gate(env,monkeypatch)
    root=tmp/'images';root.mkdir()
    monkeypatch.setattr(settings,'APP_ENV','test',raising=False)
    monkeypatch.setattr(settings,'IMAGE_STORAGE_ENABLED',True,raising=False)
    async with setup(env) as (_,sessions):
        await prepare(env,sessions,root,monkeypatch)
        async with sessions() as db:
            before=(await db.execute(text('SELECT (SELECT COUNT(*) FROM orders),(SELECT COUNT(*) FROM audit_logs),(SELECT COUNT(*) FROM maintenance_operations)'))).one()
        async with csrf_client(env.app) as client:
            assert (await client.get('/health')).json()=={'status':'ok'}
            response=await client.get('/health/ready');assert response.status_code==200,response.text
            async with sessions() as db:
                await db.execute(text('RENAME TABLE stock_movements TO isolated_hidden_movements'))
            try:
                assert (await client.get('/health/ready')).status_code==503
            finally:
                async with sessions() as db:
                    await db.execute(text('RENAME TABLE isolated_hidden_movements TO stock_movements'))
            for state in ('entering','backing_up','restore_blocked','recovery_required'):
                async with sessions() as db:
                    await db.execute(text('UPDATE maintenance_control SET state=:s,owner=:o WHERE id=1'),{'s':state,'o':'00000000-0000-4000-8000-000000000001'});await db.commit()
                response=await client.get('/health/ready')
                assert response.status_code==503 and set(response.json())=={'status','request_id'}
                assert (await client.get('/health')).json()=={'status':'ok'}
                assert (await client.get('/cart')).json()['code']=='MAINTENANCE_MODE'
            async with sessions() as db:
                await db.execute(text("UPDATE maintenance_control SET state='normal',owner=NULL WHERE id=1"))
                await db.execute(text("DELETE FROM schema_migrations WHERE version='009_maintenance_control'"));await db.commit()
            assert (await client.get('/health/ready')).status_code==503
        async with sessions() as db:
            after=(await db.execute(text('SELECT (SELECT COUNT(*) FROM orders),(SELECT COUNT(*) FROM audit_logs),(SELECT COUNT(*) FROM maintenance_operations)'))).one()
        assert before==after and list(root.iterdir())==[]


def test_ready_rechecks_gate_after_slow_storage_probe(isolated_app,tmp_path,monkeypatch):
    asyncio.run(gate_probe_scenario(isolated_app,tmp_path,monkeypatch))


async def gate_probe_scenario(env,tmp,monkeypatch):
    import threading
    from app.services import readiness_service as ready
    root=tmp/'images';root.mkdir()
    entered,release=threading.Event(),threading.Event()
    def slow_storage():
        entered.set()
        if not release.wait(8):raise ValueError('ISOLATED_STORAGE_PROBE_TIMEOUT')
    monkeypatch.setattr(ready,'storage_ready',slow_storage)
    async with setup(env) as (_,sessions):
        await prepare(env,sessions,root,monkeypatch)
        async with csrf_client(env.app) as client:
            pending=asyncio.create_task(client.get('/health/ready'))
            try:
                for _ in range(100):
                    if entered.is_set():break
                    await asyncio.sleep(.01)
                assert entered.is_set()
                async with sessions() as db:
                    await db.execute(text("UPDATE maintenance_control SET state='entering',owner='00000000-0000-4000-8000-000000000001' WHERE id=1"));await db.commit()
                release.set()
                assert (await pending).status_code==503
            finally:
                release.set()
                if not pending.done():await pending


def test_host_real_mysql_identity_and_compose_preflight(isolated_app,tmp_path,monkeypatch):
    asyncio.run(host_scenario(isolated_app,tmp_path,monkeypatch))


async def host_scenario(env,tmp,monkeypatch):
    path=Path('scripts/host_jobs.py').resolve()
    spec=importlib.util.spec_from_file_location('host_integration',path)
    host=importlib.util.module_from_spec(spec);spec.loader.exec_module(host)
    root=tmp/'images';root.mkdir()
    async with setup(env) as (_,sessions):
        source=await prepare(env,sessions,root,monkeypatch)
        monkeypatch.setenv('COFFEEHUB_BACKUP_DATABASE_URL',sessions.kw['bind'].url.render_as_string(hide_password=False))
        monkeypatch.setenv('COFFEEHUB_BACKUP_APPROVED_SCOPE',json.dumps({'source':source}))
        approved={'environment':'test','compose_project':source['compose_project']}
        await host.verify_scope(approved)
        # Real Windows entry point, real source identity and existing recipient
        # service in preview mode. No scheduler registration or actual deletion.
        if os.name=='nt':
            records=tmp/'host-records';records.mkdir(mode=0o700)
            at=datetime.now(timezone.utc)-timedelta(seconds=1)
            scope={'environment':'test','approval_ref':'isolated-host-command',
                'compose_project':source['compose_project'],'record_root':str(records),
                'jobs':{'recipient-preview':{'type':'recipients','database':source['database'],
                    'through_id':1,'apply_approved':False,
                    'slots':{at.isoformat():(at+timedelta(minutes=5)).isoformat()}}}}
            url=sessions.kw['bind'].url;variables=os.environ.copy()
            variables.update(APP_ENV='test',SECRET_KEY=secrets.token_urlsafe(48),ALGORITHM='HS256',
                ACCESS_TOKEN_EXPIRE_MINUTES='15',REFRESH_TOKEN_EXPIRE_DAYS='7',
                DB_USER=url.username,DB_PASSWORD=url.password,DB_HOST=url.host,DB_PORT=str(url.port),
                DB_NAME=url.database,DB_CONNECTION_NAME='',IMAGE_STORAGE_ENABLED='true',
                IMAGE_STORAGE_BACKEND='local',IMAGE_STORAGE_SCOPE=source['storage_scope'],IMAGE_ROOT=str(root),
                COFFEEHUB_HOST_JOBS_APPROVED_SCOPE=json.dumps(scope),
                RECIPIENT_CLEANUP_DATABASE_URL=url.render_as_string(hide_password=False),
                RECIPIENT_CLEANUP_APPROVED_SCOPE=json.dumps({**{k:source[k]for k in ('environment','database','server_uuid','datadir')},'through_id':1}),
                RECIPIENT_CLEANUP_ENABLED='false')
            result=await asyncio.to_thread(subprocess.run,['powershell.exe','-NoProfile','-NonInteractive','-File',
                str(path.with_name('host_job.ps1')),'-JobId','recipient-preview','-ScheduledAt',at.isoformat(),
                '-Python',sys.executable],env=variables,capture_output=True,text=True,timeout=45)
            assert result.returncode==0,'ISOLATED_HOST_PREVIEW_FAILED'
            report=json.loads(result.stdout)
            assert report['status']=='SUCCESS' and report['dry_run'] is True and report['attempt_count']==1
            assert report['notification_delivery']=='NOT RUN' and not (records/'active.lock').exists()
        source['server_uuid']='incorrect-source'
        monkeypatch.setenv('COFFEEHUB_BACKUP_APPROVED_SCOPE',json.dumps({'source':source}))
        with pytest.raises(Exception):await host.verify_scope(approved)
