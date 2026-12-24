"""Independent regression: real processes, killed lease, partial DDL and data.
All databases come from the existing explicitly isolated MySQL fixture.
"""
import asyncio
from datetime import datetime, timezone
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import pytest
from sqlalchemy import text
from tests.unit.test_account_permissions import isolated_app
from tests.integration.test_audit_retention_mysql import setup
from tests.integration.test_maintenance_backup_mysql import real_gate,prepare
from tests.integration.test_checkout_core_mysql import database

pytestmark=pytest.mark.skipif(not os.getenv('COFFEEHUB_TEST_MYSQL_URL'),reason='No isolated MySQL configured')

WORKER = '''
import asyncio,os,sys
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
from app.services import maintenance_service as gate
async def main():
 url=make_url(os.environ['COFFEEHUB_TEST_MYSQL_URL'])
 name=os.environ['COFFEEHUB_REVIEW_DATABASE']
 assert name.startswith('coffeehub_audit_p5_') and url.host in ('localhost','127.0.0.1') and url.port not in (None,3306,3307)
 engine=create_async_engine(url.set(database=name));sessions=async_sessionmaker(engine,expire_on_commit=False)
 try:
  async with sessions() as db:
   assert (await db.execute(text('SELECT @@datadir'))).scalar_one().rstrip('/')==os.environ['COFFEEHUB_TEST_MYSQL_DATADIR'].rstrip('/')
   await db.rollback()
   async with gate.admission(db):
    print('READY',flush=True)
    assert (await asyncio.to_thread(sys.stdin.readline)).strip()=='finish'
    await db.execute(text("UPDATE users SET phone='completed-worker' WHERE user_id=:id"),{'id':int(os.environ['COFFEEHUB_REVIEW_USER'])})
    await db.commit()
  print('DONE',flush=True)
 finally:await engine.dispose()
asyncio.run(main())
'''


@pytest.mark.parametrize('lost',[False,True,'crash'])
def test_real_worker_processes_and_lost_admission_lease(isolated_app,monkeypatch,lost):
    asyncio.run(process_scenario(isolated_app,monkeypatch,lost))


async def process_scenario(env,monkeypatch,lost):
    gate=real_gate(env,monkeypatch)
    async with setup(env) as (_,sessions):
        workers=[]
        try:
            for user in (2,3):
                variables=os.environ.copy()
                variables.update(COFFEEHUB_REVIEW_DATABASE=sessions.kw['bind'].url.database,COFFEEHUB_REVIEW_USER=str(user))
                child=subprocess.Popen([sys.executable,'-B','-c',WORKER],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                    text=True,env=variables)
                workers.append(child)
                assert await asyncio.wait_for(asyncio.to_thread(child.stdout.readline),20)=='READY\n'
            async with sessions() as db:
                leases=(await db.execute(text('SELECT lease_connection_id FROM maintenance_operations'))).scalars().all()
                assert len(leases)==2
                if lost:
                    for connection in leases:await db.execute(text(f'KILL CONNECTION {int(connection)}'))
            if lost:
                with pytest.raises(gate.MaintenanceUnavailable,match='OPERATION_RECONCILIATION'):
                    async with gate.quiesce(sessions):raise AssertionError('backup entered before writers ended')
            else:
                ready=asyncio.Event()
                async def controller():
                    async with gate.quiesce(sessions):ready.set()
                task=asyncio.create_task(controller())
                for _ in range(100):
                    async with sessions() as db:
                        state=(await db.execute(text('SELECT state FROM maintenance_control WHERE id=1'))).scalar_one()
                    if state=='entering':break
                    await asyncio.sleep(.01)
                assert state=='entering' and not ready.is_set()
            if lost:
                async with sessions() as db:
                    state,owner=(await db.execute(text('SELECT state,owner FROM maintenance_control WHERE id=1'))).one()
                    operations=(await db.execute(text('SELECT operation_id FROM maintenance_operations'))).scalars().all()
                async def verified():return True
                with pytest.raises(gate.MaintenanceUnavailable,match='WORKER_TERMINATION_UNCONFIRMED'):
                    await gate.recover(sessions,owner,verified,reconciled_operations=operations)
            for child in workers:
                if lost=='crash':child.terminate()
                else:child.stdin.write('finish\n');child.stdin.flush()
            for child in workers:
                result=await asyncio.wait_for(asyncio.to_thread(child.wait),20)
                if lost!='crash':assert result==0
            if not lost:await task
            async with sessions() as db:
                assert (await db.execute(text('SELECT COUNT(*) FROM maintenance_operations'))).scalar_one()==(2 if lost=='crash' else 0)
                assert (await db.execute(text("SELECT COUNT(*) FROM users WHERE phone='completed-worker'"))).scalar_one()==(0 if lost=='crash' else 2)
                state,owner=(await db.execute(text('SELECT state,owner FROM maintenance_control WHERE id=1'))).one()
                assert state==('recovery_required' if lost else 'normal')
            if lost:
                async def verified():return True
                await gate.recover(sessions,owner,verified,reconciled_operations=operations if lost=='crash' else ())
            # Loss of the controller's exclusive connection must also stop it.
            with pytest.raises(gate.MaintenanceUnavailable,match='CONTROLLER_UNCONFIRMED'):
                async with gate.quiesce(sessions):
                    lease,_,_=gate._controller.get()
                    connection=(await lease.execute(text('SELECT CONNECTION_ID()'))).scalar_one()
                    async with sessions() as db:await db.execute(text(f'KILL CONNECTION {int(connection)}'))
                    await gate.check_controller()
        finally:
            for child in workers:
                if child.poll() is None:
                    child.terminate();await asyncio.to_thread(child.wait)


def test_migration_missing_gate_cannot_be_reinitialized(isolated_app):
    asyncio.run(migration_scenario(isolated_app))


async def migration_scenario(env):
    spec=importlib.util.spec_from_file_location('review_migration','../database/migrations/009_maintenance_control.py')
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    async with setup(env) as (engine,sessions):
        async with engine.begin() as conn:
            await conn.execute(text('CREATE TABLE schema_migrations(version VARCHAR(100) PRIMARY KEY) ENGINE=InnoDB'))
            await m.migrate(conn,apply=True)
            await conn.execute(text('DELETE FROM maintenance_control WHERE id=1'))
            with pytest.raises(ValueError,match='STATE_REQUIRES_REVIEW'):await m.migrate(conn,apply=True)
            assert (await conn.execute(text('SELECT COUNT(*) FROM maintenance_control WHERE id=1'))).scalar_one()==0


def test_large_mysql_row_rejected_before_payload_select(isolated_app,monkeypatch,tmp_path):
    asyncio.run(large_row_scenario(isolated_app,monkeypatch,tmp_path))


async def large_row_scenario(env,monkeypatch,root):
    from app.services import backup_service as backup
    from sqlalchemy import event
    async with setup(env) as (engine,sessions):
        await prepare(env,sessions,root,monkeypatch)
        async with sessions() as db:
            await db.execute(text("INSERT INTO audit_logs(category,action,status,before_data) VALUES('SECURITY','ACCESS_DENIED','DENIED',JSON_OBJECT('fictional',REPEAT('x',2097152)))"));await db.commit()
        monkeypatch.setattr(backup,'MAX_PACKAGE',4*1024*1024)
        seen=[]
        def record(conn,cursor,statement,*args):seen.append(statement)
        event.listen(engine.sync_engine,'before_cursor_execute',record)
        async with sessions() as db:
            with pytest.raises(backup.BackupError,match='SIZE_LIMIT'):await backup.capture_database(db)
        assert not any(s.startswith('SELECT `') and s.endswith('FROM `audit_logs`') for s in seen)


def test_test_adapters_rejected_outside_isolated_environment(isolated_app,monkeypatch,tmp_path):
    asyncio.run(adapter_scenario(isolated_app,monkeypatch,tmp_path))


async def adapter_scenario(env,monkeypatch,root):
    from app.services import backup_service as backup
    from cryptography.fernet import Fernet
    async with setup(env) as (_,sessions):
        scope=await prepare(env,sessions,root,monkeypatch)
        monkeypatch.setenv('APP_ENV','production')
        async def report(event):raise AssertionError('operation started with a test adapter')
        with pytest.raises(backup.BackupError,match='TEST_ADAPTER_NOT_ALLOWED'):
            await backup.backup(sessions,scope,{'root':str(root)},Fernet.generate_key(),retry_delay=0,
                report=report,destination_verifier=lambda *a,**kw:None)
        async with sessions() as db:
            assert (await db.execute(text('SELECT state FROM maintenance_control WHERE id=1'))).scalar_one()=='normal'


def test_migration_interruption_rerun_and_init_schema_match(isolated_app):
    asyncio.run(partial_migration_scenario())


async def partial_migration_scenario():
    import re
    from app.models import Base
    spec=importlib.util.spec_from_file_location('review_partial_migration','../database/migrations/009_maintenance_control.py')
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    engine,_=await database('coffeehub_maintenance_partial_')
    initialized,_=await database('coffeehub_maintenance_init_')
    try:
        async with engine.begin() as conn:
            await conn.run_sync(lambda sync:Base.metadata.create_all(sync,tables=[t for t in Base.metadata.sorted_tables if t.name not in ('maintenance_control','maintenance_operations')]))
            await conn.execute(text('CREATE TABLE schema_migrations(version VARCHAR(100) PRIMARY KEY) ENGINE=InnoDB'))
            await conn.execute(text("INSERT INTO roles(role_id,name) VALUES(1,'Admin')"))
            await conn.execute(text("INSERT INTO users(user_id,username,email,password_hash,role_id,phone,address,is_active,token_version) VALUES(1,'historical','fictional@example.com','fictional-not-a-real-hash',1,'0','fictional',1,0)"))
            class Interrupted:
                async def execute(self,sql,*args,**kwargs):
                    if str(sql)==m.OPERATIONS_DDL:raise RuntimeError('injected DDL interruption')
                    return await conn.execute(sql,*args,**kwargs)
            with pytest.raises(RuntimeError,match='DDL interruption'):await m.migrate(Interrupted(),apply=True)
            assert (await conn.execute(text("SELECT COUNT(*) FROM information_schema.tables WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='maintenance_control'"))).scalar_one()==1
            assert (await conn.execute(text('SELECT COUNT(*) FROM schema_migrations'))).scalar_one()==0
            assert (await conn.execute(text('SELECT COUNT(*) FROM maintenance_control'))).scalar_one()==0
            await m.migrate(conn,apply=True);await m.migrate(conn,apply=True)
            assert (await conn.execute(text('SELECT username FROM users WHERE user_id=1'))).scalar_one()=='historical'
            definitions={name:(await conn.execute(text(f'SHOW CREATE TABLE `{name}`'))).one()[1]for name in ('maintenance_control','maintenance_operations')}
        sql=Path('../database/init.sql').read_text(encoding='utf8')
        async with initialized.begin() as conn:
            for name,expected in definitions.items():
                ddl=re.search(r'CREATE TABLE IF NOT EXISTS '+name+r' \(.*?\) ENGINE=InnoDB;',sql,re.S).group()
                await conn.execute(text(ddl))
                assert (await conn.execute(text(f'SHOW CREATE TABLE `{name}`'))).one()[1]==expected
    finally:
        await engine.dispose();await initialized.dispose()
